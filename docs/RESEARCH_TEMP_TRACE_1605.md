# Temporary research trace (#1605)

This is a **short-lived field-debugging branch** for finding why an actual SIGMA
research session fails when deterministic CI passes. It is not the permanent
diagnosis subsystem. Remove the instrumentation after the incident is resolved.

## Operator run

1. Launch the **exact SHA** supplied in the PR handoff, using the existing SIGMA
   launcher. Temporary tracing is **on by default in this branch**. Set
   \`SIGMA_RESEARCH_TRACE=0\` only if you need to turn it off.
2. Start one **fresh, short** research session on a copy of the problem that
   previously failed. Use the same intentionally selected provider/model and
   Thinking, with existing SIGMA caps. Do not retry an uncertain original call
   to create diagnostic evidence. No special "diagnose" mode is necessary.
3. Download the normal latest **Session Log** and **Project Diagnostics**.
   The already-authenticated read-only routes are:
   - \`GET /api/projects/export/session-logs?path=<project-path>&selection=latest\`
   - \`GET /api/projects/diagnostics/download?path=<project-path>\`
   Both require an authorized project path, use the browser's SIGMA login, and
   must not be pasted into a public GitHub issue. The Project Diagnostics
   download is most useful for a pre-session failure.
4. Attach the **private exported logs** to the engineering conversation (one
   pair of files, not many screenshots). An external coding agent connected
   only to GitHub cannot read this private runtime state automatically.

## What the trace proves, and what it does not

All trace rows have \`stage=research_trace\` and \`trace=v1\`. They link the
original session and attempt, and mark Start, queue/worker, route selection,
durable role reservation, credential resolution, context optimization, wire
preparation, admission, dispatch entry, settlement, response parsing,
validation, Supervisor, reference compilation, Stop and Resume.

Only fixed stage and outcome codes, whitelisted provider family/role,
numeric cycle/HTTP status, provider model *fingerprint*, safe exception class,
and matched-original receipt state are retained. **No prompts, bodies, model
response, raw exception text, credential, headers, account IDs or filesystem
paths** are included. The existing project diagnostics log is owner-scoped,
size-limited and kept outside normal project output.

A trace row marked \`provider_dispatch\` says execution reached that stage;
it does **not** independently prove the request reached the provider.
\`receipt=terminal\` does **not** prove verified financial settlement.
Only the original receipt and provider ledger can establish payment and safe
recovery. An absent trace record is not proof of no dispatch.

Trace logging is best-effort, intentionally does not hold or release funds,
change completion decisions, retry a request, alter account/model selection,
or bypass existing admission/recovery safeguards.

## Scope/cleanup

Source: \`research_debug_trace.py\`, stage callbacks in
\`research_attempt_diagnostics.py\` / \`research_role_ingress.py\`, and
research scheduler/reference compiler instrumentation. Tests:
\`tests/test_research_debug_trace_1605.py\`. On resolution, revert the temporary
trace patch (and clean private diagnostic events under approved retention
procedures); retain any independently justified production bug fixes.
