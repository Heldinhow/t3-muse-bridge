#!/bin/sh
# Runs every test class at the same time; fails if any of them does.
cd "$(dirname "$0")/.." || exit 1
logs=$(mktemp -d) || exit 1
trap 'rm -rf "$logs"' EXIT
export PYTHONDONTWRITEBYTECODE=1
units=$(cd tests && /usr/bin/python3 - <<'PY'
import unittest
def walk(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from walk(item)
        else:
            # A file that fails to import shows up as its own failing unit.
            yield type(item).__module__ + "." + type(item).__name__ if (
                type(item).__name__ != "_FailedTest") else item.id().split(".")[-1]
print("\n".join(sorted(set(walk(unittest.defaultTestLoader.discover("."))))))
PY
)
[ -n "$units" ] || { echo "no tests found"; exit 1; }
for unit in $units; do
  ( cd tests && /usr/bin/python3 -m unittest "$unit" >"$logs/$unit" 2>&1; echo $? >"$logs/$unit.exit" ) &
done
wait
failed=0; total=0
for unit in $units; do
  count=$(sed -n 's/^Ran \([0-9]*\) test.*/\1/p' "$logs/$unit")
  total=$((total + ${count:-0}))
  echo "$unit: ${count:-0} - $(tail -n 1 "$logs/$unit")"
  [ "$(cat "$logs/$unit.exit")" = 0 ] || { failed=1; cat "$logs/$unit"; }
done
echo "total: $total, $([ $failed = 0 ] && echo OK || echo FAILED)"
exit $failed
