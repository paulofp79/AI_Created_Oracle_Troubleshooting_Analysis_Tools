#!/usr/bin/env bash
# Exadata Troubleshooting Toolkit: install, start, stop and check the server.
#
#   ./app.sh install                 create .venv and install the Python packages
#   ./app.sh set-password [NAME]     create a login or change its password (default: admin)
#   ./app.sh users                   list the logins
#   ./app.sh start | stop | restart  run the server in the background
#   ./app.sh status                  is it running, and where
#   ./app.sh logs                    follow the server log (Ctrl+C to quit)
#   ./app.sh run                     run in the foreground (for a systemd unit)
#
# Settings are environment variables, or KEY=VALUE lines in app.env next to this file. The usual ones:
#   EXATK_HOST=0.0.0.0     accept connections from other machines (turns on HTTPS); default 127.0.0.1
#   EXATK_PORT=8079        port
#   EXATK_HOME=/path       database, uploaded files, results and log; default ~/.exadata-toolkit
#   EXATK_PYTHON=/path/to/python   interpreter with the packages installed; default .venv/bin/python
# The complete list is at the top of exatk/config.py.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CMD="${1:-help}"

usage() { sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; }
die() { echo "app.sh: $1" >&2; exit "${2:-1}"; }

# app.env: plain KEY=VALUE lines, nothing is executed. Variables already set in the shell win.
if [[ -f "$DIR/app.env" ]]; then
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line#"${line%%[![:space:]]*}"}"
    [[ -z "$line" || "$line" == \#* || "$line" != *=* ]] && continue
    key="${line%%=*}"; val="${line#*=}"
    [[ "$key" =~ ^EXATK_[A-Z_]+$ ]] || continue
    if [[ "$val" == \"*\" || "$val" == \'*\' ]]; then val="${val:1:${#val}-2}"; fi
    [[ -n "${!key+x}" ]] || export "$key=$val"
  done < "$DIR/app.env"
fi

PY="${EXATK_PYTHON:-$DIR/.venv/bin/python}"
STATE="${EXATK_HOME:-$HOME/.exadata-toolkit}"
PID_FILE="$STATE/app.pid"
LOG_FILE="$STATE/app.log"

need_python() {
  [[ -x "$PY" ]] || die "no Python environment at $PY. Run: ./app.sh install"
  "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || die "Python 3.11 or later is needed, $PY is $("$PY" -V 2>&1)"
  "$PY" -c 'import fastapi, uvicorn, pandas' 2>/dev/null || die "Python packages are missing. Run: ./app.sh install"
}

running_pid() {      # the pid, only if that process really is this app
  local pid
  [[ -f "$PID_FILE" ]] || return 1
  pid="$(cat "$PID_FILE")"
  [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null || return 1
  [[ "$(ps -o args= -p "$pid" 2>/dev/null)" == *"-m exatk"* ]] || return 1
  echo "$pid"
}

url() {
  (cd "$DIR" && "$PY" -c 'from exatk.config import load_settings as l
s = l(); h = "127.0.0.1" if s.host in ("0.0.0.0", "::") else s.host
print("%s://%s:%d" % ("https" if s.tls else "http", h, s.port))')
}

healthy() {
  "$PY" - "$1/api/health" <<'PYEOF' 2>/dev/null
import ssl, sys, urllib.request
ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE   # own machine only
urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx)).open(sys.argv[1], timeout=3)
PYEOF
}

do_install() {
  local base="" venv="$DIR/.venv"
  if [[ -x "$venv/bin/python" ]] && ! "$venv/bin/python" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    die "$venv has $("$venv/bin/python" -V 2>&1), and Python 3.11 or later is needed. Move it away and run ./app.sh install again: mv '$venv' '$venv.old'"
  fi
  for c in "${EXATK_BASE_PYTHON:-}" python3.13 python3.12 python3.11 python3; do
    if [[ -n "$c" ]] && command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then base="$c"; break; fi
  done
  [[ -n "$base" ]] || die "Python 3.11 or later was not found (Oracle Linux: dnf install -y python3.11 python3.11-pip)"
  [[ -x "$venv/bin/python" ]] || "$base" -m venv "$venv"
  "$venv/bin/python" -m pip install -q -r "$DIR/requirements.txt"
  echo "Installed with $("$venv/bin/python" -V). Next: ./app.sh set-password, then ./app.sh start"
}

do_start() {
  local pid addr
  need_python
  if pid="$(running_pid)"; then echo "Already running (pid $pid): $(url)"; return 0; fi
  [[ -d "$STATE" ]] || { mkdir -p "$STATE"; chmod 700 "$STATE"; }
  : >> "$LOG_FILE"; chmod 600 "$LOG_FILE"
  if [[ -z "$(cd "$DIR" && "$PY" -m exatk users | grep -v '^(no logins)$' || true)" ]]; then
    die "no login exists yet. Create the first one (it becomes an admin): ./app.sh set-password"
  fi
  printf '\n==== %s start\n' "$(date '+%F %T')" >> "$LOG_FILE"
  # its own session, so that closing the terminal does not end it (macOS has no setsid command)
  (cd "$DIR" && umask 077 && exec "$PY" -c 'import os, sys; os.setsid(); os.execv(sys.executable, [sys.executable, *sys.argv[1:]])' \
    -m exatk >> "$LOG_FILE" 2>&1 < /dev/null) &
  echo $! > "$PID_FILE"
  addr="$(url)"
  for _ in $(seq 1 60); do
    if healthy "$addr"; then echo "Started: $addr (pid $(cat "$PID_FILE"), log $LOG_FILE)"; return 0; fi
    running_pid >/dev/null || sleep 0.3
    running_pid >/dev/null || break
    sleep 0.5
  done
  echo "app.sh: the server did not come up. Last lines of $LOG_FILE:" >&2
  tail -n 15 "$LOG_FILE" >&2
  running_pid >/dev/null || rm -f "$PID_FILE"
  return 1
}

do_stop() {
  local pid
  if ! pid="$(running_pid)"; then rm -f "$PID_FILE"; echo "Not running."; return 0; fi
  kill -TERM "$pid"
  for _ in $(seq 1 40); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
  if kill -0 "$pid" 2>/dev/null; then kill -KILL "$pid" 2>/dev/null || true; echo "Did not stop in 20 s; killed (pid $pid)."
  else echo "Stopped (pid $pid)."; fi
  rm -f "$PID_FILE"
}

do_status() {
  local pid addr
  if ! pid="$(running_pid)"; then echo "Not running on this host."; return 3; fi
  addr="$(url)"
  echo "Running (pid $pid): $addr"
  if healthy "$addr"; then echo "Health: OK"; else echo "Health: not answering"; fi
  echo "Data and log: $STATE"
}

case "$CMD" in
  install) do_install ;;
  set-password) need_python; cd "$DIR" && exec "$PY" -m exatk set-password --user "${2:-admin}" ;;
  users) need_python; cd "$DIR" && exec "$PY" -m exatk users ;;
  start) do_start ;;
  stop) do_stop ;;
  restart) do_stop; do_start ;;
  status) do_status ;;
  logs) [[ -f "$LOG_FILE" ]] || die "no log yet ($LOG_FILE)"; exec tail -n 50 -F "$LOG_FILE" ;;
  run) need_python; cd "$DIR" && exec "$PY" -m exatk ;;
  help|-h|--help) usage ;;
  *) usage >&2; exit 2 ;;
esac
