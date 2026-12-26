#!/usr/bin/env python3
"""hellt3w: fallback writer that asks T3 Code to do work via its `t3` CLI.

    hellt3w.py start <project> <message> [--title <title>]
                     [--worktree <ref> [--branch <name>]] [--wait]
    hellt3w.py send <thread-id> <message> [--wait]
    hellt3w.py show <thread-id>
    hellt3w.py list <project>
    hellt3w.py add-project <absolute-path> [--title <title>]

<project> is a project id or an absolute path inside the project. The CLI's
output and exit code are passed through; with --wait, 0 = completed, 1 = the
run failed, 2 = the agent is waiting for an answer.

build_call() is the only place these arguments are validated. The daemon
imports it, so the mailbox and the command line accept exactly the same calls.
The message goes to the CLI on stdin, never in its argv.
"""
import json
import os
import re
import subprocess
import sys

DEFAULT_CLI = os.path.expanduser("~/.t3/bin/t3")
CLI_TIMEOUT = 560  # inside the daemon's 600 s ceiling
MAX_MESSAGE = 20_000
MAX_PATH = 500
MAX_TITLE = 200

# Covers every id T3 mints: plain UUIDs, mcp:<uuid>, mcp:launch:<sha256>, ...
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9:%_.-]{0,199}")
GIT_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
USAGE = "usage: hellt3w.py start|send|show|list|add-project ..."


class Refused(ValueError):
    """The arguments are not a call this tool makes."""


def _need(condition, message):
    if not condition:
        raise Refused(message)


def _absolute_path(value):
    return value.startswith("/") and value.isprintable() and len(value) <= MAX_PATH


def _project(value):
    _need(IDENTIFIER.fullmatch(value) or _absolute_path(value),
          "project must be an id or an absolute path")
    return value


def _thread(value):
    _need(IDENTIFIER.fullmatch(value), "invalid thread id")
    return value


def _title(value):
    _need(value.strip() and value.isprintable() and len(value) <= MAX_TITLE
          and not value.startswith("-"), "invalid title")
    return value


def _ref(value):
    _need(GIT_REF.fullmatch(value) and ".." not in value and "//" not in value
          and not value.endswith(("/", ".", ".lock")), "invalid git ref")
    return value


def _message(value):
    _need(value.strip() and "\x00" not in value, "message is empty or invalid")
    _need(len(value) <= MAX_MESSAGE, f"message is over {MAX_MESSAGE} characters")
    return value


def _options(tail, allowed):
    """Parse `--name value` pairs (validator) and bare flags (None)."""
    found = {}
    rest = list(tail)
    while rest:
        name = rest.pop(0)
        _need(name in allowed, "argument not allowed")
        _need(name not in found, f"{name} given twice")
        check = allowed[name]
        if check is None:
            found[name] = None
        else:
            _need(rest, f"{name} needs a value")
            found[name] = check(rest.pop(0))
    return [part for name, value in found.items()
            for part in ([name] if value is None else [name, value])]


def build_call(args):
    """Translate our arguments into (t3 argv, stdin text or None), or refuse."""
    _need(args, USAGE)
    command, rest = args[0], args[1:]
    if command == "start":
        _need(len(rest) >= 2, "start needs a project and a message")
        project, message = _project(rest[0]), _message(rest[1])
        options = _options(rest[2:], {"--title": _title, "--worktree": _ref,
                                      "--branch": _ref, "--wait": None})
        _need("--branch" not in options or "--worktree" in options,
              "--branch needs --worktree")
        return ["thread", "start", project, "-", *options, "--json"], message
    if command == "send":
        _need(len(rest) >= 2, "send needs a thread id and a message")
        thread, message = _thread(rest[0]), _message(rest[1])
        options = _options(rest[2:], {"--wait": None})
        return ["thread", "send", thread, "-", *options, "--json"], message
    if command == "show":
        _need(len(rest) == 1, "show needs exactly a thread id")
        return ["thread", "show", _thread(rest[0]), "--json"], None
    if command == "list":
        _need(len(rest) == 1, "list needs exactly a project")
        return ["thread", "list", "--project", _project(rest[0]), "--json"], None
    if command == "add-project":
        _need(rest and _absolute_path(rest[0]), "add-project needs an absolute path")
        # `t3 project add` has no --json; its plain output is passed through.
        return ["project", "add", rest[0],
                *_options(rest[1:], {"--title": _title})], None
    raise Refused(USAGE)


def fail(code, message, status):
    print(json.dumps({"error": code, "message": message}), file=sys.stderr)
    return status


def main(argv):
    try:
        call, message = build_call(argv[1:])
    except Refused as e:
        return fail("USAGE", str(e), 2)
    cli = os.environ.get("HELLT3_T3CLI", DEFAULT_CLI)
    if not os.path.isfile(cli) or not os.access(cli, os.X_OK):
        return fail("T3CLI_NOT_FOUND", f"t3 CLI not found or not executable: {cli}", 5)
    try:
        # stdout and stderr are inherited, so the daemon's cap applies to them.
        return subprocess.run([cli, *call], timeout=CLI_TIMEOUT,
                              input=(message or "").encode("utf-8", "replace")
                              ).returncode
    except subprocess.TimeoutExpired:
        return fail("T3CLI_TIMEOUT", f"t3 CLI timed out after {CLI_TIMEOUT}s", 5)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
