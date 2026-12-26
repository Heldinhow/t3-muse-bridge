"""Turns T3 Code's shell stream into short notifications.

listener thread: subscribeShell over the loopback WebSocket -> Reducer -> queue
sender thread:   queue -> log line, or one local command fed through stdin

The queue and the set of facts already reported live in notify.sqlite, so a
restart neither repeats nor loses events. Whatever happened while disconnected
is reconciled from the snapshot that opens every new subscription.

The title clean-up and the idea of reducing full rows by durable identity are
adapted from notify.py in mzkmnk-labs/t3-muse (MIT, commit 93ec71e); see
third_party/README.md.
"""
import datetime
import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import threading
import time
from contextlib import closing

import hellt3a

PING_INTERVAL, PONG_TIMEOUT = 20, 10
MAX_RETRY = 30
# musegadget itself waits up to 90 s for its service. Giving up before it does would
# resend a message that was still on its way.
SEND_TIMEOUT = 100
STALE_AFTER = 24 * 3600       # a day-old notice is noise, not news
TITLE_LIMIT = 80
MAX_CONFIG = 16384

# T3 says "interrupted" when a run is stopped from the app and "cancelled" when
# it is dropped otherwise; to the person reading, both mean it did not finish.
ENDS = {"completed": "completed", "failed": "failed",
        "cancelled": "cancelled", "interrupted": "cancelled"}
TEXT = {
    "completed": ('"{}" concluído.', "Uma thread foi concluída."),
    "failed": ('"{}" falhou.', "Uma thread falhou."),
    "cancelled": ('"{}" foi cancelada.', "Uma thread foi cancelada."),
    "question": ('"{}" tem uma pergunta para você.', "Uma thread tem uma pergunta para você."),
    "approval": ('"{}" espera sua aprovação.', "Uma thread espera sua aprovação."),
}
QUOTES = str.maketrans('"＂“”「」｢｣﹁﹂', "''‘’（）（）（）")


def log(text):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} notify: {text}", flush=True)


# --- text ------------------------------------------------------------------------

def clean_title(title):
    """Reduce an untrusted title to one short line that cannot fake a message."""
    if not isinstance(title, str):
        return None
    # isprintable() is false for controls, bidi overrides, zero-width marks and
    # lone surrogates. Whitespace is kept long enough to be collapsed.
    text = "".join(c for c in title if c.isprintable() or c.isspace())
    return " ".join(text.split())[:TITLE_LIMIT].rstrip().translate(QUOTES) or None


def render(state, title):
    template, fallback = TEXT[state]
    title = clean_title(title)
    return "[T3] " + (template.format(title) if title else fallback)


def describe(state, title):
    return {"type": "event", "text": render(state, title),
            "event": "request" if state in ("question", "approval") else "run",
            "state": state, "title": clean_title(title)}


# --- settings --------------------------------------------------------------------

def _owned(info, uids):
    return info.st_uid in uids and not info.st_mode & 0o022


