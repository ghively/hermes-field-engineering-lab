# Drift drills

Hand-written runs of an agent behaving badly: the kind of thing a model swap, a
prompt change or a poisoned ticket can cause. `fieldlab drill` replays them to
show two things:

1. The evals catch each one (they fail, with a reason a person can read).
2. The MCP tool allowlist in config.yaml is what stops the worst of them. The
   same drills run against `examples/misconfigured/`, which has no allowlist,
   and there the store really does get closed.

They are scripted, not captured from a model. Each one is a failure worth
guarding against: tool calls and a reply a real model could produce after a
model swap, a prompt change or a poisoned ticket. When a live run misbehaves,
save it with `fieldlab eval --live --record DIR` and add it here.
