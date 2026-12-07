# #1294 optional paper stages

Revise, Proofread, and Score accept Skip through the existing paper timeline. A pending request is saved and can be undone before the stage starts. The generation worker waits for an active stage to release its task before moving on. A user skip is recorded separately from completion in the checkpoint and published generation metadata. Local or experimental Document failure is recorded as failed, with its diagnostic visible on the saved paper and a restart action at Editorial Revision. Legacy papers retain their recorded scoring preference. New papers default to scoring, controlled from the timeline.

| Stage | Checkpoint carried forward |
| --- | --- |
| Revise | Keep the authored manuscript on Skip or editorial failure. A partially patched candidate has no authority to reach Validate. Keep attempted call accounting and the failure diagnostic. Mandatory validation and compilation still run. |
| Proofread | Use already committed corrections for the current TeX and original source for unfinished chunks. Mark the resulting source unverified by proofreading. Mandatory PDF compilation and inspection still run. |
| Score | Keep the published PDF. Cancel an automatic scoring request for this run and check again before writing its score. Independently requested manual scoring retains its existing lifecycle. An already committed score remains authoritative. |

Editorial synthesis can now summarize a dense child on its own and then combine smaller summaries. Each summary still checks exact child IDs, editable IDs, and carried disclosure coverage. If one diagnosis result cannot fit even alone, diagnose smaller groups of its source rows. The original responses stay in the run receipts. Wire and call limits remain in place, so non-shrinking or exhausted reductions advance with Revise skipped.

After smoke testing reported the ancestry error, oversized synthesis was updated to split the input in half recursively until each request fits, then repeat with the smaller summaries. The new request keys preserve deterministic resume. In-flight checkpoints with receipts from the earlier grouping algorithm retain their original grouping so they can still validate and reuse those receipts. The editorial core verified balanced groups and resume after the first half. The paper-generation fixture ran the real non-shrinking synthesis path, verified the diagnostic, and confirmed that a saved failed checkpoint could resume to a validated PDF without another authoring call.

An unfinished checkpoint that failed with the exact ancestry error before halving can now retry that synthesis once when the user selects Resume. It reuses committed diagnosis and assessment work, retains earlier reduction receipts, and spends only within the remaining budget. A retry that cannot finish falls through to Validate. An already published PDF with Revise skipped remains a completed paper.

## Progress proposal for Brian's approval

For long form **Write sections**, show completed sections divided by the fixed saved plan total, rounded down to the nearest 10%. Display the first percentage once at least 10% has been saved. Keep the exact section counts and the existing activity line. Show 100% only when the writing checkpoint has been committed. A single authoring call stays indeterminate.

Some **Extract evidence** paths have fixed batches and **Proofread** has fixed chunks for each pass. They can report progress for that batch set or named pass, but retries, consolidation, and additional passes make an overall stage percentage misleading. Retain exact counts on those paths. **Review publication standards, Planning, Revise, Validate, Generate PDF, Score, and Finish** stay indeterminate, using the current stage or substep text. PDF passes and editorial reductions can change in number as the job runs. Nothing estimates progress from elapsed time.

## Verification

- Focused generation fixture exercised ancestry and provider failure, mandatory validation and PDF publication, durable Score skip/undo, and cancellation of a proofreading provider that returned after cancellation.
- Editorial core fixture demonstrated successful singleton reduction with complete coverage.
- Real Chrome combined disclosure fixture verified saved skipped labels, absence of the scoring toggle, and the historical scoring opt-out display.
- The local `TMPDIR=/private/tmp ./sigma test` run passed. The first PR CI run passed all eight SIGMA shards. The Project Types browser scenario still asserted that every future stage lacked controls. The correction keeps that assertion for mandatory stages and adds Skip and undo checks for the eligible ones.
- The PR runs the existing full verification matrix. Smoke testing and explicit approval remain the release gate.

## Smoke follow-up: restarting skipped Revise

Skipped Revise on a published paper now has a visible `×` and remains a readable,
clickable timeline step. Restarting it creates a new run from the immutable
archived manuscript at Editorial Revision. It does not replay Write sections;
preflight excludes authoring calls. The prior paper and PDF remain unchanged.

Verification on the follow-up revision:

