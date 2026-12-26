#!/bin/sh
# Notification sender: POSTs the JSON on stdin to one URL, with a bearer token.
#
#     notify-webhook.sh <url>      (see "format": "json" in notify.py)
#
# The token is read from notify-token.txt in the folder above this one. It goes to
# curl through a pipe, never through argv or the environment. The only output is
# "HTTP <status>"; the exit code is 0 for 200, 22 for another status, 2 for bad
# settings, or curl's own code when there was no answer.
url=$1
case $url in
  *@*) exit 2 ;;
  https://*|http://127.0.0.1:*) ;;
  *) exit 2 ;;
esac
file=$(dirname "$0")/../notify-token.txt
[ -f "$file" ] && [ ! -L "$file" ] && [ -O "$file" ] || exit 2
token=$(cat "$file") || exit 2
# Also keeps a damaged file from adding options to curl's configuration.
case $token in ''|*[!A-Za-z0-9._~+/=-]*) exit 2 ;; esac

exec 3<&0
status=$(printf 'header = "Authorization: Bearer %s"\n' "$token" |
  /usr/bin/curl -q --config - --silent --noproxy '*' --connect-timeout 10 --max-time 30 \
    --header 'Content-Type: application/json' --data-binary @/dev/fd/3 \
    --output /dev/null --write-out '%{http_code}' --url "$url")
code=$?
[ $code = 0 ] || exit $code
echo "HTTP $status"
[ "$status" = 200 ] || exit 22
