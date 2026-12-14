# Independent dual-PMT browser acceptance (#1537)

Base: 221c6dc399ba0b024c56e819a6ec72b913c51b7d. Scope: #1510, #1511, #1513, #1514. All assertions must exercise real SIGMA UI, deterministic fixture HTTP, and exact independent accepted-state readback. No live/paid inference, credentials, production changes, or extra controls. Existing provider-session-generation and transcript_reconciliation tests are not replaced.

## Cases to wire into the existing browser harness

| Case | Stimulus and independent observable assertion | Required fixture seam |
| --- | --- | --- |
| D2-01 migration | Open dialog with old single-model settings. Primary shows saved connection/model/thinking; Secondary absent. A successful readback does not silently choose or persist Secondary. | G inventory and catalog DTO |
| D2-02 master | Disable master in Primary. Secondary cannot be activated, no Secondary master exists, effective role selection is disabled. Re-enable through Primary using approved existing selection semantics. | G actual master control and readback |
| D2-03 same connection | Choose a distinct model/thinking pair for Secondary on the same authorized connection. Save/read back independently; Primary unchanged. Repeat after reopening. | G slot selection/preference endpoints |
| D2-04 different connection | Primary uses authorized personal/sponsored ChatGPT, Secondary uses authorized Gemini project (different identifiers). Exact model/thinking and server-derived sponsorship stay distinct. | G slot catalog and selection |
| D2-05 symmetric swap | With both slots configured and unequal, click Swap with Secondary in Primary, then reopen and verify reversed complete tuples and one atomic mutation. Click Swap with Primary in Secondary; verify original tuples restored by one atomic mutation. | G atomic swap endpoint and operation receipt |
| D2-06 stale and cancel | Delay a swap response/readback; introduce a newer accepted revision or reject the stale CAS; assert no partial slot write, no false saved success. Exercise actual cancel/dismiss behavior without inventing a draft lifecycle; accepted state remains unchanged on cancelled unapplied operation. | G revision/receipt and dialog semantics |
| D2-07 unconfigured vs unavailable | For no configured Secondary, authoritative role projection resolves Primary. For explicitly configured unavailable Secondary, preserve its configured identity, expose unavailable and deny dispatch rather than substitute Primary; master off yields no effective selection. | G readback + C role resolution; browser does not prove transport authorization |
| D2-08 provenance | Show saved Investigator ChatGPT:Sol:High and Skeptic Gemini:Neon:Medium in the real transcript. Change current preference to distinct PMT; old headings/metadata stay unchanged. Sponsored ChatGPT uses canonical ChatGPT name; no raw transport IDs. Unknown historical PMT does not get relabeled. | R/C actual transcript projection and fixture identity |
| D2-09 Brainstorm | Two completed co-investigator contributions have distinct IDs, one complete message each, actual immutable PMTs, order and original text preserved on reopen. No research-shaped JSON body, obligation fields or forced scoring rendered for new version. Normal research and historical Brainstorm remain readable; existing copy/markdown checks unchanged. | R message version and real saved reader projection |
| D2-10 operational isolation | No escaped API/network requests, no unapproved sponsor mutation, no real auth or provider calls. Use actual React providers and SessionLogPage, fail closed on unexpected mocked paths. | existing provider-session-generation and transcript_reconciliation harness |

Unconfigured swap is intentionally **not tested or specified** until operator decides. No assertion mandates a new tab implementation, exact unavailable prose or metadata location before G/R publish their implementation. Assertions use accessible controls, stable existing transcript entry identity, and real rendered heading/metadata. Compare exact authoritative connection IDs (including distinct accounts/projects), not display names alone.

## Runner and evidence

- Reuse `frontend/tests/provider-session-generation.tsx` deferred mock transport conventions, `browser_checks/provider_session_generation.py` real Chromium interaction pattern, and `browser_checks/transcript_reconciliation.py` saved/raw transcript identity and lossless text controls.
- Add the final fixture invocation to the existing shared-server browser group only when the owning contracts are available. Reconcile both `tests/ci_browser_serial_workflow.yml` and explicit `browser_checks/parallel_pilot.py` inventory if adding a separate script. Do not bypass existing required checks or launch standalone partial CI.
- `browser_checks/dual_pmt_assertions.py` contains reusable readback/DOM checks; it is not a standalone passing fixture. Next action is wire actual G/R/C DTOs and DOM controls to those assertions on combined candidate, then run real browser checks and report exact-head outcomes.
- Role dispatch, physical payer/receipt accounting, portable session/paper resume, and provider-neutral sponsor authorization are separate B/C/M/D offline acceptance, not established by mocked browser data. No claim of live provider parity.
