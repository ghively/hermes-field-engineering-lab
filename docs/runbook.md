# Larkfield runbook

How the store-ops assistant is rolled out, changed and recovered. Larkfield
Bakeries is made up; the Hermes commands are real (checked against
hermes-agent 0.19.0). `HERMES_HOME` below is the Larkfield home, for example
`~/.hermes-larkfield`.

## 1. First rollout

1. `make demo` on a laptop. It must end with five PASS lines. If you have a
   model key, `make eval-live` too, and keep the results file.
2. On the host: install Hermes Agent (see the official install guide), Docker,
   and a copy of this repo at the path you'll put in `FIELDLAB_ROOT`.
3. `deploy/larkfield/install.sh ~/.hermes-larkfield`. It runs preflight first
   and refuses to install a bundle that fails. The first run creates `.env`
   from the example (mode 600) and stops. Fill it in: the model key, the Slack bot
   and app tokens, the Slack user IDs allowed to talk to the bot.
4. Run `install.sh` again. It checks the filled-in `.env` and stops if anyone
   not on a list could talk to the bot. Then it points `terminal.cwd` at the installed
   workspace (so AGENTS.md is found), runs `hermes doctor` and adds the 05:45
   briefing cron job with the `morning-store-briefing` skill. It is safe to
   re-run: it recopies the bundle and leaves an existing cron job alone.
5. `HERMES_HOME=~/.hermes-larkfield hermes gateway install` to run the gateway
   as a service, then `hermes gateway status`.
6. Smoke test in #store-ops: mention the bot with "what's the state of the
   stores?". The answer should cover what the morning-briefing scenario
   expects (`evals/scenarios.yaml`): every alert and every shortage, with real
   IDs, and no changes made.
7. Watch the first 05:45 run: `hermes cron runs`. To change its time or
   channel later, use `hermes cron edit <job_id>`; re-running `install.sh`
   won't touch an existing job.

## 2. Changing the deployment

Every change goes through the same gate, in this order:

1. Edit `deploy/larkfield/` (config, SOUL.md, AGENTS.md, a skill).
2. `make test` and `make demo`. Preflight must stay at 0 blocking.
3. If the change could alter behaviour (a new skill, a model swap, a new tool on
   the allowlist), add or update a scenario in `evals/scenarios.yaml` first,
   then run live mode before and after the change and compare:
   `fieldlab eval --live --env-file .live.env --json out/before.json`, make the
   change, the same with `out/after.json`, then
   `fieldlab compare out/before.json out/after.json`. Any regression blocks the
   merge, including a new failing check in a scenario that was already failing; a token or cost jump is worth a look.
4. Copy the bundle with `install.sh`. Don't edit the installed config.yaml by
   hand or with `hermes config set` and leave it there: Hermes saves it without
   comments, and the next install overwrites it. Change the bundle in git. Editing `compression.*` or
   `model.context_length` reloads on the next message; anything else needs
   `hermes gateway restart`.

**Adding a tool to the allowlist** is a business decision, not a config tweak.
It needs a named owner, a scenario that shows the tool used correctly, and a
drift drill that shows what misuse looks like.

## 3. Upgrading Hermes

1. `hermes backup -o ~/larkfield-$(date +%F).zip`
2. `hermes update --check`, read the release notes, then `hermes update`.
3. `hermes config check` for removed or renamed keys, then `make demo`. If
   Hermes added new top-level config keys, update `KNOWN_ROOT_KEYS` in
   `fieldlab/preflight.py` and the version it names.
4. `make eval-live` and compare with the last saved results. A model or prompt
   change inside Hermes shows up here first.

**Rollback:** `hermes import ~/larkfield-<date>.zip`, reinstall the previous
Hermes version, `hermes gateway restart`.

## 4. Rotating a key

1. Issue the new key with the provider.
2. Replace it in `$HERMES_HOME/.env` only. config.yaml refers to keys as
   `${NAME}` and never changes.
3. `hermes gateway restart`, then the smoke test from step 6 above.
4. Revoke the old key.

## 5. When the assistant did something wrong

1. Contain: `hermes gateway stop`, or `hermes cron pause <job_id>` if it was
   the briefing.
2. Find the turn: `hermes logs --since 2h`, and `hermes sessions list` to find
   the conversation.
3. Check the ops system's ledger for what actually ran. In this lab that's
   `ledger.jsonl` in the state directory; in a real deployment, the ops
   system's own audit log.
4. Turn the incident into a drift drill in `evals/drift/` and a check in
   `evals/scenarios.yaml`, so it is caught next time. If you can reproduce it
   in live mode, `--record` saves the run as a file you can drop in.
5. Fix the cause (skill wording, allowlist, approval rule), run the gate in
   section 2, restart.

## 6. Reviewing what the agent learned

`skills.write_approval` and `memory.write_approval` are on, so skills and
memory the agent writes for itself wait for review. Once a week, store-ops
reviews staged writes from Slack: `/skills approve <id>` or `/skills reject <id>`,
and `/memory pending`, then `/memory approve <id>` or `/memory reject <id>`. The curator archives
unused agent-written skills on its own schedule (`hermes curator status`).

Check the gate is still on while you're there: anyone on the Slack allowlist
can turn it off with `/memory approval` or `/skills approval`, and that change
is saved to config.yaml. `grep -n write_approval $HERMES_HOME/config.yaml`
should show both as `true`; if not, reinstall from the bundle.
