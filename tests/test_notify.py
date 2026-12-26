"""Notifications: titles, settings, reduction, delivery, and the live stream."""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "bridge"), str(ROOT / "tools"), str(ROOT / "tests")]
import hellt3a
import notify
from test_hellt3a import StubT3Server, TOKEN

BASE, LATER = "2026-01-01T00:00:00.000Z", "2026-01-02T00:00:00.000Z"
SECRET_ID = "thread-id-interno"


def row(status="running", run="r1", updated=LATER, ended=LATER, **extra):
    return dict({"id": SECRET_ID, "title": "Tarefa", "status": status, "latestRunId": run,
                 "updatedAt": updated, "latestRunCompletedAt": ended,
                 "pendingRuntimeRequest": None}, **extra)


def pending(rid="q1", kind="user_input"):
    return {"id": rid, "kind": kind, "createdAt": LATER}


def snapshot(*rows):
    return {"kind": "snapshot", "snapshot": {"threads": list(rows)}}


def update(thread, location="active"):
    return {"kind": "thread.updated", "location": location, "thread": thread}


class Titles(unittest.TestCase):
    def test_clean_title(self):
        for raw, clean in [
            ("  Olá\n\tmundo  ", "Olá mundo"), ("a\u2028b\u2029c", "a b c"),
            ("a\x00\x1b[31mb\x07", "a[31mb"), ("\u202eevil\u202c\u2066x\u2069", "evilx"),
            ("a\u200bb\ufeffc", "abc"), ("\ud800x", "x"), ('fim" falhou', "fim' falhou"),
            ("通知「テスト」", "通知（テスト）"), ("x" * 500, "x" * 80),
            ("", None), ("\u202e\n", None), (None, None), (7, None), (["x"], None),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(notify.clean_title(raw), clean)

    def test_messages(self):
        self.assertEqual(notify.render("completed", "Build"), '[T3] "Build" concluído.')
        for state in notify.TEXT:
            self.assertNotIn("{}", notify.render(state, None))
            self.assertNotIn("\n", notify.render(state, "a\nb"))
        self.assertEqual(notify.render("failed", "{0.__class__}"),
                         '[T3] "{0.__class__}" falhou.')


class Folder(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.db = notify.open_store(self.dir / "notify.sqlite")
        self.addCleanup(self.db.close)
        with self.db:
            self.db.execute("UPDATE meta SET value=?", (BASE,))
        self.fetched = []
        self.detail = {}
        self.reducer = self.new_reducer()

    def new_reducer(self):
        def fetch(thread, fields):
            self.fetched.append(fields)
            return self.detail
        return notify.Reducer(self.db, fetch)

    def queue(self):
        return [r[0] for r in self.db.execute("SELECT state FROM queue ORDER BY id")]


class Reduction(Folder):
    def test_every_state_once(self):
        for thread in [row(), row("completed"), row("completed", updated=LATER + "1"),
                       row("failed", "r2"), row("cancelled", "r3"), row("interrupted", "r4")]:
            self.reducer.consume(update(thread))
        self.assertEqual(self.queue(), ["completed", "failed", "cancelled", "cancelled"])

    def test_history_is_not_news(self):
        self.reducer.consume(snapshot(row("completed", ended="2025-12-31T00:00:00.000Z")))
        self.assertEqual(self.queue(), [])

    def test_restart_does_not_repeat(self):
        self.reducer.consume(update(row("completed", pendingRuntimeRequest=pending())))
        self.new_reducer().consume(snapshot(row("completed", pendingRuntimeRequest=pending())))
        self.assertEqual(self.queue(), ["question", "completed"])

    def test_all_pending_requests_are_found(self):
        self.detail = {"runtimeRequests": [
            dict(pending("a1", "command"), status="pending"),
            dict(pending("a2", "permission"), status="pending"),
            dict(pending("old", "command"), status="resolved"),
            dict(pending("x", "auth_refresh"), status="pending")]}
        self.reducer.consume(update(row(pendingRuntimeRequest=pending("a1", "command"))))
        self.assertEqual(self.queue(), ["approval", "approval"])

    def test_gap_reconciles_runs_that_ended_offline(self):
        self.reducer.consume(snapshot(row("running", "r1", BASE)))
        self.detail = {"runs": [
            {"id": "r0", "status": "completed", "completedAt": "2025-01-01T00:00:00.000Z"},
            {"id": "r1", "status": "failed", "completedAt": LATER},
            {"id": "r2", "status": "running", "completedAt": None}]}
        self.reducer.consume(snapshot(row("running", "r2")))
        self.assertEqual(self.fetched, [["runs"]])
        self.assertEqual(self.queue(), ["failed"])

    def test_run_replaced_by_a_queued_one(self):
        self.reducer.consume(update(row("running", "r1", BASE)))
        self.detail = {"runs": [{"id": "r1", "status": "completed", "completedAt": LATER}]}
        self.reducer.consume(update(row("running", "r2")))
        self.assertEqual(self.queue(), ["completed"])

    def test_subagents_only_report_waits(self):
        self.reducer.consume(update(row(
            "completed", lineage={"relationshipToParent": "subagent"},
            pendingRuntimeRequest=pending("a", "command"))))
        self.assertEqual(self.queue(), ["approval"])

    def test_ignored_and_malformed_rows(self):
        for item in [None, {}, {"kind": "synchronized"}, snapshot(None, {}, {"id": 7}),
                     update(row("completed", archivedAt=LATER)),
                     update(row("completed"), location="archive"),
                     update(row(pendingRuntimeRequest="x")),
                     update(row(pendingRuntimeRequest={"id": None, "kind": []}))]:
            self.reducer.consume(item)
        self.assertEqual(self.queue(), [])

    def test_partial_rows_force_a_new_subscription(self):
        with self.assertRaises(hellt3a.HellT3Error):
            self.reducer.consume({"kind": "thread.patched"})

    def test_failed_fetch_is_retried_on_the_next_snapshot(self):
        self.reducer.consume(snapshot(row("running", "r1", BASE)))
        with patch.object(self.reducer, "fetch", side_effect=OSError), self.assertRaises(OSError):
            self.reducer.consume(snapshot(row("running", "r2")))
        self.detail = {"runs": [{"id": "r1", "status": "completed", "completedAt": LATER}]}
        self.new_reducer().consume(snapshot(row("running", "r2")))
        self.assertEqual(self.queue(), ["completed"])


class Delivery(Folder):
    def put(self, state, title, age=0):
        with self.db:
            self.db.execute("INSERT INTO queue (state, title, created) VALUES (?, ?, ?)",
                            (state, title, time.time() - age))

    def test_failure_keeps_order_and_nothing_is_lost(self):
        self.put("completed", "A")
        self.put("failed", "B")
        with self.assertRaises(OSError):
            notify.deliver(self.db, lambda *_: (_ for _ in ()).throw(OSError()))
        sent = []
        notify.deliver(self.db, lambda *event: sent.append(event))
        self.assertEqual(sent, [("completed", "A"), ("failed", "B")])
        self.assertEqual(self.queue(), [])

    def test_stale_and_unknown_entries_are_dropped(self):
        self.put("completed", "velho", age=notify.STALE_AFTER + 1)
        self.put("???", "x")
        sent = []
        notify.deliver(self.db, lambda *event: sent.append(event))
        self.assertEqual((sent, self.queue()), ([], []))

    def test_command_gets_the_message_on_stdin_only(self):
        out = self.dir / "out"
        program = self.dir / "send"
        program.write_text(f'#!/bin/sh\n{{ echo "$*"; env; cat; }} > {out}\n')
        program.chmod(0o700)
        send = notify.make_sender({"sender": "command", "argv": [str(program), "send-user-msg", "-"]},
                                  {"PATH": "/usr/bin:/bin"})
        send("completed", "$(id)")
        text = out.read_text()
        self.assertTrue(text.startswith("send-user-msg -\n"))
        self.assertTrue(text.endswith('[T3] "$(id)" concluído.'))
        self.assertNotIn("HOME=", text)


class Webhook(unittest.TestCase):
    """The real script, installed in a throwaway folder, against a loopback server."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        (self.dir / "tools").mkdir()
        self.script = self.dir / "tools/notify-webhook.sh"
        shutil.copy(ROOT / "tools/notify-webhook.sh", self.script)
        self.script.chmod(0o700)
        self.token = self.dir / "notify-token.txt"
        self.token.write_text(TOKEN + "\n")
        self.requests, self.status = [], 200
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                test.requests.append((self.path, dict(self.headers), json.loads(body)))
                self.send_response(test.status)
                self.end_headers()
                self.wfile.write(b"private reply")

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.lines = []
        p = patch.object(notify, "log", self.lines.append)
        p.start()
        self.addCleanup(p.stop)

    def sender(self, url=None):
        url = url or f"http://127.0.0.1:{self.server.server_port}/hook"
        return notify.make_sender({"sender": "command", "format": "json",
                                   "argv": [str(self.script), url]}, {"PATH": "/usr/bin:/bin"})

    def test_posts_the_event(self):
        self.sender()("approval", 'Olá "x" \\ $(id)')
        (path, headers, body), = self.requests
        self.assertEqual((path, headers["Authorization"], headers["Content-Type"]),
                         ("/hook", f"Bearer {TOKEN}", "application/json"))
        title = "Olá 'x' \\ $(id)"
        self.assertEqual(body, {"type": "event", "event": "request", "state": "approval",
                                "title": title, "text": f'[T3] "{title}" espera sua aprovação.'})
        self.assertEqual(self.lines, ["delivered approval (exit 0, HTTP 200)"])

    def test_failures_say_why_and_nothing_private(self):
        for status in (302, 401, 500):
            self.status = status
            with self.assertRaises(notify.SendFailed) as caught:
                self.sender()("completed", "A")
            self.assertEqual(str(caught.exception), f"exit 22, HTTP {status}")
        self.assertEqual(self.lines, [])

    def test_bad_settings_send_nothing(self):
        for url in ("http://example.com/", "http://127.0.0.1:1@example.com/", "file:///etc/hosts"):
            with self.assertRaisesRegex(notify.SendFailed, "^exit 2$"):
                self.sender(url)("completed", "A")
        for token in ("", 'a"\nurl = "x', "a b"):
            self.token.write_text(token)
            with self.assertRaisesRegex(notify.SendFailed, "^exit 2$"):
                self.sender()("completed", "A")
        self.assertEqual(self.requests, [])


class Settings(Folder):
    def write(self, text, mode=0o600):
        path = self.dir / "notify.json"
        path.write_text(text)
        path.chmod(mode)

    def test_log_mode(self):
        self.write('{"sender": "log"}')
        with patch.object(notify, "log") as log:
            notify.make_sender(notify.load_config(self.dir), {})("completed", "A")
        log.assert_called_once_with('[T3] "A" concluído.')

    def test_unsafe_files(self):
        self.write('{"sender": "log"}', 0o666)
        with self.assertRaises(ValueError):
            notify.load_config(self.dir)
        (self.dir / "real").write_text('{"sender": "log"}')
        (self.dir / "notify.json").unlink()
        (self.dir / "notify.json").symlink_to(self.dir / "real")
        with self.assertRaises(OSError):
            notify.load_config(self.dir)

    def test_bad_settings(self):
        loose = self.dir / "loose"
        loose.write_text("#!/bin/sh\n")
        loose.chmod(0o777)
        for config in [None, {}, {"sender": "ssh", "host": "x"}, {"sender": "log", "x": 1},
                       {"sender": "command"}, {"sender": "command", "argv": []},
                       {"sender": "command", "argv": "/bin/cat"},
                       {"sender": "command", "argv": ["cat"]},
                       {"sender": "command", "argv": ["/bin/cat", 1]},
                       {"sender": "command", "argv": ["/bin/nope"]},
                       {"sender": "command", "argv": ["/bin/cat"], "format": "xml"},
                       {"sender": "command", "argv": [str(loose)]}]:
            with self.subTest(config=config), self.assertRaises((ValueError, OSError)):
                notify.make_sender(config, {})


class ShellServer(StubT3Server):
    """Streams whatever the test pushes and answers projections."""

    def __init__(self, first, detail=None):
        self.first, self.detail = first, detail or {}
        self.acks, self.stream = 0, None
        super().__init__()

    def push(self, item):
        self._send_json(self.stream[0], {"_tag": "Chunk", "requestId": self.stream[1],
                                         "values": [item]})

    def _dispatch(self, conn, message):
        if message["_tag"] == "Ack":
            self.acks += 1
        elif message.get("tag") == "orchestration.subscribeShell":
            self.stream = (conn, message["id"])
            self.push(self.first)
        elif message.get("tag") == "orchestration.getThreadProjection":
            self.requests.append(message)
            self._send_json(conn, {"_tag": "Exit", "requestId": message["id"],
                                   "exit": {"_tag": "Success", "value": self.detail}})


class Live(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        (self.dir / "userdata").mkdir()
        token = self.dir / "token"
        token.write_text(TOKEN)
        token.chmod(0o600)
        for p in [patch.dict(os.environ, {"HELLT3_T3_HOME": str(self.dir)}),
                  patch.object(hellt3a, "token_path", lambda: str(token)),
                  patch.object(notify, "MAX_RETRY", 0.1)]:
            p.start()
            self.addCleanup(p.stop)
        self.lines = []
        p = patch.object(notify, "log", self.lines.append)
        p.start()
        self.addCleanup(p.stop)

    def wait_for(self, condition):
        deadline = time.time() + 10
        while not condition():
            self.assertLess(time.time(), deadline, self.lines)
            time.sleep(0.02)

    def serve(self, server):
        self.addCleanup(server.stop)
        (self.dir / "userdata/server-runtime.json").write_text(
            json.dumps({"host": "127.0.0.1", "port": server.port}))
        return server

    def test_stream_reconnect_and_no_leaks(self):
        future = "2099-01-01T00:00:0{}.000Z".format
        first = self.serve(ShellServer(snapshot(row("running", "r1", future(1), None))))
        path = self.dir / "notify.sqlite"
        notify.open_store(path).close()
        wake = threading.Event()
        # The daemon normally builds the sender; here the patched log is it.
        for target, args in [(notify.sender_loop, (path, notify.make_sender({"sender": "log"}, {}), wake)),
                             (notify.listener_loop, (path, wake))]:
            threading.Thread(target=target, args=args, daemon=True).start()
        self.wait_for(lambda: first.acks)
        first.push(update(row("completed", "r1", future(2), future(2))))
        self.wait_for(lambda: '[T3] "Tarefa" concluído.' in self.lines)

        # r2 fails and r3 starts while disconnected, on a server at a new port.
        second = self.serve(ShellServer(
            snapshot(row("running", "r3", future(4), None)),
            {"runs": [{"id": "r2", "status": "failed", "completedAt": future(3)}]}))
        first.stream[0].shutdown(2)
        self.wait_for(lambda: '[T3] "Tarefa" falhou.' in self.lines)
        self.assertEqual(second.requests[0]["payload"]["fields"], ["runs"])
        self.assertEqual(self.lines.count('[T3] "Tarefa" concluído.'), 1)
        text = "\n".join(self.lines)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(SECRET_ID, text)


if __name__ == "__main__":
    unittest.main()
