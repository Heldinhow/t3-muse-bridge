#!/usr/bin/env python3
"""Mailbox daemon: runs allowlisted T3 tools for request files left in inbox/.

    inbox/<id>.json          {"id"?, "argv": [...], "timeout"?}   (from Muse)
    outbox/<id>.json         the result
    done/<id>.request.json   audit: the exact bytes that were accepted
    done/<id>.result.json    audit: how it ended, with sizes and hashes only

There is no network listener and no shell. A request can only name
`bridge-ping` or `python3 hellt3{r,a,w}.py` with arguments the tool's own
validator accepts; it cannot choose a program, a folder or an environment
variable.

A request runs at most once. It is recorded in done/ and removed from inbox/
before it starts, so a restart in the middle reports it as interrupted rather
than running a `send` twice. Reusing an id never runs anything.
"""
import fcntl
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE.parent
TOOLS = APP / "tools"
sys.path[:0] = [str(HERE), str(TOOLS)]

import hellt3a  # noqa: E402
import hellt3w  # noqa: E402

DATA = Path(os.environ.get("HELLT3_DATA", os.path.expanduser("~/hell-t3-bridge-data")))
INBOX, OUTBOX, DONE = DATA / "inbox", DATA / "outbox", DATA / "done"

POLL_SECONDS = 0.5
DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 600
KILL_GRACE = 3
MAX_OUTPUT = 200_000          # bytes kept per stream; the rest is discarded
MAX_REQUEST = 512 * 1024      # bytes
PARTIAL_WRITE_GRACE = 5       # seconds a half-written request may take to finish

SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
REQUEST_KEYS = {"id", "argv", "timeout"}
READER_SUBCOMMANDS = {"schema", "health", "status"}
RELAY_SUBCOMMANDS = {"issue-token", "pending", "renew"}
# Cutting these short could strand a session, so requests cannot shorten them.
UNHURRIED = {"issue-token", "renew"}
CHILD_ENV = {"HOME", "PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "LC_ALL"}

active = set()                # process groups to stop when the daemon stops
active_lock = threading.Lock()
notify_state = "off"


def log(text):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {text}", flush=True)


# --- allowlist -------------------------------------------------------------

def validate(argv):
    """Return why argv is refused, or None when it may run."""
    if (not isinstance(argv, list) or not argv
            or not all(isinstance(a, str) for a in argv)):
        return "argv must be a non-empty list of strings"
    if any("\x00" in a for a in argv):
        return "argv must not contain NUL"
    if argv == ["bridge-ping"]:
        return None
    if argv[0] != "python3" or len(argv) < 3:
        return "command not on the allowlist"
    tool, command, rest = argv[1], argv[2], argv[3:]
    if tool == "hellt3r.py":
        ok = command in READER_SUBCOMMANDS and not rest
        return None if ok else "hellt3r.py arguments not allowed"
    if tool == "hellt3a.py":
        if command == "answer":
            try:
                hellt3a.parse_answer(rest)
            except hellt3a.HellT3Error as e:
                return f"{e.code}: {e.message}"
            return None
        ok = command in RELAY_SUBCOMMANDS and not rest
        return None if ok else "hellt3a.py arguments not allowed"
    if tool == "hellt3w.py":
        try:
            hellt3w.build_call(argv[2:])
        except hellt3w.Refused as e:
            return str(e)
        return None
    return "command not on the allowlist"


def parse_request(raw, stem):
    """Return (argv, timeout), or raise ValueError with a safe message."""
    try:
        request = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ValueError("request is not valid JSON")
    if not isinstance(request, dict):
        raise ValueError("request must be a JSON object")
    if set(request) - REQUEST_KEYS:
        raise ValueError("request may only contain id, argv and timeout")
    if request.get("id", stem) != stem:
        raise ValueError("id must match the file name")
    reason = validate(request.get("argv"))
    if reason:
        raise ValueError(reason)
    argv = request["argv"]
    timeout = request.get("timeout", DEFAULT_TIMEOUT)
    if type(timeout) not in (int, float) or not 1 <= timeout <= MAX_TIMEOUT:
        raise ValueError(f"timeout must be between 1 and {MAX_TIMEOUT}")
    if argv[1:2] == ["hellt3a.py"] and argv[2] in UNHURRIED:
        timeout = MAX_TIMEOUT
    return argv, timeout


# --- running tools -----------------------------------------------------------

def child_env():
    return {k: v for k, v in os.environ.items()
            if k in CHILD_ENV or k.startswith("HELLT3_")}


def _drain(stream, kept):
    """Read to the end so the child never blocks, keeping only the first bytes."""
    with stream:
        while True:
            chunk = stream.read1(65536)
            if not chunk:
                return
            kept["total"] += len(chunk)
            room = MAX_OUTPUT - len(kept["data"])
            if room > 0:
                kept["data"] += chunk[:room]


def _signal_group(pid, sig):
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def run_tool(argv, timeout):
    # Its own session, so a timeout also stops the t3 CLI the tool started.
    proc = subprocess.Popen(
        [sys.executable, "-I", str(TOOLS / argv[1]), *argv[2:]],
        cwd=str(TOOLS), env=child_env(), stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    with active_lock:
        active.add(proc.pid)
    streams = [{"data": b"", "total": 0}, {"data": b"", "total": 0}]
    readers = [threading.Thread(target=_drain, args=pair, daemon=True)
               for pair in zip((proc.stdout, proc.stderr), streams)]
    for reader in readers:
        reader.start()
    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _signal_group(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=KILL_GRACE)
        except subprocess.TimeoutExpired:
            pass
    finally:
        # Also ends anything the tool left behind holding the pipes open.
        _signal_group(proc.pid, signal.SIGKILL)
        proc.wait()
        with active_lock:
            active.discard(proc.pid)
    for reader in readers:
        reader.join(KILL_GRACE)
    out, err = streams
    result = {"ok": not timed_out, "exit_code": proc.returncode,
              "stdout": bytes(out["data"]).decode("utf-8", "replace"),
              "stderr": bytes(err["data"]).decode("utf-8", "replace"),
              "truncated": max(out["total"], err["total"]) > MAX_OUTPUT}
    if timed_out:
        result["error"] = f"timeout after {timeout}s"
    return result


def ping():
    return {"ok": True, "exit_code": 0, "stderr": "", "truncated": False,
            "stdout": json.dumps({"pong": True, "python": sys.version.split()[0],
                                  "tools_folder_exists": TOOLS.is_dir(),
                                  "notify": notify_state})}


# --- mailbox files -----------------------------------------------------------

def write_private(path, data):
    fd, draft = tempfile.mkstemp(dir=str(path.parent), prefix=".draft-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(draft, path)
    except BaseException:
        try:
            os.unlink(draft)
        except FileNotFoundError:
            pass
        raise


def finish(request_id, result):
    """Write the audit line, then publish the result."""
    result = dict(result, id=request_id,
                  finished_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    result.setdefault("exit_code", None)
    audit = {k: v for k, v in result.items() if k not in ("stdout", "stderr")}
    for name in ("stdout", "stderr"):
        data = result.get(name, "").encode("utf-8", "replace")
        audit[name] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    write_private(OUTBOX / f"{request_id}.json", json.dumps(result).encode())
    write_private(DONE / f"{request_id}.result.json", json.dumps(audit).encode())


def set_aside(path, why):
    """Move an entry that cannot be a request out of inbox/, unread."""
    tag = hashlib.sha256(os.fsencode(path.name)).hexdigest()[:16]
    os.rename(path, DONE / f"rejected-{tag}-{time.time_ns()}")
    log(f"set aside an inbox entry: {why}")


def read_request(path):
    """Read a request without following links or blocking on a FIFO."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise OSError("not a regular file of this user")
        if info.st_size > MAX_REQUEST:
            raise OSError("request too large")
        raw = f.read(MAX_REQUEST + 1)
        if len(raw) > MAX_REQUEST:
            raise OSError("request too large")
        return raw, time.time() - info.st_mtime


def accept(path):
    """Claim one inbox file. Return (id, argv, timeout) when it should run."""
    stem = path.name[:-len(".json")]
    if not SAFE_ID.fullmatch(stem):
        set_aside(path, "unsafe id")
        return None
    record = DONE / f"{stem}.request.json"
    if os.path.lexists(record):
        set_aside(path, "id already used")
        return None
    try:
        raw, age = read_request(path)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        set_aside(path, "unreadable")
        finish(stem, {"ok": False, "error": "request file refused"})
        return None
    call = error = None
    try:
        call = parse_request(raw, stem)
    except ValueError as e:
        error = str(e)
        if "not valid JSON" in error and 0 <= age < PARTIAL_WRITE_GRACE:
            return None       # the writer may not have finished; look again
    write_private(record, raw)
    os.unlink(path)
    if error:
        finish(stem, {"ok": False, "error": error})
        return None
    return (stem, *call)


def execute(request_id, argv, timeout):
    try:
        result = ping() if argv == ["bridge-ping"] else run_tool(argv, timeout)
    except Exception as e:
        result = {"ok": False, "error": f"could not run the tool ({type(e).__name__})"}
    try:
        finish(request_id, result)
        log(f"{request_id}: {' '.join(argv[1:3]) or argv[0]} exit={result.get('exit_code')}")
    except OSError as e:
        log(f"{request_id}: could not write the result ({type(e).__name__})")


def recover():
    """Report requests a previous run accepted but never finished."""
    for record in DONE.glob("*.request.json"):
        request_id = record.name[:-len(".request.json")]
        if not (DONE / f"{request_id}.result.json").exists():
            finish(request_id, {"ok": False, "error":
                                "interrupted by a bridge restart; it may have "
                                "partly run, check before sending it again"})


def prepare_folders():
    for folder in (DATA, INBOX, OUTBOX, DONE):
        folder.mkdir(mode=0o700, exist_ok=True)
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise SystemExit(f"{folder} must be a folder of this user")
        os.chmod(folder, 0o700)


# --- daemon --------------------------------------------------------------------

def start_notify():
    global notify_state
    if not (APP / "notify.json").exists():
        return
    try:
        import notify
        notify_state = notify.start(APP, child_env())
    except Exception as e:
        # A bad notification setup must not take the mailbox down with it.
        notify_state = "error"
        log(f"notify: disabled, check notify.json ({type(e).__name__})")


def main():
    os.umask(0o077)
    prepare_folders()
    lock = open(DATA / ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit("another bridge is already serving this mailbox")
    recover()
    start_notify()

    def stop(*_):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    # Calls that wait for an agent get their own lane, so an approval or a
    # status check is never stuck behind one.
    quick, waiting = ThreadPoolExecutor(1), ThreadPoolExecutor(1)
    log(f"watching {INBOX}")
    try:
        while True:
            try:
                for path in sorted(INBOX.glob("*.json")):
                    call = accept(path)
                    if call:
                        # argv[5:] are the options after start/send's message
                        lane = waiting if "--wait" in call[1][5:] else quick
                        lane.submit(execute, *call)
            except OSError as e:
                log(f"mailbox error ({type(e).__name__})")
            time.sleep(POLL_SECONDS)
    finally:
        for lane in (quick, waiting):
            lane.shutdown(wait=False, cancel_futures=True)
        with active_lock:
            groups = list(active)
        for pid in groups:
            _signal_group(pid, signal.SIGTERM)


if __name__ == "__main__":
    main()
