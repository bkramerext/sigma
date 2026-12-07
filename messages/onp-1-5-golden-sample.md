# ONP 1.5 golden sample

Paper 16 is the golden result. The published PDF matches its archived hash,
and the text edition was extracted from all 15 PDF pages. The README links to
the PDF, plain text, and TeX under `papers/`.

The Samples entry preserves the project and its saved research session through
SIGMA's sample export sanitizer. The golden paper lives beside the other example
papers because its editorial receipt is bound to the source project identity.
The existing ONP sample and its older artifacts remain available.

Verified in real Chrome that a guest can open ONP 1.5 from Samples. A separate
catalog and copy check verified distinct project IDs and the restored research
session. The PDF hash and staged diff checks passed. The full local suite was
started with `TMPDIR=/private/tmp`.
