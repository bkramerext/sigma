# Issue 1296 editorial judgments and prose

Fresh Local revisions can edit the abstract, body paragraphs, and conclusions.
The editor sees the passage's role, project brief, and deliverables. It leads
with a supported judgment, makes evidence and consequences explicit, and
rewrites stock contrasts and inflated prose. Review evaluates each changed
passage separately and protects its evidence, qualifications, and claim
references. Existing checkpoints retain their saved request format.

Invalid edits are withheld while safe neighboring edits remain eligible for
review. The reviewer makes no disclosure coverage decisions in this mode.
The receipt retains the inventory and the renderer includes its disclosures.

A replay against archived ONP 1.5 Paper 16 used injected responses and three
editing requests of 12, 12, and 10 passages, followed by one review request.
The second editing batch failed. The supplied revisions to the abstract, first
body paragraph, and first conclusion survived. The receipt reported 3 of 34
passages revised and one unavailable batch. This verifies coverage and
recovery. Live prose quality, elapsed time, and scoring still need a smoke test.

All 29 editorial core tests, Paper Integration Part 1, Pyright, and both
CI-scope Ruff checks passed locally. The full local test suite was started.

Adversarial review reproduced two failures. The manifest silently skipped
abstracts longer than 4,000 characters, and one expanded review pair could
prevent review of all edits. Fresh runs keep the abstract whole and check
each edit against the actual review payload size before grouping requests.
An oversized edit keeps its original text and records a diagnostic. An
oversized abstract input also records a diagnostic. Saved checkpoints retain
their existing request format.

All 31 editorial core tests and both CI-scope Ruff checks passed. The new
regressions covered a long abstract and a review pair that exceeded the
request limit while a neighboring edit survived.
