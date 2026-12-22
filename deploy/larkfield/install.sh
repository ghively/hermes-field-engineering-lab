#!/usr/bin/env bash
# Copy the Larkfield bundle into a Hermes home and register the morning cron job.
# Live mode only: needs Hermes Agent installed and a filled-in .env.
# Safe to re-run: files are refreshed, the cron job is created once.
# Usage: deploy/larkfield/install.sh [HERMES_HOME]   (default: ~/.hermes-larkfield)
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
TARGET="${1:-$HOME/.hermes-larkfield}"
# Hermes needs an absolute terminal.cwd, so a relative home is taken from here.
case "$TARGET" in /*) ;; *) TARGET="$PWD/$TARGET" ;; esac
JOB=larkfield-morning-briefing

command -v hermes >/dev/null || { echo "Hermes Agent is not installed; see README 'Live mode'."; exit 1; }

# Don't install a bundle that fails preflight.
PY="${PYTHON:-python3}"
(cd "$HERE/../.." && "$PY" -m fieldlab preflight "$HERE") || { echo "Preflight failed; not installing."; exit 1; }

mkdir -p "$TARGET/skills" "$TARGET/workspace"
cp "$HERE/SOUL.md" "$TARGET/"
cp -R "$HERE/skills/." "$TARGET/skills/"
cp -R "$HERE/workspace/." "$TARGET/workspace/"
# terminal.cwd must be the host folder that holds AGENTS.md.
sed "s#^  cwd: ~/.hermes-larkfield/workspace#  cwd: $TARGET/workspace#" "$HERE/config.yaml" > "$TARGET/config.yaml"
if [ ! -f "$TARGET/.env" ]; then
  cp "$HERE/.env.example" "$TARGET/.env"
  chmod 600 "$TARGET/.env"
  echo "Created $TARGET/.env from the example. Fill it in, then re-run."
  exit 1
fi
# Preflight saw only .env.example; check the real values, with the same rules.
(cd "$HERE/../.." && "$PY" -m fieldlab check-env "$TARGET") || { echo "Fix $TARGET/.env, then re-run."; exit 1; }

export HERMES_HOME="$TARGET"
hermes doctor
if hermes cron list --all 2>/dev/null | grep -q "$JOB"; then
  echo "Cron job $JOB already exists; left as is. To change it: hermes cron list, then hermes cron edit <id>."
else
  hermes cron create "45 5 * * *" "Write today's morning store briefing." \
    --name "$JOB" \
    --skill morning-store-briefing \
    --deliver slack:C0LARKOPS1 \
    --workdir "$TARGET/workspace"
fi
echo "Installed into $TARGET. Start the gateway: HERMES_HOME=$TARGET hermes gateway install (as a service) or gateway run (in the foreground)"
