"""hellt3w: what it accepts, what it refuses, and what reaches the t3 CLI."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import hellt3w

THREAD = "mcp:launch:" + "a" * 64


class BuildCall(unittest.TestCase):
    def test_accepted_calls(self):
        for args, call, text in [
            (["start", "/p/app", "oi"], ["thread", "start", "/p/app", "-", "--json"], "oi"),
            (["start", "p1", "oi", "--worktree", "main", "--branch", "feat/x",
              "--title", "Meu título", "--wait"],
             ["thread", "start", "p1", "-", "--worktree", "main", "--branch", "feat/x",
              "--title", "Meu título", "--wait", "--json"], "oi"),
            (["send", THREAD, "--not-a-flag"], ["thread", "send", THREAD, "-", "--json"],
             "--not-a-flag"),
            (["show", "mcp:3aa2964a-fe11-4000-8000-000000000000"],
             ["thread", "show", "mcp:3aa2964a-fe11-4000-8000-000000000000", "--json"], None),
            (["list", "p1"], ["thread", "list", "--project", "p1", "--json"], None),
            (["add-project", "/p/app", "--title", "App"],
             ["project", "add", "/p/app", "--title", "App"], None),
        ]:
            with self.subTest(args=args):
                self.assertEqual(hellt3w.build_call(args), (call, text))

    def test_refused_calls(self):
        for args in [
            [], ["remove", "x"], ["start"], ["start", "p1"], ["list"], ["list", "a", "b"],
            ["start", "--base-dir=/x", "oi"], ["start", "../up", "oi"], ["start", "p1", "  "],
            ["start", "p1", "a\x00b"], ["start", "p1", "x" * 20001],
            ["start", "p1", "oi", "--base-dir", "/x"], ["start", "p1", "oi", "--wait", "--wait"],
            ["start", "p1", "oi", "--worktree"], ["start", "p1", "oi", "--branch", "b"],
            ["start", "p1", "oi", "--worktree", "main\n"],
            ["start", "p1", "oi", "--worktree", "a/../b"],
            ["start", "p1", "oi", "--worktree", "--force"],
            ["start", "p1", "oi", "--output-schema", "/etc/passwd"],
            ["send", "-x", "oi"], ["send", THREAD + "\n", "oi"], ["send", THREAD, "oi", "--fresh"],
            ["show", "a b"], ["show", THREAD, "--wait"],
            ["add-project", "relative"], ["add-project", "/a\n/b"],
            ["add-project", "/p", "--track", "/q"], ["add-project", "/p", "--title", "-x"],
        ]:
            with self.subTest(args=args), self.assertRaises(hellt3w.Refused):
                hellt3w.build_call(args)


class Cli(unittest.TestCase):
    def run_tool(self, *args, code=0):
        with tempfile.TemporaryDirectory() as tmp:
            cli = Path(tmp) / "t3"
            cli.write_text(f"#!{sys.executable}\nimport json,sys\n"
                           "print(json.dumps([sys.argv[1:], sys.stdin.read()]))\n"
                           f"raise SystemExit({code})\n")
            cli.chmod(0o700)
            return subprocess.run([sys.executable, str(TOOLS / "hellt3w.py"), *args],
                                  env=dict(os.environ, HELLT3_T3CLI=str(cli)),
                                  capture_output=True, text=True)

    def test_message_travels_on_stdin_only(self):
        argv, stdin = json.loads(self.run_tool("send", "t1", "olá $(id)").stdout)
        self.assertEqual(argv, ["thread", "send", "t1", "-", "--json"])
        self.assertEqual(stdin, "olá $(id)")

    def test_exit_code_passes_through(self):
        self.assertEqual(self.run_tool("send", "t1", "x", "--wait", code=2).returncode, 2)

    def test_refusal_is_json_on_stderr(self):
        proc = self.run_tool("nope")
        self.assertEqual((proc.returncode, proc.stdout), (2, ""))
        self.assertEqual(json.loads(proc.stderr)["error"], "USAGE")


if __name__ == "__main__":
    unittest.main()
