#!/bin/sh
# launchd runs this when anything lands in <data>/restart-trigger. The only
# argument is the data folder, fixed in the plist. The trigger files are never
# read, so all a trigger can cause is one restart of one job of this user.
dir="$1/restart-trigger"
[ -n "$1" ] && [ -d "$dir" ] && [ ! -L "$dir" ] || exit 1
# launchd may run this again once the folder is already empty.
[ -n "$(/bin/ls -A "$dir")" ] || exit 0
# Clear first: launchd keeps calling while anything is left, and a trigger that
# arrives during the restart deserves one of its own.
/usr/bin/find "$dir" -mindepth 1 -delete
/bin/launchctl kickstart -k "gui/$(/usr/bin/id -u)/com.hell.t3bridge"
status=$?
echo "$(/bin/date '+%Y-%m-%dT%H:%M:%S%z') kickstart exit=$status"
exit "$status"
