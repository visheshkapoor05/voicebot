#!/usr/bin/env bash
# One-shot, idempotent merge of this project's Asterisk config into the
# system's /etc/asterisk/*.conf, then reload. Must be run as root:
#
#   sudo bash setup_asterisk.sh
#
# Safe to re-run: every block it adds is guarded by a marker comment, and
# every file it touches is backed up with a timestamp before any edit.
#
# What this script does NOT do: configure your SIP trunk credentials. It
# appends a pjsip.conf block with placeholders -- edit the username/password
# directly in /etc/asterisk/pjsip.conf afterward (see the printed reminder
# at the end).

set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
    echo "Must be run as root: sudo bash $0" >&2
    exit 1
fi

AST_ETC=/etc/asterisk
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MARKER_BEGIN="; === ai-phone-agent begin ==="
MARKER_END="; === ai-phone-agent end ==="
TIMESTAMP="$(date +%Y%m%d-%H%M%S)"
AMI_SECRET="${AMI_SECRET:-$(openssl rand -hex 16)}"

backup() {
    local file="$1"
    if [[ -f "$file" ]]; then
        cp -p "$file" "${file}.bak.${TIMESTAMP}"
        echo "backed up $file -> ${file}.bak.${TIMESTAMP}"
    fi
}

append_if_missing() {
    local file="$1"
    local content="$2"
    if [[ -f "$file" ]] && grep -qF "$MARKER_BEGIN" "$file"; then
        echo "skip: $file already has the ai-phone-agent block"
        return
    fi
    backup "$file"
    {
        echo ""
        echo "$MARKER_BEGIN"
        echo "$content"
        echo "$MARKER_END"
    } >> "$file"
    echo "appended ai-phone-agent block to $file"
}

# --- extensions.conf: dialplan contexts (strip the sample file's own
# "copy this in" header comment -- redundant once it's actually merged) ---
append_if_missing "${AST_ETC}/extensions.conf" \
    "$(sed -n '/^\[ai-agent-test-playback\]/,$p' "${SCRIPT_DIR}/extensions.conf")"

# --- manager.conf: flip enabled=no -> yes in [general], then append our AMI user ---
MANAGER_CONF="${AST_ETC}/manager.conf"
if [[ -f "$MANAGER_CONF" ]] && grep -qE '^\s*enabled\s*=\s*no' "$MANAGER_CONF"; then
    backup "$MANAGER_CONF"
    sed -i -E 's/^\s*enabled\s*=\s*no/enabled = yes/' "$MANAGER_CONF"
    echo "set enabled = yes in ${MANAGER_CONF} [general]"
fi
append_if_missing "$MANAGER_CONF" "$(cat <<EOF
[ai-agent]
secret = ${AMI_SECRET}
read = system,call,originate
write = system,call,originate
EOF
)"

# --- pjsip.conf: trunk block with placeholders (edit the real values yourself) ---
append_if_missing "${AST_ETC}/pjsip.conf" \
    "$(sed -n '/^\[trunk-transport\]/,$p' "${SCRIPT_DIR}/pjsip.conf.sample")"

echo ""
echo "Reloading Asterisk modules..."
asterisk -rx "dialplan reload"
asterisk -rx "manager reload"
asterisk -rx "pjsip reload"

echo ""
echo "=== Done ==="
echo "AMI user 'ai-agent' secret: ${AMI_SECRET}"
echo "  -> put this in the project .env as AMI_SECRET (the secret is random per run;"
echo "     the script never stores it anywhere else)."
echo ""
echo "STILL NEEDED before you can actually dial out:"
echo "  1. Edit ${AST_ETC}/pjsip.conf and replace every <PLACEHOLDER> in the"
echo "     ai-phone-agent block with your real SIP trunk host/username/password,"
echo "     then: asterisk -rx 'pjsip reload'"
echo "  2. Confirm registration: asterisk -rx 'pjsip show registrations'"
