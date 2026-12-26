#!/usr/bin/env python3
"""Installs, inspects and removes the bridge for the current user.

    python3 installer/install.py install      place files, load both jobs, probe
    python3 installer/install.py status       report without changing anything
    python3 installer/install.py uninstall    unload jobs, remove plists and code

Nothing here runs on its own: there is no package manager hook of any kind.
install never issues a token; it says how to when there is none.

    ~/.hell-t3-bridge/        code, token, notify.json, notify.sqlite
    ~/hell-t3-bridge-data/    inbox outbox done restart-trigger, logs
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from xml.sax.saxutils import escape

REPO = Path(__file__).resolve().parents[1]
HOME = Path(os.path.expanduser("~"))
APP = HOME / ".hell-t3-bridge"
DATA = HOME / "hell-t3-bridge-data"
AGENTS = HOME / "Library" / "LaunchAgents"
TOKEN = APP / "tools" / ".hellt3a-token"
PYTHON = "/usr/bin/python3"
LAUNCHCTL = "/bin/launchctl"
BRIDGE, RESTARTER = "com.hell.t3bridge", "com.hell.t3bridge-restarter"
FILES = {
    "tools/hellt3a.py": 0o600, "tools/hellt3r.py": 0o600, "tools/hellt3w.py": 0o600,
    "tools/notify-webhook.sh": 0o700,
    "bridge/bridge.py": 0o600, "bridge/notify.py": 0o600,
    "bridge/restart-bridge.sh": 0o700,
}
FOLDERS = [APP, APP / "tools", APP / "bridge", DATA, DATA / "inbox",
           DATA / "outbox", DATA / "done", DATA / "restart-trigger"]
JOB_WAIT = 10
DRAIN_WAIT = 15
PROBES = [("bridge-ping", ["bridge-ping"], 30),
          ("health", ["python3", "hellt3r.py", "health"], 75),
          ("pending", ["python3", "hellt3a.py", "pending"], 75)]


class Failure(Exception):
    """Expected; the message is all the user needs."""


def wait_until(condition, seconds):
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True


def write_atomic(target, data, mode):
    fd, draft = tempfile.mkstemp(dir=str(target.parent), prefix=".draft-")
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(draft, target)
    except BaseException:
        os.unlink(draft)
        raise


def preflight():
    if sys.platform != "darwin":
        raise Failure("this bridge only runs on macOS")
    if os.geteuid() == 0:
        raise Failure("these jobs belong to your own user; run without sudo")


# --- launchd ---------------------------------------------------------------------

def launchctl(*args):
    return subprocess.run([LAUNCHCTL, *args], stdin=subprocess.DEVNULL, timeout=30,
                          capture_output=True, text=True)


def domain():
    return f"gui/{os.getuid()}"


def loaded(label):
    return launchctl("print", f"{domain()}/{label}").returncode == 0


def unload(label):
    if loaded(label):
        launchctl("bootout", f"{domain()}/{label}")
        if not wait_until(lambda: not loaded(label), JOB_WAIT):
            raise Failure(f"could not unload {label}")


def load(label):
    # Right after a bootout, launchd can refuse for a moment; what it lists,
    # not an exit code, says whether the job is there.
    def attempt():
        if loaded(label):
            return True
        launchctl("bootstrap", domain(), str(AGENTS / f"{label}.plist"))
        return loaded(label)
    if not wait_until(attempt, JOB_WAIT):
        raise Failure(f"could not load {label}")


# --- mailbox ---------------------------------------------------------------------

def busy():
    """Requests waiting in inbox/ or accepted and not finished yet."""
    if not DATA.is_dir():
        return 0
    running = [p for p in (DATA / "done").glob("*.request.json")
               if not (DATA / "done" / p.name.replace(".request.", ".result.")).exists()]
    return len(running) + len(list((DATA / "inbox").glob("*.json")))


def probe(argv, seconds):
    """Ask the running bridge and return (ok, detail, error code)."""
    name = f"install-{uuid.uuid4().hex}"
    request, reply = DATA / "inbox" / f"{name}.json", DATA / "outbox" / f"{name}.json"
    write_atomic(request, json.dumps({"id": name, "argv": argv, "timeout": 60}).encode(), 0o600)
    if not wait_until(reply.exists, seconds):
        try:
            request.unlink()      # or it would run later with nobody waiting
        except FileNotFoundError:
            pass
        return False, f"no answer; see {DATA / 'bridge.log'}", None
    result = json.loads(reply.read_text())
    if result.get("ok") and result.get("exit_code") == 0:
        return True, "ok", None
    try:
        code = json.loads(result.get("stderr") or result.get("stdout") or "")["error"]
    except (ValueError, KeyError, TypeError):
        code = None
    return False, result.get("error") or code or f"exit {result.get('exit_code')}", code


def run_probes():
    """Return True when the bridge works, with or without a token yet."""
    healthy = True
    for name, argv, seconds in PROBES:
        ok, detail, code = probe(argv, seconds)
        if code == "NO_TOKEN":
            print(f"{name:32} waiting for a token (not a fault)")
            print(f"    next: {PYTHON} {APP}/tools/hellt3a.py issue-token")
            continue
        print(f"{name:32} {detail}")
        healthy = healthy and ok
    return healthy


# --- subcommands -----------------------------------------------------------------

def install():
    if subprocess.run([PYTHON, "--version"], capture_output=True).returncode:
        raise Failure(f"{PYTHON} does not run; try xcode-select --install")
    # Read everything first, so a damaged checkout fails before any change.
    files = {APP / name: ((REPO / name).read_bytes(), mode) for name, mode in FILES.items()}
    plists = {}
    for label in (BRIDGE, RESTARTER):
        text = (REPO / "bridge" / f"{label}.plist").read_text()
        text = text.replace("__APP__", escape(str(APP))).replace("__DATA__", escape(str(DATA)))
        plists[AGENTS / f"{label}.plist"] = text.encode()

    if loaded(BRIDGE):
        wait_until(lambda: not busy(), DRAIN_WAIT)
    if busy():
        raise Failure(f"requests are waiting or running in {DATA}; nothing was "
                      "changed. Let them finish or remove them, then try again")
    unload(RESTARTER)             # first, so it cannot revive the bridge
    unload(BRIDGE)

    for folder in FOLDERS:
        folder.mkdir(mode=0o700, exist_ok=True)
        if folder.is_symlink():
            raise Failure(f"{folder} must not be a symlink")
        folder.chmod(0o700)
    AGENTS.mkdir(parents=True, exist_ok=True)
    for target, (data, mode) in files.items():
        write_atomic(target, data, mode)
    if not os.path.lexists(APP / "notify.json"):
        write_atomic(APP / "notify.json", b'{"sender": "log"}\n', 0o600)
    for target, data in plists.items():
        write_atomic(target, data, 0o644)
    print(f"placed code in {APP}, mailbox in {DATA}, jobs in {AGENTS}")
    load(BRIDGE)
    load(RESTARTER)
    if not run_probes():
        raise Failure("files and jobs are in place, but a probe failed")
    print("install complete")


def status():
    healthy = True
    for name in FILES:
        target = APP / name
        state = ("missing" if not target.is_file() else "ok"
                 if target.read_bytes() == (REPO / name).read_bytes()
                 else "differs from this checkout")
        healthy = healthy and state == "ok"
        print(f"{name:32} {state}")
    jobs = {label: loaded(label) for label in (BRIDGE, RESTARTER)}
    for label, up in jobs.items():
        print(f"{label:32} {'loaded' if up else 'not loaded'}")
    print(f"{'token file':32} {'present' if TOKEN.is_file() else 'missing'}")
    if jobs[BRIDGE] and (DATA / "inbox").is_dir():
        healthy = run_probes() and healthy
    if not (healthy and all(jobs.values())):
        raise Failure("the bridge is not fully installed and running")


def uninstall():
    unload(RESTARTER)
    unload(BRIDGE)
    for path in [*(AGENTS / f"{label}.plist" for label in (BRIDGE, RESTARTER)),
                 *(APP / name for name in FILES)]:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    print("jobs unloaded; plists and code removed")
    print(f"kept: {DATA} (mailbox, audit, logs) and settings in {APP}")
    if TOKEN.exists():
        print(f"the token still works. To end it: ~/.t3/bin/t3 auth session list, "
              f"~/.t3/bin/t3 auth session revoke <id>, then delete {TOKEN}")


def main(argv):
    commands = {"install": install, "status": status, "uninstall": uninstall}
    if len(argv) != 2 or argv[1] not in commands:
        print("usage: install.py install|status|uninstall", file=sys.stderr)
        return 2
    try:
        preflight()
        commands[argv[1]]()
        return 0
    except (Failure, OSError, subprocess.SubprocessError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
