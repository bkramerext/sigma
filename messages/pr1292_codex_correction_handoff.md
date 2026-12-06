# PR #1292 correction handoff

Branch: `fix/blue-1286-editorial-lifecycle` (base: `main`). Do not merge or deploy from this handoff.

## Changes

- Read final published generation accounting after Editorial Revision, preserving exact fixture-call, prior-run, and lifetime assertions.
- Cover `papers.generate` for one-shot and long-form with automatic scoring on and off. Each path requires an accepted editorial receipt and published candidate.
- Add an exact frozen v1.2 guide fixture checkpoint test. Ordinary resume retains its bytes and digest. An explicit pre-validation rewind starts a new authoring snapshot with packaged v1.3. Same-request replay remains idempotent across the digest change.
- Expand stable-ID section-reorder checks to maps, section tables, examples, and claim IDs. The existing ambiguous visual-reference rejection still runs.
- Retain Save As fail-closed coverage with a nonempty disclosure receipt and no destination, plus same-identity validation/typesetting rewind coverage.
- Align two pre-existing paper assertions with the already merged publication reference catalog: the historical bibliography label and the bounded three-reference acquisition fixture.
- Format three previously unformatted integration-branch files so whole-tree Ruff format passes.

## Local verification

- Focused restart, v1.2, four-mode generation, Save As/restore, and editorial core tests: passed.
- `tests/papers_part1.py`: passed (active split driver, real deterministic Tectonic paths).
- `tests/papers_part2.py`: passed when run separately (active split driver, real deterministic PDF paths).
- `tests/paper_rewind.py`: 21 passed.
- `tests/project_collaboration.py` and `tests/research_qa.py`: passed with `TMPDIR=/private/tmp`. macOS `/var` is a symlink rejected by the workspace path guard when used as a temporary root.
- `tests/sage_execution.py`: passed when run separately.
- Whole-tree `ruff check` and `ruff format --check`: passed; frontend `npm run typecheck` and `npm run build`: passed.
- `TMPDIR=/private/tmp ./sigma test`: completed with two failed steps, Sage mixed-runtime queue and paper Part 2's two-second browser-disconnect wait. Both steps passed separately. The aggregate gate is **not green**. Its increment-15 offline-pair and frontend-build steps were skipped after failures; frontend build was run separately.
- Real Chrome Save As check: unavailable locally because Playwright is not installed. CI browser verification is required.

No provider calls, paid research, merge, or deployment occurred. The integration diff and exact-head CI still require independent review. The branch-specific PR test gates have since been removed at the operator's request; the next PR head runs the normal full matrix and associated workflow checks. The earlier manual dispatch belongs to the preceding head and must be reported separately.
