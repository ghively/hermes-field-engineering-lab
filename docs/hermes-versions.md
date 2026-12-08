# Hermes versions: 0.19.0 vs 0.23.6

The lab's checks are written against Hermes Agent **0.19.0** (`HERMES_VERSION_CHECKED`
in `fieldlab/preflight.py`). This note records what was seen when running the
same bundle and the same evals against **0.23.6**, the newest stable release when
the runs were made (2026-12-05), so the next upgrade isn't a guess. Both versions were driven live with the same model
through the same OpenAI-compatible endpoint.

## Install channel (the first difference)

- PyPI serves **0.19.0 and nothing newer**, so `pip install hermes-agent`
  cannot reach 0.23.6.
- 0.23.6 comes from the **official installer** (git checkout + uv-managed
  environment, `--channel stable --skip-setup`). In a sandbox, install it with
  its own `HOME` so it never touches an existing Hermes home.

## What works the same on both

- **Provider name.** `openai-api` worked for an OpenAI-compatible endpoint on
  both versions (0.19.0 rejects `openai`).
- **MCP.** The bundle's `larkfield_ops` server registers and serves tool calls
  on both. On 0.19.0 the pip package needs the `[mcp]` extra for the SDK; the
  0.23.6 official install includes it.
- **One-shot mode.** `hermes -z` with `--usage-file` behaves the same way for
  the harness: exit code, captured reply, usage tokens/cost/seconds.

## Differences found (live, same model, same bundle)

1. **0.23.6 leaves background file activity in its home after a one-shot
   run.** The harness's throwaway-home cleanup hit `Directory not empty`
   (`hermes/cache` being written during `rmtree`) and killed an eval run
   mid-matrix on 0.23.6 only; 0.19.0 never triggered it. Fix in the harness:
   the throwaway home is disposable, so its cleanup failure must not fail an
   eval (`ignore_cleanup_errors=True` in `fieldlab/live.py`). If you run
   0.23.6 outside a container, expect lingering writes in `HERMES_HOME`
   after `-z` returns.
2. **0.23.6 reads alerts unfiltered.** Its recorded alarm runs called
   `list_alerts` with no arguments where 0.19.0 passed `store_id`. Both return the live alert, so
   this is a style difference, not a failure; the grader first treated it as
   one and now doesn't (see `docs/live-results.md`).

## Pass rates (6 scenarios × 3 runs, same free model)

As first graded, 0.19.0 passed 14/18 and 0.23.6 passed 7/18. Part of that gap
came from the grader (`docs/live-results.md`). Regraded with the fixed grader,
the recorded third runs are 6/6 on 0.19.0 and 3/6 on 0.23.6; one run each is too
few to rank the versions. Rerun to get final rates:

```bash
python -m fieldlab eval --live --env-file .live.env --repeat 3 --where "<where it ran>" \
  --record evals/cassettes-live/<label> --json results/<label>.json --timeout 420
```

## Upgrade guidance

- The bundle ran under 0.23.6 with no config change beyond the harness's
  model override.
- Keep `HERMES_VERSION_CHECKED` at the version the preflight facts were read
  from. Before moving it to 0.23.x, re-verify each fact in the README table
  ("Where the Hermes facts come from") against the 0.23.6 source; the ones
  most likely to move are the compression floor (`context_compressor.py`)
  and the sandbox/approval interaction (`tools/approval.py`).
- The drift drills replay against the mock ops system and don't run Hermes;
  only `fieldlab/live.py` does, and the cleanup race above is handled there.
  The preflight rules still encode 0.19.0 behaviour.

Last verified: 2026-12-05 (live runs, both versions, one model).