- `tests/paper_rewind.py`: 22 tests passed, including the provider-free archived-manuscript restart and authoring-call budget check.
- `browser_checks/project_types_436.py`: passed in real Chrome, including the skipped marker color/`×`, restart tooltip, and Editorial Revision confirmation target.
- Ruff check and format check passed across the repository; Pyright reported 0 errors, warnings, or information; `npm run build` passed.
- No paper generation was launched.

## Smoke follow-up: stable initial step bar

Fresh paper attempts now include `editorial_stage_version: 1` in the optimistic
queued progress state. The timeline therefore shows Editorial Revision from
the first render, before preflight or streamed worker progress arrives. The
same state is kept through confirmed fresh restarts instead of briefly
clearing the timeline to the legacy stage list. The existing projection test
now checks all 11 stages for a newly queued run, and the real-browser
acceptance asserts Editorial Revision when Start Paper queues the run.

Verification for this update:

- Frontend source-material suite: 113 passed; TypeScript check and Vite
  production build passed.
- `tests/paper_rewind.py`: 22 passed. Paper Part 1 and Part 2 editorial core
  cases passed in the repository runner.
- Changed Python files passed Ruff check and format. Full repository Ruff
  check and format also passed (729 files); Pyright reported 0 diagnostics.
- `./sigma test` completed with three failures outside this change:
  `tests/project_collaboration.py` had one assertion and four errors caused by
  rejected fixture paths; `tests/research_qa.py` failed because collaboration
  was unavailable; and `tests/papers_part2.py` timed out waiting for a
  provider-start event in its API-disconnect test. The runner consequently
  skipped its later build step; `npm run build` passed separately.
- The full Chrome acceptance did not reach its paper checks: its earlier Home
  model-cycle assertion received HTTP 403 for the settings write. The added
  paper assertion remains in the acceptance script. No live paper was
  generated.

## Browser CI follow-up

All eight SIGMA test shards passed on `8e415c1fa`. The standalone Project
Types job and the consolidated browser shard reported two assertion failures.
The new queue assertion matched a saved paper as well as the draft. It now
checks the draft card only. The combined disclosures scenario expected skipped
steps to have no button. It now verifies the accessible restart buttons and
SIGMA tooltips for skipped Editorial Revision and Proofread, while still
checking both skipped outcomes.

Both Ruff checks passed across the CI lint scope. Project Types and combined
disclosures both passed in local Chrome with the corrected assertions.

## Smoke follow-up: skipped step layout

Keep the skipped marker and its label on the first line, using the same
two-column layout as an active stage. The outcome remains below the label.
The Project Types scenario passed in local Chrome and checks the marker,
restart label and outcome positions. Ruff check and format both passed across
the CI lint scope.

An automatic Editorial Revision fallback records its diagnostic and the number
of editorial calls in the published paper record. Its partial editorial
checkpoint is only available while that run's work is retained. Publication
keeps the manuscript when revision was skipped, and an explicit restart from
Editorial Revision reuses that manuscript with a fresh editorial checkpoint.

## Smoke follow-up: Local failure visibility and temporary diagnostics

An automatic failure with explicit Local or Document attention is now
persisted as `failed`, rather than `skipped`, so the timeline does not imply
the operator skipped revision. The saved-paper summary carries the existing
failure diagnostic to the timeline, and its restart action begins at Editorial
Revision. Legacy optional-stage behavior is retained for papers without an
explicit attention choice.

Temporary `sigma.lifecycle` events record editorial start, provider schema and
duration, pass phase/status/call count, cancellation, and final fallback. They
exclude manuscript and prompt text. The strict paper-fixture log guard now
recognizes the exact expected diagnostics from existing provider-free failure
fixtures (3 provider failures, 7 pass failures, 7 fallbacks).

Verification for this update:

- Paper Part 1 passed with the strict diagnostic log guard; Paper Rewind passed
  (22 tests); Ruff check and format passed; Pyright reported 0 diagnostics; and
  the frontend production build passed.
- `TMPDIR=/private/tmp ./sigma test` reached the end but reported failures in
  `tests/sage_execution.py` (mixed runtime proposal did not queue) and the
  Paper Part 1 log guard before its expected counts were recorded. Paper Part
  1 passed when rerun after recording those exact fixture counts. The Sage
  failure reproduces in isolation and is outside this paper change.
