#!/usr/bin/env bash
# Lets a free SIP app on your phone (Zoiper, Linphone, ...) act as the
# "mobile number" the agent calls -- no SIP trunk, no telecom account.
# Must be run as root, and only after setup_asterisk.sh:
#
#   sudo bash asterisk/setup_softphone.sh
#
# What it does: appends the phone endpoint (softphone.conf.sample) to
# /etc/asterisk/pjsip.conf and extensions.conf with a random password, backs
# both files up first, reloads Asterisk, and prints what to type into the app.
# Safe to re-run: it skips if the block is already there.
#
# Checked against a throwaway Asterisk 18.10 with a scripted phone: it
# registers, an echo call returns the caller's audio, Asterisk can call the
# phone, and the agent's AudioSocket code passes audio both ways.

set -euo pipefail

AST_ETC="${AST_ETC:-/etc/asterisk}"
ASTERISK_CMD="${ASTERISK_CMD:-asterisk}"  # both overridable only so the script can be tested against a scratch directory

if [[ "${EUID}" -ne 0 && "${AST_ETC}" == "/etc/asterisk" ]]; then
    echo "Must be run as root: sudo bash $0" >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SAMPLE="${SCRIPT_DIR}/softphone.conf.sample"
MARKER_BEGIN="; === ai-phone-agent softphone begin ==="
MARKER_END="; === ai-phone-agent softphone end ==="
TIMESTAMP="$(date +%Y%m%d-%H%M%S)"
PASSWORD="${SOFTPHONE_PASSWORD:-$(openssl rand -hex 6)}"

lan_ip() {
    ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i <= NF; i++) if ($i == "src") {print $(i + 1); exit}}'
}

if [[ ! -f "${AST_ETC}/pjsip.conf" ]]; then
    echo "${AST_ETC}/pjsip.conf not found: is Asterisk installed? (sudo apt install asterisk)" >&2
    exit 1
fi

AS_ADDR="${AUDIOSOCKET_ADDR:-127.0.0.1:9001}"   # where the voicebot's AudioSocket server listens (same host as Asterisk)
# Upgrade path: earlier versions of this script did not add [ai-agent-bridge] / [voicebot-in].
if grep -qF "$MARKER_BEGIN" "${AST_ETC}/pjsip.conf"; then
    if ! grep -qE '^\[ai-agent-bridge\]' "${AST_ETC}/extensions.conf"; then
        echo "Adding the [ai-agent-bridge] dialplan context (new in this version)..."
        cp -p "${AST_ETC}/extensions.conf" "${AST_ETC}/extensions.conf.bak.${TIMESTAMP}"
        { echo ""; echo "; === ai-phone-agent softphone bridge begin ==="; sed -n '/^\[ai-agent-bridge\]/,/^\[voicebot-in\]/p' "$SAMPLE" | sed '$d'; echo "; === ai-phone-agent softphone bridge end ==="; } >> "${AST_ETC}/extensions.conf"
        $ASTERISK_CMD -rx "dialplan reload"
    fi
    if ! grep -qE '^\[voicebot-in\]' "${AST_ETC}/extensions.conf"; then
        echo "Adding the [voicebot-in] dialplan context and extension 700 (incoming-call mode)..."
        cp -p "${AST_ETC}/extensions.conf" "${AST_ETC}/extensions.conf.bak.${TIMESTAMP}"
        { echo ""; echo "; === ai-phone-agent voicebot-in begin ==="; printf '[softphone-in]\nexten => 700,1,Goto(voicebot-in,700,1)\n\n'; sed -n '/^\[voicebot-in\]/,$p' "$SAMPLE" | sed "s|__AUDIOSOCKET_ADDR__|${AS_ADDR}|"; echo "; === ai-phone-agent voicebot-in end ==="; } >> "${AST_ETC}/extensions.conf"
        $ASTERISK_CMD -rx "dialplan reload"
    fi
