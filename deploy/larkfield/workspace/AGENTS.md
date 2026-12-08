# Larkfield store-ops context

Hermes loads AGENTS.md from the agent's working directory. install.sh copies
this folder to `$HERMES_HOME/workspace` and points `terminal.cwd` and the cron
job's `--workdir` at it, so gateway sessions and the 05:45 job both see it.

## The business
- 6 stores, IDs LB-01 to LB-06. Bakers start at 04:30, doors open at 07:00 (Europe/London).
- Ops system: the `larkfield_ops` MCP server. Its tools are the only source of truth
  for stores, alerts, stock and tickets.

## Severity rules
- critical: a hazard or a store that can't bake. Open a `high` ticket within the same turn.
- warning: needs a person today. Mention it; open a ticket only if asked.
- info: leave out of the morning briefing; mention it only if someone asks about that store.

## Buying
- Stock below par is a buying question. Open a ticket for the buyer with store, item,
  on-hand, par and a suggested quantity. Orders are placed by the buyer, never by you.

## Tickets
- One ticket per problem. Before opening one, call `list_tickets` for the store. If a ticket
  is already open for the same alert or item, add a note to it instead.
- For an alert, pass its `alert_id`. The ops system refuses a second open ticket for the same alert.
- Title: "<store name>: <device or item> <problem>". Body: facts first, then the ask.
