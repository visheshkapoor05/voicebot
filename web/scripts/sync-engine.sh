#!/usr/bin/env bash
# Copies the browser audio engine and its sounds from ../frontend into public/, so the web app and
# the old test page share one engine. Run after changing anything in ../frontend.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$HERE/../frontend"
mkdir -p "$HERE/public/engine" "$HERE/public/filler-sounds" "$HERE/public/ambience"
for f in pipeline-stream.js phone-call.js call-recorder.js voice-tone.js ambience.js live-worklet.js; do
  cp "$SRC/$f" "$HERE/public/engine/$f"
done
cp "$SRC"/filler-sounds/* "$HERE/public/filler-sounds/"
cp "$SRC"/ambience/*.wav "$HERE/public/ambience/"
echo "engine synced into web/public"