fi
# The voicebot learns who is calling from a UserEvent, which needs "user" in the AMI user's read list.
if [[ -f "${AST_ETC}/manager.conf" ]] && grep -qE '^\[ai-agent\]' "${AST_ETC}/manager.conf" && ! sed -n '/^\[ai-agent\]/,/^\[/p' "${AST_ETC}/manager.conf" | grep -E '^read' | grep -qw user; then
    cp -p "${AST_ETC}/manager.conf" "${AST_ETC}/manager.conf.bak.${TIMESTAMP}"
    sed -i -E '/^\[ai-agent\]/,/^\[/ s/^(read[[:space:]]*=[[:space:]]*.*)$/\1,user/' "${AST_ETC}/manager.conf"
    echo "added 'user' to the ai-agent AMI user's read list"
    $ASTERISK_CMD -rx "manager reload" >/dev/null
fi

if grep -qF "$MARKER_BEGIN" "${AST_ETC}/pjsip.conf"; then
    echo "Already installed. The phone password is in ${AST_ETC}/pjsip.conf:"
    echo "  sudo grep -A5 '^\\[iphone-auth\\]' ${AST_ETC}/pjsip.conf"
    echo "To start over, delete the block between the 'softphone begin/end' markers in"
    echo "pjsip.conf and extensions.conf, then run this script again."
    exit 0
fi

# The phone endpoint reuses the UDP transport setup_asterisk.sh adds; add one if it is missing.
TRANSPORT_BLOCK=""
if ! grep -qE '^\[trunk-transport\]' "${AST_ETC}/pjsip.conf"; then
    echo "note: no [trunk-transport] in pjsip.conf (setup_asterisk.sh not run?); adding a UDP transport on 5060"
    TRANSPORT_BLOCK=$'[trunk-transport]\ntype=transport\nprotocol=udp\nbind=0.0.0.0\n\n'
fi

PJSIP_PART="$(sed -n '/^\[iphone\]/,/^; Calls made FROM/p' "$SAMPLE" | sed '$d' | sed "s/__PASSWORD__/${PASSWORD}/")"
DIALPLAN_PART="$(sed -n '/^\[softphone-in\]/,$p' "$SAMPLE" | sed "s|__AUDIOSOCKET_ADDR__|${AS_ADDR}|")"

for f in pjsip.conf extensions.conf; do
    cp -p "${AST_ETC}/${f}" "${AST_ETC}/${f}.bak.${TIMESTAMP}"
    echo "backed up ${AST_ETC}/${f} -> ${AST_ETC}/${f}.bak.${TIMESTAMP}"
done
{ echo ""; echo "$MARKER_BEGIN"; printf '%s' "$TRANSPORT_BLOCK"; echo "$PJSIP_PART"; echo "$MARKER_END"; } >> "${AST_ETC}/pjsip.conf"
{ echo ""; echo "$MARKER_BEGIN"; echo "$DIALPLAN_PART"; echo "$MARKER_END"; } >> "${AST_ETC}/extensions.conf"

echo ""
echo "Reloading Asterisk..."
$ASTERISK_CMD -rx "module reload res_pjsip.so"
$ASTERISK_CMD -rx "dialplan reload"

echo ""
echo "=== Done ==="
echo ""
echo "Enter this in your phone app (a manual / generic SIP account):"
echo "  Domain / server : $(lan_ip)"
echo "  Port            : 5060"
echo "  Transport       : UDP"
echo "  Username        : iphone"
echo "  Password        : ${PASSWORD}"
echo "  No outbound proxy, no STUN, no TLS. Keep the app open on screen while testing."
echo ""
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
    echo "The firewall (ufw) is ON. It must allow the phone to reach Asterisk; I did not change it:"
    echo "  sudo ufw allow 5060/udp"
    echo "  sudo ufw allow 10000:20000/udp"
    echo ""
fi
echo "Then check it worked:"
echo "  sudo asterisk -rx 'pjsip show contacts'    # should list iphone as Reachable/Created"
echo "  Dial 600 on the phone: you should hear your own voice back (audio path works)."
echo "  Dial 601 on the phone: plays a recorded message."
echo "  Dial 700 on the phone: the voicebot answers (the voicebot page/server must be running)."
echo ""
echo "Then start the voicebot from the project folder:  bash run.sh"
echo "(or the old standalone caller: cd legacy/phone-agent-cli && SIP_TRUNK_ENDPOINT=PJSIP DEST_NUMBER=iphone python main.py)"