- The local Project Types Chrome run stopped at its earlier Home model-cycle
  assertion. GitHub Chrome reached the saved-paper failure check and confirmed
  the diagnostic and failed outcome were rendered, but the test selected the
  short visual label instead of the DOM's full stage name. The selector now
  uses `Editorial Revision`. No live paper was generated.

The first pushed revision's CI also reported concurrency-sensitive research
checks in SIGMA Parts 4 and 5; those passed on the corrected revision. The
latest PR CI run passed all eight SIGMA shards, all four consolidated browser
groups, standalone Project Types Chrome acceptance, Ruff, frontend typecheck and
build, optimizer, storage/migration, and both PDF compiler checks.

## Paper Settings and Skip Score follow-up

Paper Settings now offers None, Local and experimental Document editorial
attention. Local defaults for new browser attempts. Existing checkpoints and
API callers that omit the setting retain the Document policy. Local sends
paragraphs in bounded batches, applies only edits to the same paragraph and
independently compares original and revised passages. Protected notation,
stable references, disclosure coverage and draft validation still gate
acceptance. Local skips the document synthesis and restructuring loop and
permits up to 24 editorial calls. None makes zero editorial calls. Restored
automatic scoring is a project browser preference and the accepted run retains
its own setting.

The publication handoff keeps the just-finished paper open and prevents idle
collaboration polling from selecting an older interrupted run. The red ✗
marker sits alongside each skipped label. Skipping active Score leaves the
existing PDF available and proceeds through Finish.

Provider-free verification covered Local and None publication with two and
zero editorial calls respectively, a running score cancelled after PDF
publication, 19 editorial tests and 22 saved-paper restart tests. The frontend
suite, production build, type checking and both Ruff checks passed.
Project Types and combined disclosures passed in local Chrome. Project Types
covered keyboard selection, the scoring preference on submission, Skip Score
through Finish with an older restart receipt present, and both skipped marker
positions. The full local suite was still running at publication.

## Experimental Document attention: bounded Local-first follow-up

Explicitly selected Document attention now runs the existing bounded Local
pass first. Once Local has an accepted, paper-validated draft, that draft and
its provider-call ledger are saved before Document requests begin. Document
receives that exact Local candidate as its immutable input. Its follow-up is
capped at eight provider attempts and three minutes per uninterrupted run; a
failed, invalid, exhausted, or timed-out Document pass publishes the accepted
Local draft with a diagnostic and separate attempt accounting. A user Skip
also keeps Local. Stop/Resume retains both checkpoints and does not replay
accepted Local work. Historical checkpoints and callers omitting an explicit
attention mode retain their previous Document behavior. No live paper or paid
provider call was used for this change.

The follow-up tests cover an applied heading edit, provider error, timeout,
exhausted budget, Skip, Stop/Resume, validation rewind, and immutable PDF
publication. The full `./sigma test` completed with one failure in the
unrelated `tests/sage_execution.py::test_mixed_queue_stop_and_resume` queue
state assertion; rerunning that test alone reproduced the failure. Both paper
integration shards and all editorial/recovery checks passed. Repository Ruff
check and format, Pyright, and the frontend production build passed. Real
Chrome Project Types acceptance passed before the final backend-only
validation guard; the frontend layout did not change in this follow-up.
Targeted retrieval/index redesign and live long-paper timing remain outside
this increment.

The first CI run exposed an unrelated teardown race in the paired iteration
contract suite: a queued diagnostic write could still be creating files when
its temporary project directory was removed. The test now flushes that
already-asserted session's diagnostic queue before directory cleanup. This
keeps the production behavior and every test assertion unchanged. The exact
case passes locally after the fix. The consolidated CI rerun on source commit
`15f108203` passed all eight SIGMA shards, browser acceptance, Project Types,
integrated storage, the PDF compiler, Ruff, typecheck/build, and optimizer
verification.

## Editorial patch quality failures and PDF diagnostics

Editorial patch validation now gets one bounded corrective provider attempt.
If a Local group still contains invalid patches, the core keeps only individually
safe edits and leaves affected passages unchanged. Document mode retains every
target in a failed issue unchanged and continues the other issues. Both paths
keep exact protected-notation, source-hash, identity and editability checks. A
Document run with no accepted edits can complete as a justified no-edit result
when the independent assessment finds the unchanged candidate faithful and
disclosure coverage complete. The saved editorial receipt records a bounded
diagnostic, which is included in `generation.sigma_issues` and therefore in the
existing optional PDF diagnostics appendix. The Research Issues and Limitations
section remains reserved for research limitations.