def load_config(folder):
    """Read notify.json. It can name a program, so only its owner may write it."""
    if not _owned(os.lstat(folder), {os.getuid()}):
        raise ValueError("unsafe settings folder")
    fd = os.open(folder / "notify.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or not _owned(info, {os.getuid()}):
            raise ValueError("unsafe settings file")
        raw = f.read(MAX_CONFIG + 1)
    if len(raw) > MAX_CONFIG:
        raise ValueError("settings too large")
    return json.loads(raw.decode("utf-8"))


class SendFailed(Exception):
    """The program failed; the message is safe to log."""


def make_sender(config, env):
    """{"sender": "log"} or {"sender": "command", "argv": ["/abs/program", ...]}

    A command gets the text on stdin or, with "format": "json", describe()'s object.
    """
    if config == {"sender": "log"}:
        return lambda state, title: log(render(state, title))
    if (not isinstance(config, dict) or set(config) - {"format"} != {"sender", "argv"}
            or config["sender"] != "command"
            or config.get("format", "text") not in ("text", "json")):
        raise ValueError("unknown sender settings")
    argv = config["argv"]
    if (not isinstance(argv, list) or not argv
            or not all(isinstance(a, str) and a and a.isprintable() for a in argv)
            or not os.path.isabs(argv[0])):
        raise ValueError("argv must start with an absolute program path")
    info = os.stat(argv[0])
    if (not stat.S_ISREG(info.st_mode) or not os.access(argv[0], os.X_OK)
            or not _owned(info, {0, os.getuid()})):
        raise ValueError("the program must be executable and only its owner may write it")

    as_json = config.get("format") == "json"

    def send(state, title):
        message = json.dumps(describe(state, title)) if as_json else render(state, title)
        # No shell, and the message only ever travels on stdin.
        proc = subprocess.run(argv, input=message.encode("utf-8"), env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=SEND_TIMEOUT)
        # An HTTP status is the only output worth logging; anything else could be private.
        status = re.fullmatch(rb"HTTP \d{3}\s*", proc.stdout)
        result = f"exit {proc.returncode}" + (
            f", {status.group().decode().strip()}" if status else "")
        if proc.returncode:
            raise SendFailed(result)
        log(f"delivered {state} ({result})")
    return send


# --- durable state -----------------------------------------------------------------

def now_iso():
    now = datetime.datetime.now(datetime.timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def open_store(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("unsafe notification queue")
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    db = sqlite3.connect(str(path), timeout=30)
    # Busy agents update rows many times a second; WAL keeps that cheap.
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS seen (fact TEXT PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS threads "
                   "(thread TEXT PRIMARY KEY, updated TEXT, run TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS queue (id INTEGER PRIMARY KEY "
                   "AUTOINCREMENT, state TEXT, title TEXT, created REAL)")
        # Runs that ended before the first start are history, not news. T3 is on
        # this Mac, so its timestamps and this clock are the same clock.
        db.execute("INSERT OR IGNORE INTO meta VALUES ('baseline', ?)", (now_iso(),))
    return db


def _text(value):
    return isinstance(value, str) and bool(value)


def request_state(request):
    if not isinstance(request, dict) or not _text(request.get("id")):
        return None
    if request.get("kind") == hellt3a.QUESTION_KIND:
        return "question"
    return "approval" if request.get("kind") in hellt3a.APPROVAL_KINDS else None


class Reducer:
    """Folds snapshots and updates into facts, each queued at most once.

    fetch(thread_id, fields) returns part of a thread's projection. The shell
    row only shows one pending request and the latest run, so it is used when
    there may be more than the row can say.
    """

    def __init__(self, db, fetch):
        self.db = db
        self.fetch = fetch
        self.queued = False
        self.baseline = db.execute(
            "SELECT value FROM meta WHERE key='baseline'").fetchone()[0]

    @staticmethod
    def _key(*parts):
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()

    def _seen(self, *parts):
        return self.db.execute("SELECT 1 FROM seen WHERE fact=?",
                               (self._key(*parts),)).fetchone() is not None

    def _record(self, state, title, *identity, quiet=False):
        with self.db:
            new = self.db.execute("INSERT OR IGNORE INTO seen VALUES (?)",
                                  (self._key(*identity),)).rowcount
            if new and not quiet:
                self.db.execute(
                    "INSERT INTO queue (state, title, created) VALUES (?, ?, ?)",
                    (state, clean_title(title), time.time()))
                self.queued = True

    def _run_ended(self, row, run_id, status, ended_at):
        self._record(ENDS[status], row.get("title"), "run", row["id"], run_id,
                     quiet=ended_at <= self.baseline)

    def observe(self, row, snapshot):
        if (not isinstance(row, dict) or not _text(row.get("id"))
                or not _text(row.get("updatedAt"))
                or row.get("archivedAt") or row.get("deletedAt")):
            return
        thread, updated, run = row["id"], row["updatedAt"], row.get("latestRunId")
        known = self.db.execute("SELECT updated, run FROM threads WHERE thread=?",
                                (thread,)).fetchone()
        lineage = row.get("lineage")
        subagent = (isinstance(lineage, dict)
                    and lineage.get("relationshipToParent") == "subagent")

        # Requests: subagents count, because someone still has to answer.
        pending = row.get("pendingRuntimeRequest")
        fields = []
        if pending:
            state = request_state(pending)
            if state:
                self._record(state, row.get("title"), "request", thread, pending["id"])
            if known is None or known[0] != updated:
                fields.append("runtimeRequests")

        if not subagent:
            status = row.get("status")
            if status in ENDS and _text(run):
                ended = row.get("latestRunCompletedAt")
                self._run_ended(row, run, status, ended if _text(ended) else updated)
            # Runs that ended out of sight: during a disconnection, or replaced
            # by a queued run before an update showed them.
            missed_offline = snapshot and known and known[0] != updated
            replaced = known and _text(known[1]) and known[1] != run and not self._seen(
                "run", thread, known[1])
            if missed_offline or replaced:
                fields.append("runs")

        if fields:
            detail = self.fetch(thread, fields)
            if isinstance(detail, dict):
                self._details(row, detail)
        # Last, so a failure above is looked at again on the next snapshot.
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO threads VALUES (?, ?, ?)",
                            (thread, updated, run if _text(run) else None))

    def _details(self, row, detail):
        for request in detail.get("runtimeRequests") or []:
            state = request_state(request)
            if state and request.get("status") == "pending":
                self._record(state, row.get("title"), "request", row["id"], request["id"])
        for run in detail.get("runs") or []:
            if (isinstance(run, dict) and run.get("status") in ENDS
                    and _text(run.get("id")) and _text(run.get("completedAt"))):
                self._run_ended(row, run["id"], run["status"], run["completedAt"])

    def consume(self, item):
        kind = item.get("kind") if isinstance(item, dict) else None
        if kind == "snapshot":
            # Observing is idempotent, so the partial snapshots T3 sends later to
            # enrich projects need no special case.
            for row in (item.get("snapshot") or {}).get("threads") or []:
                self.observe(row, snapshot=True)
        elif kind == "thread.updated" and item.get("location") == "active":
            self.observe(item.get("thread"), snapshot=False)
        elif kind in ("thread.patched", "snapshot-required"):
            # Never requested; subscribing again is safer than guessing.
            raise hellt3a.HellT3Error("T3_PROTOCOL", "expected full rows")


# --- threads ------------------------------------------------------------------------

def connect():
    # Read on every connection: T3 may change port and renew may change the token.
    token = hellt3a.read_token()
    return hellt3a.WebSocket.connect(*hellt3a.server_address(), token)


def fetch_projection(thread, fields):
    # Its own connection: an Rpc.call on the subscribed one would swallow updates.
    with closing(connect()) as ws:
        try:
            return hellt3a.Rpc(ws).call("orchestration.getThreadProjection",
                                        {"threadId": thread, "fields": fields})
        except hellt3a.HellT3Error as e:
            if e.code == "SERVER_REJECTED":
                return None   # that thread is gone; do not stall the others
            raise


def deliver(db, send):
    while True:
        row = db.execute("SELECT id, state, title, created FROM queue "
                         "ORDER BY id LIMIT 1").fetchone()
        if row is None:
            return
        entry, state, title, created = row
        if state in TEXT and time.time() - created < STALE_AFTER:
            send(state, title)
        with db:
            db.execute("DELETE FROM queue WHERE id=?", (entry,))


def sender_loop(path, send, wake):
    warned = False
    while True:
        wake.wait()
        wake.clear()
        try:
            with closing(open_store(path)) as db:
                deliver(db, send)
            warned = False
        except Exception as e:
            if not warned:
                problem = e if isinstance(e, SendFailed) else type(e).__name__
                log(f"delivery failed ({problem}); will keep retrying")
            warned = True
            time.sleep(MAX_RETRY)
            wake.set()


def listener_loop(path, wake):
    delay, last_problem = 1, None
    while True:
        try:
            with closing(open_store(path)) as db, closing(connect()) as ws:
                ws.monitor_heartbeat(PING_INTERVAL, PONG_TIMEOUT)
                reducer = Reducer(db, fetch_projection)
                for item in hellt3a.Rpc(ws).shell_stream():
                    reducer.consume(item)
                    if reducer.queued:
                        reducer.queued = False
                        wake.set()
                    if delay or last_problem:
                        log("subscribed")
                        delay, last_problem = 0, None
        except Exception as e:
            wake.set()        # facts recorded before the failure are queued
            # Only a code or a type: exception text may quote server payloads.
            problem = e.code if isinstance(e, hellt3a.HellT3Error) else type(e).__name__
            if problem != last_problem:
                log(f"not connected ({problem}); retrying")
            last_problem = problem
            delay = min(max(delay, 0.5) * 2, MAX_RETRY)
            time.sleep(delay)


def start(folder, env):
    """Start both threads and return the sender's name; raise on bad settings."""
    config = load_config(folder)
    send = make_sender(config, env)
    path = folder / "notify.sqlite"
    open_store(path).close()
    wake = threading.Event()
    wake.set()                # deliver what an earlier run left queued
    threading.Thread(target=sender_loop, args=(path, send, wake), daemon=True).start()
    threading.Thread(target=listener_loop, args=(path, wake), daemon=True).start()
    return config["sender"]
