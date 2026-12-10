# Fast factory CI preflight

Run from a prepared checkout before publication:

```sh
python3 scripts/ci_preflight.py --ruff-only
python3 scripts/ci_preflight.py --inventory-only
python3 scripts/ci_preflight.py
python3 scripts/ci_preflight.py --test tests/test_provider_admission_1340.py
```

`--ruff-only` runs the exact lockfile Ruff version and the same full lint
scope as the Ruff workflow; both lint and format run even if one fails.
`--inventory-only` executes the exact historical workflow/command inventory
and shell-wrapper guard using the standard library and Bash, without uv or a
virtual environment. The default runs both groups plus project-locked Pyright.
This catches unauthorized workflow drift before eight core shards encounter
the same assertion. Repeat `--test` only for known
offline test entrypoints relevant to the patch. This is not a network sandbox:
do not select live-provider tests. The helper disables cloud auth, removes the
bootstrap administrator environment override (matching core CI), returns a
nonzero status for any failed check and does not auto-format or modify sources.
Use Python 3.11+ and uv; the local package environment may need initial setup.
No new mandatory CI job is introduced. Preflight is not a substitute for CI,
full repository verification, review or integration acceptance.

## Main-branch mailbox traffic

The three broad verification workflows (core, browser and Ruff) ignore only
direct main pushes changing exclusively the six enumerated coordinator mailbox
files. All PR events and manual dispatches still trigger them, and any other
changed path still triggers them. No tests, shards, artifact requirements,
check names or concurrency policy are removed. When reporting combined main
verification across mailbox-only commits, verify the exact product/test tree
equivalence; never treat an unrelated older green commit as current evidence.

## Browser fan-in follow-up

The four browser shards execute all actual browser tests and require evidence
uploads. The fifth job, `Browser acceptance`, only checks
`needs.browser.result` and can queue after all four shards pass. It preserves
the historical check name. Keep it until the repository owner confirms whether
legacy branch protection requires that name and approves an explicit migration.
The candidate migration is to require the four stable named shard checks on
the exact revision, fail closed for missing, skipped, cancelled or failed
shards, and then remove the runner-backed aggregate. Do not replace it with a
skipped check, synthetic success or a weaker gate. No branch protection is
changed by this increment.
