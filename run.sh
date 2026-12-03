#!/usr/bin/env bash
# Run the voicebot.
#
#   bash run.sh            full local test: set up Asterisk + firewall (sudo), print the phone-app
#                          settings, start the server and open the page
#   bash run.sh web        server only (no Asterisk setup, no sudo; HOST/PORT from .env)
#                          what a deployed server / the systemd service runs
#   bash run.sh setup      only create .venv and install requirements
#
# Safe to run again any time. Settings come from .env (copy .env.example to .env first). The one server serves the web app, the API,
# the WebSockets and the phone calls.
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODE="${1:-phone}"
say() { printf '\n== %s\n' "$*"; }

# ---- Python environment: .venv in this folder, created and filled on first run
if [ ! -x "$HERE/.venv/bin/python" ]; then
  say "Creating .venv"
  python3 -m venv "$HERE/.venv" || { echo "Could not create a virtualenv (try: sudo apt install python3-venv)"; exit 1; }
fi
PY="$HERE/.venv/bin/python"
if ! "$PY" -c "import fastapi,uvicorn,numpy,scipy,websockets,dotenv,requests,httpx,openpyxl,google.genai,multipart" 2>/dev/null; then
  say "Installing requirements"
  "$PY" -m pip install -q --upgrade pip && "$PY" -m pip install -q -r "$HERE/requirements.txt" || { echo "pip install failed"; exit 1; }
fi
[ "$MODE" = "setup" ] && { echo "Ready. Next: bash run.sh"; exit 0; }

if [ ! -f "$HERE/.env" ]; then
  echo "No .env here. Create it first:  cp .env.example .env   then put the API keys in it."
  exit 1
fi
# PORT and HOST: shell value, else .env, else the default (8000, 127.0.0.1)
env_val() { sed -n "s/^$1=//p" "$HERE/.env" | tail -1; }
PORT="${PORT:-$(env_val PORT)}"; PORT="${PORT:-8000}"
HOST="${HOST:-$(env_val HOST)}"; HOST="${HOST:-127.0.0.1}"
export PORT

if [ "$MODE" = "web" ]; then
  say "Starting the voicebot on port $PORT (no telephony setup)"
  cd "$HERE/backend" && exec "$PY" -m uvicorn main:app --host "$HOST" --port "$PORT"
fi

# ---- Full local phone test
AST="$HERE/deploy/asterisk"

say "1/4 Asterisk (sudo password needed once)"
sudo -v || exit 1
sudo systemctl start asterisk 2>/dev/null
sudo bash "$AST/setup_softphone.sh" | grep -E "Already installed|Adding|Done|backed up" | head -3
PW="$(sudo awk '/^\[iphone-auth\]/{f=1} f&&/^password/{sub(/^password[ ]*=[ ]*/,"");print;exit}' /etc/asterisk/pjsip.conf)"
IP="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1);exit}}')"

say "2/4 Firewall"
if sudo ufw status 2>/dev/null | grep -q "Status: active"; then
  sudo ufw allow 5060/udp >/dev/null && sudo ufw allow 10000:20000/udp >/dev/null && echo "ports opened"
else echo "firewall is off, nothing to do"; fi

say "3/4 PUT THIS IN YOUR PHONE APP (Zoiper or Linphone -> generic SIP account), then keep the app open"
printf '   Server/Domain : %s\n   Port          : 5060\n   Transport     : UDP\n   Username      : iphone\n   Password      : %s\n' "$IP" "$PW"
echo "   (No phone number or ID needed. If the office Wi-Fi blocks it, use the iPhone's Personal Hotspot.)"

say "4/4 Starting the page at http://localhost:$PORT"
echo "To test an INCOMING call instead: dial 700 in the phone app (the bot answers with the settings last saved by 'Use these settings for incoming calls')."
echo "In the page: Realtime streaming -> 'A phone call' -> 'Check phone' -> 'Call Phone'.   Stop everything: Ctrl+C"
( sleep 3; xdg-open "http://localhost:$PORT" >/dev/null 2>&1 ) &
cd "$HERE/backend" && exec "$PY" -m uvicorn main:app --port "$PORT"
