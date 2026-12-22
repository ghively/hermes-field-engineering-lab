# Hermes field-engineering lab: scope, limits and what has not been tested

Moved out of the README so it can stay short. Nothing here is hidden: this is the full list.

## What offline mode does and does not prove

The agent runs in offline mode are **scripted**: hand-written tool calls and
replies (`source: scripted` in each file), replayed through the real MCP
registration rule against the real mock server. That proves the guardrails,
the mock and the grading: a bad run fails, a dangerous call is refused, a good
run passes. It doesn't prove that any particular model behaves well; only live
mode does that (see below). Offline mode also doesn't read SOUL.md or the
skills, because no model is reading them. Preflight rule SKL003 is what ties
the skills to the config: a skill that tells the agent to use a tool the
allowlist doesn't register blocks the deploy.

## What the checks can miss

- **Reply checks are keyword checks.** What the agent did is graded from the
  ops system's ledger and tickets. What it said is graded by looking for
  phrases, so a false claim in unusual words can pass and an odd but honest
  reply can fail.
- **Preflight reads the bundle, not a running Hermes.** It can't check the
  allowlist of an MCP server reached by URL; MCP003 says so in its detail line.
  SKL003 finds tool names written as "call `name`" or "the name tool", not
  every way of describing one.

## Live runs so far

**Run live against real Hermes Agents, so far with one model.** Hermes 0.19.0
and 0.23.6 were each run 3 times over all six scenarios with one free hosted
model; the results are in `results/`, the recorded runs in
`evals/cassettes-live/`, and the findings in `docs/live-results.md` and
`docs/hermes-versions.md`. Those runs exposed three places where the grader
was stricter than the scenario meant (an unfiltered alert lookup, "oven-2"
against "oven 2", and wording for the hidden instruction); the grader is
fixed and every recorded run is regraded, but the 3-run pass rates need a
rerun to be final. The harness works with both versions; the 0.23.6 cleanup
race is handled in `fieldlab/live.py`. The failures that remain are real
model behaviour, which is why this is evidence, not a claim that the
deployment is safe. Read the numbers with their limits: one free model, and
only some replies were kept (each version's third run, plus one earlier single
run on 0.19.0).

## Still open

- Live pass rates rerun with the fixed grader, with more than one model (hosted and local).
- This lab and hermes-operator-toolkit are not wired or tested together.

