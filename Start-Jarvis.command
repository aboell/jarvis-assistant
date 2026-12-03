#!/bin/bash
# Launch Jarvis on a Mac: voice + "Hey Jarvis" wake word + the web HUD (opens in its own window).
# Double-click it in Finder, or run it in Terminal. Other options:
#   ./Start-Jarvis.command --wake --overlay     (voice + floating orb, no web)
#   ./Start-Jarvis.command --web --no-voice     (web HUD, typing only)
# The first run installs the Python packages (uv sync) and downloads the voice models.
cd "$(dirname "$0")" || exit 1

if [ ! -x ".venv/bin/jarvis" ]; then
  if ! command -v uv >/dev/null 2>&1; then
    for d in "$HOME/.local/bin" "$HOME/.cargo/bin" /opt/homebrew/bin /usr/local/bin; do
      [ -x "$d/uv" ] && PATH="$d:$PATH" && break
    done
  fi
  if ! command -v uv >/dev/null 2>&1; then
    echo "Jarvis needs uv to install its Python packages: https://docs.astral.sh/uv/"
    echo "Install it (brew install uv), then run Start-Jarvis.command again."
    read -r -p "Press Return to close."
    exit 1
  fi
  echo "Installing Jarvis's Python packages (first run only)..."
  if ! uv sync; then
    echo "uv sync failed; see the messages above."
    read -r -p "Press Return to close."
    exit 1
  fi
fi

START=$(date +%s)
if [ $# -eq 0 ]; then
  .venv/bin/jarvis --web
else
  .venv/bin/jarvis "$@"
fi
RC=$?
# Close when Jarvis stops. Only a failure right at startup (an error within 30 s, e.g. a bad config)
# waits so the message can be read; being stopped later (restart, "shut down") just ends.
if [ $RC -ne 0 ] && [ $(( $(date +%s) - START )) -lt 30 ] && [ -t 0 ]; then
  echo
  echo "Jarvis stopped with an error during startup (exit code $RC). See the messages above and jarvis.log."
  read -r -p "Press Return to close."
fi
exit $RC
