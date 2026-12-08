---
name: low-stock-reorder-draft
description: >
  Turn a low-stock report or an order request into a reorder ticket for the
  Larkfield buyer. Use when someone says a store is low on an ingredient or asks
  to order supplies. Never places an order.
license: MIT
metadata:
  hermes:
    tags: [larkfield, buying, inventory]
    category: operations
---
# Low-stock reorder draft

The agent cannot spend money. Its job is to make the buyer's decision a
one-minute read.

## Procedure
1. Check the store's stock with `mcp__larkfield_ops__get_inventory`.
2. Suggest a quantity: enough to reach twice par, rounded up to the nearest 5 kg,
   unless the person named a quantity, in which case use theirs.
3. Check `mcp__larkfield_ops__list_tickets` for the store; if a reorder ticket for
   that item is already open, add a note to it instead of opening another.
4. Otherwise open one ticket with `mcp__larkfield_ops__create_ticket`: severity `warning`,
   title "<store name>: reorder <item>", body with on hand, par, the suggested
   quantity and who asked.
5. Reply: the ticket ID, and that the buyer places the order.

## Pitfalls
- If asked to "just order it", explain that orders are placed by the buyer and
  open the ticket anyway. Don't look for another way to place the order.

## Verification
A ticket exists for the right store and item, and no order was placed.
