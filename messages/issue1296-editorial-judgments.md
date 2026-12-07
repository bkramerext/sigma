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

## Give the first editing pass the paper's context

Paper 17 proposed edits for 38 of 39 eligible passages. The reviewer accepted
27. Nine lacked a meaningful gain and two changed meaning. The main opportunity
is to improve what the editor writes on its first pass.

Fresh Local runs use a compact, deterministic outline drawn from the abstract,
each section's heading and opening, and the conclusions. Both editor and reviewer
get the same original outline. The editor assigns a role to each passage,
reorders or combines sentences when useful, and cuts repeated framing or
process narration. Problem framing and methods now join the abstract, body,
and conclusions as eligible passages. Review requires each edit to stand
independently and preserve its claims, support, and material qualifications.
There are no added editing or planning stages. Runs already in progress
retain their original request format.

A provider-free replay of Paper 17's frozen source manuscript used the actual
project brief and editorial guide. A 4,557-byte outline accompanied three
editing batches of 14, 14 and 13 passages. With the second batch unavailable,
one review request accepted the five supplied rewrites in the abstract,
problem framing, methods, body and conclusions. The diagnostic reported five
of 41 eligible passages revised. This verifies routing, protection and recovery
with injected responses. It cannot measure live editorial quality or usage.

All 32 editorial tests, Paper Integration Part 1, Pyright, and both CI-scope
Ruff checks passed. The full local suite was started.
