"""The daemon: its allowlist, its handling of hostile files, and real runs."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "bridge"), str(ROOT / "tools")]
import bridge

R, A, W = (["python3", f"hellt3{x}.py"] for x in "raw")


class Allowlist(unittest.TestCase):
    def test_allowed(self):
        for argv in [
            ["bridge-ping"], R + ["schema"], R + ["health"], R + ["status"],
            A + ["issue-token"], A + ["pending"], A + ["renew"],
            A + ["answer", "runtime-request:a:b%3Ac", "approve", "--user-approved"],
            A + ["answer", "r1", "deny", "--user-approved"], A + ["answer", "r1", "Postgres"],
            W + ["start", "/p", "oi", "--wait"], W + ["send", "t1", "oi"],
            W + ["show", "t1"], W + ["list", "p1"], W + ["add-project", "/p"],
        ]:
            with self.subTest(argv=argv):
                self.assertIsNone(bridge.validate(argv))

    def test_refused(self):
        for argv in [
            None, "bridge-ping", [], [1], ["bridge-ping", "x"], ["sh", "-c", "id"],
            ["python3"], ["python3", "-c", "print(1)"], ["python3", "/tmp/hellt3r.py", "health"],
            ["python3", "../tools/hellt3r.py", "health"], ["/usr/bin/python3", "hellt3r.py", "health"],
            R, R + ["dump"], R + ["health", "x"], R + ["health\n"], A + ["revoke"],
            A + ["pending", "x"], A + ["answer", "r1", "approve"], A + ["answer", "r1", "deny"],
            A + ["answer", "r1", "texto", "--user-approved"], A + ["answer", "../x", "oi"],
            A + ["answer", "r1", "-x"], A + ["answer", "r1", "  "], A + ["answer", "r1", "a\x00"],
            A + ["answer", "r1", "x" * 4001], A + ["answer", "r" * 801, "x"],
            W + ["settle", "t1"], W + ["start", "p1", "oi", "--base-dir", "/x"],
        ]:
            with self.subTest(argv=argv):
                self.assertIsInstance(bridge.validate(argv), str)

    def test_request_envelope(self):
        def parse(**request):
            return bridge.parse_request(json.dumps(request).encode(), "x")
        ping = ["bridge-ping"]
        self.assertEqual(parse(id="x", argv=ping), (ping, bridge.DEFAULT_TIMEOUT))
        self.assertEqual(parse(argv=A + ["renew"], timeout=1)[1], bridge.MAX_TIMEOUT)
        for bad in [dict(env={}), dict(env={"HELLT3_T3CLI": "/tmp/x"}), dict(cwd="/"),
                    dict(id="../x"), dict(id=7), dict(timeout=0), dict(timeout=601),
                    dict(timeout=True), dict(timeout="9"), dict(timeout=float("nan"))]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse(**dict({"argv": ping}, **bad))
        for raw in (b"", b"[]", b"\xff", b"[" * 100000):
            with self.subTest(raw=raw[:5]), self.assertRaises(ValueError):
                bridge.parse_request(raw, "x")


class Mailbox(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.data, self.app = self.tmp / "data", self.tmp / "app"
        self.tools = self.app / "tools"
        self.tools.mkdir(parents=True)
        for module, name, value in [
                (bridge, "DATA", self.data), (bridge, "INBOX", self.data / "inbox"),
                (bridge, "OUTBOX", self.data / "outbox"), (bridge, "DONE", self.data / "done"),
                (bridge, "TOOLS", self.tools), (bridge, "KILL_GRACE", 1)]:
            p = patch.object(module, name, value)
            p.start()
            self.addCleanup(p.stop)
        quiet = patch.object(bridge, "log")
        quiet.start()
        self.addCleanup(quiet.stop)
        bridge.prepare_folders()

    def put(self, name, request):
        path = bridge.INBOX / name
        path.write_text(request if isinstance(request, str) else json.dumps(request))
        return path

    def result(self, request_id):
        return json.loads((bridge.OUTBOX / f"{request_id}.json").read_text())

    def tool(self, body, name="hellt3r.py"):
        (self.tools / name).write_text(body)

    def test_ping_round_trip_and_audit(self):
        path = self.put("a1.json", {"id": "a1", "argv": ["bridge-ping"]})
        bridge.execute(*bridge.accept(path))
        self.assertTrue(json.loads(self.result("a1")["stdout"])["pong"])
        self.assertFalse(path.exists())
        self.assertEqual(sorted(p.name for p in bridge.DONE.iterdir()),
                         ["a1.request.json", "a1.result.json"])
        for p in [*bridge.DONE.iterdir(), *bridge.OUTBOX.iterdir()]:
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)

    def test_audit_keeps_no_output(self):
        self.tool("print('SEGREDO')")
        bridge.execute("s", R + ["health"], 10)
        self.assertIn("SEGREDO", self.result("s")["stdout"])
        self.assertNotIn("SEGREDO", (bridge.DONE / "s.result.json").read_text())

    def test_an_id_never_runs_twice(self):
        ping = {"argv": ["bridge-ping"]}
        self.assertIsNotNone(bridge.accept(self.put("dup.json", ping)))
        self.assertIsNone(bridge.accept(self.put("dup.json", ping)))
        self.assertEqual(list(bridge.INBOX.iterdir()), [])

    def test_restart_reports_instead_of_repeating(self):
        bridge.accept(self.put("cut.json", {"argv": W + ["send", "t1", "oi"]}))
        bridge.recover()
        self.assertIn("interrupted", self.result("cut")["error"])

    def test_hostile_entries(self):
        secret = self.tmp / "secret"
        secret.write_text('{"argv": ["bridge-ping"]}')
        (bridge.INBOX / "link.json").symlink_to(secret)
        os.mkfifo(bridge.INBOX / "fifo.json")
        (bridge.INBOX / "folder.json").mkdir()
        self.put("..json", {"argv": ["bridge-ping"]})
        self.put("a b.json", {"argv": ["bridge-ping"]})
        self.put("x" * 129 + ".json", {"argv": ["bridge-ping"]})
        self.put("big.json", " " * (bridge.MAX_REQUEST + 1))
        self.put("escape.json", {"id": "../../notify", "argv": ["bridge-ping"]})
        for path in sorted(bridge.INBOX.iterdir()):
            with self.subTest(name=path.name[:12]):
                self.assertIsNone(bridge.accept(path))
        self.assertEqual(list(bridge.INBOX.iterdir()), [])
        self.assertTrue(secret.exists())
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["app", "data", "secret"])
        self.assertFalse(self.result("escape")["ok"])

    def test_half_written_request_gets_time_to_finish(self):
        path = self.put("slow.json", '{"argv": ["bri')
        self.assertIsNone(bridge.accept(path))
        self.assertTrue(path.exists())
        os.utime(path, (time.time() - 60,) * 2)
        self.assertIsNone(bridge.accept(path))
        self.assertIn("not valid JSON", self.result("slow")["error"])

    def test_output_is_capped_while_reading(self):
        self.tool("import sys\nsys.stdout.write('x' * 5_000_000)\nsys.stderr.write('e')")
        result = bridge.run_tool(R + ["health"], 30)
        self.assertEqual(len(result["stdout"]), bridge.MAX_OUTPUT)
        self.assertEqual((result["stderr"], result["truncated"], result["exit_code"]),
                         ("e", True, 0))

    def test_timeout_stops_the_whole_process_group(self):
        pid_file = self.tmp / "pid"
        self.tool("import subprocess,sys,time\n"
                  "p=subprocess.Popen(['/bin/sleep','60'])\n"
                  f"open({str(pid_file)!r},'w').write(str(p.pid))\ntime.sleep(60)")
        result = bridge.run_tool(R + ["health"], 1)
        self.assertFalse(result["ok"])
        self.assertIn("timeout", result["error"])
        time.sleep(0.2)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pid_file.read_text()), 0)

    def test_child_environment_and_no_shell(self):
        self.tool("import json,os,sys\nprint(json.dumps([dict(os.environ),sys.argv[1:]]))",
                  "hellt3a.py")
        with patch.dict(os.environ, {"AWS_SECRET_ACCESS_KEY": "s", "PYTHONPATH": "/x"}):
            out = bridge.run_tool(A + ["answer", "r1", "$(id); `id`"], 10)["stdout"]
        env, argv = json.loads(out)
        self.assertFalse({"AWS_SECRET_ACCESS_KEY", "PYTHONPATH"} & set(env))
        self.assertEqual(argv, ["answer", "r1", "$(id); `id`"])


class Daemon(unittest.TestCase):
    """The real process, with stand-in tools beside it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = self.tmp / "data"
        shutil.copytree(ROOT / "bridge", self.tmp / "app/bridge")
        shutil.copytree(ROOT / "tools", self.tmp / "app/tools",
                        ignore=shutil.ignore_patterns(".hellt3a-token*"))
        cli = self.tmp / "t3"
        cli.write_text("#!/bin/sh\ncase \"$*\" in *--wait*) exec sleep 60;; esac\necho done\n")
        cli.chmod(0o700)
        self.env = dict(os.environ, HOME=str(self.tmp), HELLT3_DATA=str(self.data),
                        HELLT3_T3CLI=str(cli))
        self.start()

    def start(self):
        self.proc = subprocess.Popen(
            [sys.executable, "-I", str(self.tmp / "app/bridge/bridge.py")], env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(self.proc.stdout.close)
        self.addCleanup(self.proc.wait)
        self.addCleanup(self.proc.kill)
        self.assertIn("watching", self.proc.stdout.readline())

    def ask(self, name, argv):
        draft = self.data / f"{name}.tmp"
        draft.write_text(json.dumps({"id": name, "argv": argv}))
        os.replace(draft, self.data / "inbox" / f"{name}.json")

    def reply(self, name, seconds=10):
        path = self.data / "outbox" / f"{name}.json"
        deadline = time.time() + seconds
        while not path.exists():
            self.assertLess(time.time(), deadline, f"no reply to {name}")
            time.sleep(0.05)
        return json.loads(path.read_text())

    def test_waiting_call_does_not_block_and_is_not_repeated(self):
        self.ask("a", W + ["send", "t1", "longo", "--wait"])
        self.ask("b", W + ["send", "t1", "curto"])
        self.assertEqual(self.reply("b")["stdout"], "done\n")
        self.assertFalse((self.data / "outbox/a.json").exists())
        self.proc.send_signal(signal.SIGTERM)
        self.proc.wait(10)
        self.start()
        self.assertFalse(self.reply("a").get("exit_code") == 0)
        self.assertEqual(list((self.data / "inbox").iterdir()), [])

    def test_only_one_daemon_serves_a_mailbox(self):
        second = subprocess.run([sys.executable, "-I", str(self.tmp / "app/bridge/bridge.py")],
                                env=self.env, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(second.returncode, 0)

    def test_no_network_listener(self):
        out = subprocess.run(["/usr/sbin/lsof", "-nP", "-a", "-i", "-p", str(self.proc.pid)],
                             capture_output=True, text=True).stdout
        self.assertEqual(out, "")


if __name__ == "__main__":
    unittest.main()