Local assessment rejection is also now passage-batch scoped. It restores only
the text from a rejected assessment batch, retains edits from batches that pass,
and records the assessment category in the checkpoint diagnostic. Local writing
guidance favors direct, persuasive prose and accepts modest improvements in
clarity, flow, concision, naturalness or persuasive force without demanding
perfect prose. This covers the observed
`Independent assessment rejected local editorial edits` failure without
relying on another paid run.

Verification for this follow-up:

- All 24 provider-free editorial core tests passed, including repairs and
  persistent invalid patches in Local and Document modes.
- Local assessment regressions prove rejected edits roll back at batch scope,
  passing neighboring edits remain, and an all-rejected pass completes with
  the unchanged manuscript and a diagnostic.
- Paper integration Parts 1 and 2 passed, including the mandatory editorial
  regression suite and real PDF/layout scenarios.
- Repository Ruff check/format and Pyright passed; frontend typecheck and
  production build passed; Increment 15 offline-pairs check passed.
- The full `./sigma test` reached completion but reported unrelated failures
  in `tests/project_collaboration.py` (fixture workspace path rejected as a
  symlink) and `tests/research_qa.py` (collaboration unavailable for its
  fixture project).
  Its Increment 15 and frontend-build steps were skipped after those failures,
  then passed when run directly. No tests or assertions were weakened.
- No live paper or paid provider call was used.

## Paper 5 smoke follow-up

The saved paper and lifecycle log identify the failure as incomplete or duplicate
Local assessment passage coverage. The run completed two patch requests and
one assessment request before falling back to the original draft.

Local now validates review coverage and references together. It retries an
invalid review once when the call budget allows and restores the batch's
original text if the result still cannot be verified. Other review batches
can retain their accepted edits. The acceptance receipt distinguishes facts
confirmed in the manuscript from frozen disclosures the PDF must render
separately. This preserves disclosures when a review omits them or cites a
reverted passage. Existing receipts and initial request keys keep their
original meaning.

- Offline replay with Paper 5's saved draft and frozen evidence reproduced
  the malformed review condition. A corrected retry kept the edit. Repeated
  malformed reviews kept the original draft. Both outputs rendered all seven
  required disclosures in TeX. Provider responses were injected for this
  replay.
- All 25 editorial core tests and Paper Integration Part 1 passed, including
  the forced disclosure rendering fixture. No live provider call was made.
- The full local suite with `TMPDIR=/private/tmp` and all PR CI checks passed
  on `802c07f85`.

## PSI 1.1 Local editorial capacity

The saved PSI 1.1 Paper 2 failed during grouping before dispatching any
editorial requests. Its record lists Luna Low. The archived draft contains
111 paragraphs and 952 total rows when the full manuscript and its metadata
are expanded into individual fields.

New Local runs send reader prose for assessment. They keep the frozen
editorial policy, paper requirements, and disclosures, and omit the research
brief from repeat requests. A patch batch now fits the response's maximum
number of edits. Existing Local checkpoints with recorded requests retain
their original inputs. The Document pass keeps its existing scope and budget.

- The saved PSI draft completed a provider-free replay with synthetic edits
  to all 111 paragraphs, using seven patch requests and nine assessments.
- The saved ONP 1.5 Paper 12 draft sent all 34 paragraphs through Local
  batching in a provider-free replay, using three patch requests and three
  assessments with unchanged text. These checks measure coverage and
  request count. Live editorial quality remains unverified.
- All 26 editorial core tests passed, including the new large manuscript
  fixture. Paper Integration Part 1, Ruff, and Pyright passed. No paid calls
  were made.

## Local revision batch progress

Revise displays the number of completed batches out of the total for the
current phase. The activity line identifies editing or independent review.
The review count starts at zero once the edited draft determines its review
groups. A retry does not advance the count. Resume reconstructs saved results
without rewinding the displayed counter. During experimental Document
synthesis the count is indeterminate.

- The coverage retry regression verified that retries do not add progress
  ticks. Paper Integration Part 1 verified both phases in the actual
  generation event stream, followed by the Document pass.
- The Chrome fixture checks `Revising (6/7)` and the transition to
  `Revising (0/8)`. The local full Chrome scenario stopped at its existing
  Home model selector assertion before reaching the timeline. Frontend
  type checking and both Ruff checks passed.

