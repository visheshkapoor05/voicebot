#!/usr/bin/env bash
# Keep trying to create the Always Free ARM VM until Oracle has capacity.
#
# Oracle's Mumbai region often answers "Out of host capacity" for VM.Standard.A1.Flex.
# This script retries every few minutes and stops as soon as one VM is created.
#
# Run it in Oracle Cloud Shell (the >_ icon, top right of the console). Cloud Shell already
# has the `oci` command installed and logged in as you, so no API keys are needed.
#
# Before you run it:
#   1. Create the network once: Networking > Virtual cloud networks > "Start VCN Wizard" >
#      "Create VCN with Internet Connectivity". Open the VCN, then its PUBLIC subnet, and
#      copy the subnet's OCID.
#   2. In Cloud Shell:  ssh-keygen -t rsa -b 4096 -f ~/voicebot_key -N ""
#      Then download ~/voicebot_key (Cloud Shell menu > Download). That is your private key.
#   3. Set the variables below (or export them), then run inside tmux so a dropped
#      connection does not stop it:
#        tmux new -s launch
#        SUBNET_ID=ocid1.subnet... ./retry-launch.sh
#
# Variables:
#   SUBNET_ID      (required) OCID of the public subnet
#   COMPARTMENT_ID (optional) defaults to your tenancy root, which is what a new account uses
#   SSH_PUB_FILE   (optional) default ~/voicebot_key.pub
#   VM_NAME        (optional) default voicebot
#   SLEEP_SECONDS  (optional) default 120 between rounds
#
# It tries 2 OCPU / 12 GB first, then 1 OCPU / 6 GB, each round. Both fit the free allowance.
# Stops with an error on anything other than "no capacity" or a rate limit, so a real
# problem (wrong OCID, no permission, limit reached) is not retried for days.

set -u

SUBNET_ID="${SUBNET_ID:-}"
COMPARTMENT_ID="${COMPARTMENT_ID:-${OCI_TENANCY:-}}"
SSH_PUB_FILE="${SSH_PUB_FILE:-$HOME/voicebot_key.pub}"
VM_NAME="${VM_NAME:-voicebot}"
SLEEP_SECONDS="${SLEEP_SECONDS:-120}"
SHAPE="VM.Standard.A1.Flex"
LOG="${LOG:-$HOME/retry-launch.log}"
# Each entry is "OCPUS:MEMORY_GB"
SIZES=("2:12" "1:6")

log() { printf '%s  %s\n' "$(date '+%F %T')" "$*" | tee -a "$LOG"; }
die() { log "ERROR: $*"; exit 1; }

command -v oci >/dev/null 2>&1 || die "the 'oci' command is not installed. Run this in Oracle Cloud Shell."
[ -n "$SUBNET_ID" ] || die "set SUBNET_ID to the OCID of your public subnet."
[ -r "$SSH_PUB_FILE" ] || die "cannot read $SSH_PUB_FILE. Create it with: ssh-keygen -t rsa -b 4096 -f ~/voicebot_key -N \"\""
[ -n "$COMPARTMENT_ID" ] || die "set COMPARTMENT_ID (your tenancy OCID if you only have the root compartment)."

AD="$(oci iam availability-domain list --compartment-id "$COMPARTMENT_ID" \
        --query 'data[0].name' --raw-output 2>>"$LOG")" || die "could not read the availability domain (see $LOG)."
[ -n "$AD" ] || die "empty availability domain name."

IMAGE_ID="$(oci compute image list --compartment-id "$COMPARTMENT_ID" \
        --operating-system "Canonical Ubuntu" --operating-system-version "22.04" \
        --shape "$SHAPE" --sort-by TIMECREATED --sort-order DESC --limit 1 \
        --query 'data[0].id' --raw-output 2>>"$LOG")" || die "could not find an Ubuntu 22.04 ARM image (see $LOG)."
[ -n "$IMAGE_ID" ] && [ "$IMAGE_ID" != "null" ] || die "no Ubuntu 22.04 image found for $SHAPE."

log "availability domain: $AD"
log "image: $IMAGE_ID"
log "retrying every ${SLEEP_SECONDS}s. Log: $LOG. Ctrl+C to stop."

existing_vm() {
  # Prints the OCID of a live VM with our name, if one already exists (so we never make two).
  oci compute instance list --compartment-id "$COMPARTMENT_ID" --display-name "$VM_NAME" \
      --query 'data[?"lifecycle-state"!=`TERMINATED` && "lifecycle-state"!=`TERMINATING`].id | [0]' \
      --raw-output 2>/dev/null
}

report_success() {
  local id="$1" ip=""
  log "VM created: $id"
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    ip="$(oci compute instance list-vnics --instance-id "$id" \
            --query 'data[0]."public-ip"' --raw-output 2>/dev/null || true)"
    [ -n "$ip" ] && [ "$ip" != "null" ] && break
    sleep 15
  done
  log "public IP: ${ip:-not assigned yet; check the instance page}"
  log "connect with:  ssh -i <your-private-key> ubuntu@${ip:-<ip>}"
  exit 0
}

round=0
while true; do
  round=$((round + 1))

  found="$(existing_vm)"
  if [ -n "$found" ] && [ "$found" != "null" ]; then
    log "a VM named '$VM_NAME' already exists ($found). Stopping."
    report_success "$found"
  fi

  for size in "${SIZES[@]}"; do
    ocpus="${size%%:*}"; mem="${size##*:}"
    log "round $round: trying ${ocpus} OCPU / ${mem} GB"
    out="$(oci compute instance launch \
        --availability-domain "$AD" --compartment-id "$COMPARTMENT_ID" \
        --display-name "$VM_NAME" --shape "$SHAPE" \
        --shape-config "{\"ocpus\":${ocpus},\"memoryInGBs\":${mem}}" \
        --image-id "$IMAGE_ID" --subnet-id "$SUBNET_ID" --assign-public-ip true \
        --ssh-authorized-keys-file "$SSH_PUB_FILE" \
        --boot-volume-size-in-gbs 50 2>&1)"
    rc=$?

    if [ $rc -eq 0 ]; then
      id="$(printf '%s' "$out" | sed -n 's/.*"id": *"\(ocid1\.instance[^"]*\)".*/\1/p' | head -1)"
      [ -n "$id" ] || id="$(existing_vm)"
      report_success "$id"
    fi

    if printf '%s' "$out" | grep -qiE 'out of host capacity|out of capacity'; then
      log "no capacity for ${ocpus}/${mem}."
    elif printf '%s' "$out" | grep -qiE 'TooManyRequests|"status": *429'; then
      log "rate limited by Oracle; waiting longer."
      sleep 120
    else
      log "stopping: this is not a capacity problem. Oracle said:"
      printf '%s\n' "$out" | tee -a "$LOG"
      exit 1
    fi
  done

  # Wait, with a little random jitter so we do not hit Oracle on a rigid schedule.
  sleep $((SLEEP_SECONDS + RANDOM % 30))
done
