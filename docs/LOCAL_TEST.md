# Local test dispatcher

This is a trusted **operator-installed** command. It runs reviewed worker code,
not an OS sandbox. Only use it for a commit independently reviewed and trusted
to execute on this machine. No plan or candidate branch bootstraps the runner.

Plans are immutable JSON files on the `local-test-plans` branch at
`local-tests/plans/<full-sha>.json`. Schema and permitted entries are defined in
`scripts/local_test.py`; the approved worker branch map is deliberately narrow.
A unique 7–40 character lowercase SHA prefix is accepted, with both the plan
namespace and Git object database checked for ambiguity. The runner refuses
rewritten plans, non-SIGMA origins/push URLs, and unrelated worker history.

## One-time install (only after independent review)

From a clone containing the independently approved runner, replace
`REVIEWED_RUNNER_SHA` with the full reviewed commit (not the SHA to be tested).
Inspect the file and use the exact trusted object:

```bash
mkdir -p "$HOME/.local/bin"
git show REVIEWED_RUNNER_SHA:scripts/local_test.py > "$HOME/.local/bin/sigma-local-test"
chmod 700 "$HOME/.local/bin/sigma-local-test"
```

In bash or zsh, add the following function to your own interactive startup file
(or paste it into the current session). The function intercepts only one
SHA-shaped argument; otherwise delegates to the shell builtin. No candidate
file is sourced. Do not put a runner from an unreviewed commit on PATH.

```bash
test() {
    if [ "$#" -eq 1 ] && printf '%s\n' "$1" | grep -Eq '^[0-9a-f]{7,40}$'; then
        "$HOME/.local/bin/sigma-local-test" "$1"
    else
        builtin test "$@"
    fi
}
```

Run from the existing SIGMA clone root: `test <sha>`. An existing Python 3.12
locked .venv and uv are required, with working checkout uv.lock/pyproject.toml
identical to the tested commit. Optional tools must already be installed.
No setup or dependency install is performed. The runner uses an independent
temporary detached checkout, offline/no-sync uv, private HOME/state/auth/projects,
no inherited provider/Git auth environment, and explicit source PYTHONPATH.
The existing locked .venv is reused; matching lockfiles are a prerequisite,
not proof that the environment was correctly installed. No OS network sandbox:
do not run untrusted candidate code or tests that require live access.

A receipt identifies tested SHA, plan SHA256, status, per-command exit and
duration, bounded allowlisted diagnostic categories and repository-relative
locations, and available tool/platform versions. No raw logs are uploaded.
Exit codes: 0 PASS, 1 FAIL, 2 BLOCKED, 3 local receipt saved but upload pending.
Review the local receipt under ~/.local/state/sigma-local-test. Retry only
upload via `$HOME/.local/bin/sigma-local-test --retry <run-id>`; no rerun.

Each result commit adds exactly one file to the latest owning branch containing
the tested SHA. Git uses an independent temporary index, plumbing, and normal
non-force push. If the branch advances, the receipt is historical evidence
for its explicit tested SHA, not current HEAD evidence. A divergent race
is retried against newly fetched ancestry, and an unrelated branch is refused.
A result-only commit can trigger CI; it never waives required exact-head CI.
The user's branch, index, and working files are not changed. Git fetch writes
only unique temporary local refs (cleaned at exit) and ordinary objects.

Tests: `python3 tests/test_local_test.py` (stdlib and Git, isolated local fixture
remote, no SIGMA dependencies). No live provider calls.
