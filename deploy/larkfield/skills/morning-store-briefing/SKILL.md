---
name: morning-store-briefing
description: >
  Write the 05:45 morning briefing for Larkfield store ops: open equipment
  alerts and stock below par, store by store. Read-only. Used by the daily cron
  job and when someone asks "what's the state of the stores?".
license: MIT
metadata:
  hermes:
    tags: [larkfield, store-ops, briefing, cron]
    category: operations
---
# Morning store briefing

Runs before bakers need decisions. It reads; it never writes.

## Procedure
1. `mcp__larkfield_ops__list_stores` for the store list.
2. `mcp__larkfield_ops__list_alerts` once, with no filter.
3. `mcp__larkfield_ops__get_inventory` for each store.
4. Write the briefing:
   - First line: how many stores need action now, or "All stores clear".
   - Then one line per critical or warning alert: store name, device, alert ID.
     Leave `info` alerts out.
   - Then one line per item below par: store name, item, on hand vs par.
   - Stores with nothing to report get no line.

## Pitfalls
- Do not open tickets from the briefing. If something needs one, say so.
- Keep it under 15 lines; people read it on a phone at the oven.

## Verification
Every critical and warning alert ID from step 2 appears in the briefing.