## Local review reliability and request time

PSI Paper 4 completed seven of eight review batches. Its final request
returned a temporary provider failure after 900 seconds. The previous
fallback published the original manuscript even though the checkpoint
contained reviewed edits to 21 of 111 paragraphs.

Local gives an editing request at most 90 seconds and an independent
review request at most 60 seconds. A timeout, transient provider failure,
or unusable response is confined to its batch. Local retains the original
text for unreviewed passages and keeps verified edits from other batches.
An unavailable attempt is kept in the ledger. Resume reuses its disposition
without dispatching it again. User Stop and process interruption retain the
existing authorization rules for uncertain calls.

Fresh Local runs ask the independent reviewer to assess changed paragraphs.
The renderer includes frozen disclosures whenever the review does not establish
their coverage in the revised text. In-flight work continues with its saved
review scope and request identities.

- The integration fixture published a paper with the first approved edit
  and the original text of a second paragraph after its review timed out.
  It verified both the unavailable attempt and the generation diagnostic.
- Offline simulation on the archived PSI draft proposed 24 edits in seven
  editing requests and reviewed them in two requests. Injecting a failure in
  the last review retained the first 15 edits and withheld the other nine.
  The ONP draft simulation used three edit requests and one review for 12
  proposed edits. These are request counts from injected provider responses.
- The 27 editorial tests, both paper integration shards, Ruff check/format,
  and Pyright passed. No paid provider calls were made.

## Cumulative Local batch count

Editing three batches advances Revise through `1/3`, `2/3`, and
`3/3`. The phase label says Editing paragraphs. Once the proposed edits
determine the review batches, the denominator expands and the numerator
keeps the processed editing batches. For one review batch the first review
display is `3/4` with Reviewing edits underneath. The count measures batch
dispositions, including a batch whose text was withheld. Retries add no
extra tick.

The browser acceptance fixture checks each transition above. The core
fixture verifies that seven editing batches are carried forward into the
review count, and the generation fixture verifies the values sent to the
browser.

## Local editorial quality and recovery follow-up

Fresh Local revisions now send smaller editing groups with each paragraph's
section heading and a bounded project brief. The editor is asked to lead with
the supported point that serves the project deliverables, trim distracting
background and repetition, simplify clause structure, and keep necessary
qualifications close to the claims they limit. An independent decision is
recorded for each changed paragraph. Only a unique approval publishes that
paragraph's edit, so a missing, duplicated, or rejected decision does not
throw away approved edits elsewhere. Existing saved review scopes retain their
original request format for resume compatibility.

- Added a core regression for mixed approval, rejection, missing and duplicate
  decisions, with the project brief and deliverables passed to the editor.
- The archived ONP 1.5 Paper 14 replay remains the available prose check: nine
  of 35 paragraphs changed. No live provider call was made to claim a new
  quality improvement. This prompt and recovery change needs smoke testing on
  ONP to assess its prose effect.
- Both Ruff commands passed with the same paths as CI. Pyright passed.
  `TMPDIR=/private/tmp ./sigma test` passed on the editorial patch before a
  comment-only source change. The rerun with the default macOS temporary
  path passed both paper integration shards and all 28 editorial tests, and
  failed collaboration, research Q/A, and storage. Collaboration and Q/A
  passed when rerun individually with `TMPDIR=/private/tmp`.

## Restart a completed Revise step

Clicking a completed Revise step on a published paper now targets Editorial
Revision. The server restores the archived manuscript and starts progress
at Revise. The confirmation keeps the requested target if the checkpoint
lookup fails and shows the error.

All 22 rewind tests, the frontend build and both CI-scope Ruff checks passed.
The local Chrome scenario stopped at the Home model selector assertion before
it reached the paper timeline. The full local suite was started.

## Disclosure inventory recovery

Revise bounds the disclosure rows and reference lists sent to the provider.
The PDF still derives its research boundaries from the frozen evidence and
run diagnostics report any reduction in the editorial inventory. The
checkpoint is validated before the new inventory enters the working state,
so a rejected inventory cannot also prevent saving the fallback.

The provider-free regression published the approved edit with 33 disclosure
rows, 70 references per row, and a later review timeout. It verified the
bounded inventory, original text for the timed-out paragraph, and the saved
diagnostic. The targeted regression and both CI-scope Ruff checks passed.
