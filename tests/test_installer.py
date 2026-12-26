"""The installer in a throwaway home with a stand-in launchctl."""
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "installer"))
import install

# Keeps one pid file per loaded job and really runs the bridge's own plist.
LAUNCHCTL = f"""#!{sys.executable}
import os, plistlib, signal, subprocess, sys
from pathlib import Path
state = Path(os.environ["FAKE_STATE"])
verb, target = sys.argv[1], sys.argv[-1]
with open(state / "calls", "a") as f: f.write(" ".join(sys.argv[1:]) + "\\n")
if verb == "bootstrap":
    plist = plistlib.loads(Path(target).read_bytes())
    pid = 0
    if plist.get("RunAtLoad"):
        with open(plist["StandardOutPath"], "a") as out:
            pid = subprocess.Popen(plist["ProgramArguments"], stdout=out, stderr=out,
                                   start_new_session=True).pid
    (state / plist["Label"]).write_text(str(pid))
    sys.exit(0)
job = state / target.split("/")[-1]
if not job.exists(): sys.exit(113)
if verb == "bootout":
    pid = int(job.read_text())
    if pid: os.kill(pid, signal.SIGTERM)
    job.unlink()
"""


class Installer(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="hell <&> "))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.state = self.home / "launchd"
        self.state.mkdir()
        fake = self.home / "launchctl"
        fake.write_text(LAUNCHCTL)
        fake.chmod(0o700)
        db = self.home / "t3.sqlite"
        subprocess.run(["/usr/bin/sqlite3", str(db), "create table x(y)"], check=True)
        self.env = dict(os.environ, HOME=str(self.home), FAKE_STATE=str(self.state),
                        HELLT3_DB=str(db), HELLT3_T3_HOME=str(self.home / "no-t3"))
        self.app = self.home / ".hell-t3-bridge"
        self.data = self.home / "hell-t3-bridge-data"
        self.fake = fake
        self.addCleanup(self.run_installer, "uninstall")

    def run_installer(self, command, uid=None):
        script = ("import sys; sys.path.insert(0, sys.argv[1]); import install, os; "
                  "install.LAUNCHCTL = sys.argv[2]; "
                  + ("os.geteuid = lambda: 0; " if uid == 0 else "")
                  + "raise SystemExit(install.main(['install', sys.argv[3]]))")
        return subprocess.run([sys.executable, "-B", "-c", script, str(ROOT / "installer"),
                               str(self.fake), command], env=self.env,
                              capture_output=True, text=True, timeout=120)

    def test_life_cycle(self):
        proc = self.run_installer("install")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"bridge-ping +ok\nhealth +ok\npending +waiting for a token")
        for path in [self.app, self.data, self.data / "inbox", self.app / "tools"]:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
        self.assertEqual(json.loads((self.app / "notify.json").read_text()), {"sender": "log"})
        for label in (install.BRIDGE, install.RESTARTER):
            plist = plistlib.loads(
                (self.home / f"Library/LaunchAgents/{label}.plist").read_bytes())
            self.assertEqual(plist["Label"], label)
            self.assertIn(str(self.home), json.dumps(plist, ensure_ascii=False))
        self.assertEqual(list(self.app.rglob(".draft-*")), [])
        self.assertFalse((self.app / "tools/.hellt3a-token").exists())
        self.assertEqual(self.run_installer("status").returncode, 0)

        # Installing again keeps settings and the token file.
        (self.app / "notify.json").write_text('{"sender":  "log"}')
        (self.app / "tools/.hellt3a-token").write_text("x")
        again = self.run_installer("install")
        self.assertEqual((self.app / "notify.json").read_text(), '{"sender":  "log"}')
        # A token that cannot be used is a fault, unlike one not issued yet.
        self.assertEqual(again.returncode, 1, again.stdout)

        proc = self.run_installer("uninstall")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("revoke", proc.stdout)
        self.assertEqual(list((self.home / "Library/LaunchAgents").iterdir()), [])
        self.assertFalse((self.app / "bridge/bridge.py").exists())
        self.assertTrue((self.data / "done").is_dir())
        self.assertEqual(self.run_installer("status").returncode, 1)

    def test_refuses_root(self):
        proc = self.run_installer("install", uid=0)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("sudo", proc.stderr)
        self.assertFalse(self.app.exists())

    def test_waiting_requests_stop_an_install(self):
        (self.data / "inbox").mkdir(parents=True)
        (self.data / "inbox/x.json").write_text("{}")
        proc = self.run_installer("install")
        self.assertEqual(proc.returncode, 1)
        self.assertFalse(self.app.exists())
        (self.data / "inbox/x.json").unlink()

    def test_restarter_clears_triggers_and_restarts_once(self):
        trigger = self.home / "restart-trigger"
        trigger.mkdir()
        (trigger / "go; rm -rf x").write_text("$(id)")
        (trigger / ".hidden").mkdir()
        script = self.home / "restart.sh"
        text = (ROOT / "bridge/restart-bridge.sh").read_text()
        self.assertIn("/bin/launchctl kickstart", text)
        script.write_text(text.replace("/bin/launchctl", '"$FAKE"'))
        for _ in range(2):
            subprocess.run(["/bin/sh", str(script), str(self.home)],
                           env=dict(self.env, FAKE=str(self.fake)), capture_output=True)
        self.assertEqual(list(trigger.iterdir()), [])
        self.assertEqual((self.state / "calls").read_text(),
                         f"kickstart -k gui/{os.getuid()}/com.hell.t3bridge\n")


class NoOutsideContact(unittest.TestCase):
    def test_shipped_code_names_no_remote_address(self):
        for path in [*ROOT.glob("tools/*"), *ROOT.glob("bridge/*"), *ROOT.glob("installer/*.py")]:
            if path.is_file():
                text = path.read_text().replace("http://www.apple.com/DTDs/PropertyList-1.0.dtd", "")
                # The webhook's address comes from notify.json, never from the code.
                text = text.replace("https://*|http://127.0.0.1:*", "")
                with self.subTest(path=path.name):
                    self.assertIsNone(re.search(r"https?://|\bssh\b|urlopen|http\.client", text))


if __name__ == "__main__":
    unittest.main()
