#!/usr/bin/env bash
# Copy the Larkfield bundle into a Hermes home and register the morning cron job.
# Live mode only: needs Hermes Agent installed and a filled-in .env.
# Safe to re-run: files are refreshed, the cron job is created once.
# Usage: deploy/larkfield/install.sh [HERMES_HOME]   (default: ~/.hermes-larkfield)
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
TARGET="${1:-$HOME/.hermes-larkfield}"
JOB=larkfield-morning-briefing

command -v hermes >/dev/null || { echo "Hermes Agent is not installed; see README 'Live mode'."; exit 1; }

# Don't install a bundle that fails preflight.
(cd "$HERE/../.." && "${PYTHON:-python3}" -m fieldlab preflight "$HERE") || { echo "Preflight failed; not installing."; exit 1; }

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
# Preflight saw only .env.example; check the real values that matter here.
envval() { grep -E "^$1=" "$TARGET/.env" | tail -n 1 | cut -d= -f2-; }
for name in OPENROUTER_API_KEY SLACK_BOT_TOKEN SLACK_APP_TOKEN SLACK_ALLOWED_USERS LARKFIELD_STATE_DIR; do
  if [ -z "$(envval "$name")" ]; then
    echo "$name is empty in $TARGET/.env. Fill it in, then re-run."
    exit 1
  fi
done
case "$(envval SLACK_ALLOWED_USERS)" in
  *EXAMPLE*|*'*'*) echo "SLACK_ALLOWED_USERS still has example or wildcard values; list real Slack user IDs."; exit 1 ;;
esac
case "$(envval GATEWAY_ALLOW_ALL_USERS | tr '[:upper:]' '[:lower:]')" in
  true|1|yes|on) echo "GATEWAY_ALLOW_ALL_USERS is on; anyone could talk to the bot. Set it to false."; exit 1 ;;
esac
if [ ! -f "$(envval FIELDLAB_ROOT)/fieldlab/mock_ops.py" ]; then
  echo "FIELDLAB_ROOT in $TARGET/.env doesn't point at a copy of this repo."
  exit 1
fi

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
