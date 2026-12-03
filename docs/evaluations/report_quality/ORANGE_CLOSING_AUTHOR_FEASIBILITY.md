# ORANGE #1157: closing-author feasibility model

Base: 49a6e4bec9848a86fb6a023a19ee4fd6639efd9a. Prototype only; no production imports, schema changes, provider calls or new CI gates.

Run `node docs/evaluations/report_quality/orange_closing_author_probe.mjs`. The model was executed in a V8 isolate; no native SIGMA integration or pinned local Ruff test was run. The fixture authors both candidate summaries; this demonstrates structural handoff, not semantic synthesis quality.

## Result

```json
{
  "checks": "17 structural assertions passed",
  "packet_bytes": 1089,
  "timing_seconds_model": [
    {
      "sections": 1,
      "parallel": 30,
      "closing": 30,
      "extra": 0,
      "calls": 1
    },
    {
      "sections": 2,
      "parallel": 30,
      "closing": 60,
      "extra": 30,
      "calls": 2
    },
    {
      "sections": 3,
      "parallel": 30,
      "closing": 60,
      "extra": 30,
      "calls": 3
    },
    {
      "sections": 4,
      "parallel": 30,
      "closing": 60,
      "extra": 30,
      "calls": 4
    },
    {
      "sections": 5,
      "parallel": 60,
      "closing": 60,
      "extra": 0,
      "calls": 5
    },
    {
      "sections": 8,
      "parallel": 60,
      "closing": 90,
      "extra": 30,
      "calls": 8
    },
    {
      "sections": 8,
      "parallel": 90,
      "closing": 120,
      "extra": 30,
      "calls": 8
    }
  ],
  "packet_scenarios": [
    {
      "sections": 1,
      "own_evidence_bytes": 40000,
      "wire_bytes": 40522,
      "status": "ready"
    },
    {
      "sections": 1,
      "own_evidence_bytes": 120000,
      "wire_bytes": 120522,
      "status": "ready"
    },
    {
      "sections": 1,
      "own_evidence_bytes": 200000,
      "wire_bytes": 200522,
      "status": "ready"
    },
    {
      "sections": 3,
      "own_evidence_bytes": 40000,
      "wire_bytes": 88831,
      "status": "ready"
    },
    {
      "sections": 3,
      "own_evidence_bytes": 120000,
      "wire_bytes": 168831,
      "status": "ready"
    },
    {
      "sections": 3,
      "own_evidence_bytes": 200000,
      "wire_bytes": 248831,
      "status": "overflow"
    },
    {
      "sections": 8,
      "own_evidence_bytes": 40000,
      "wire_bytes": 209606,
      "status": "ready"
    },
    {
      "sections": 8,
      "own_evidence_bytes": 120000,
      "wire_bytes": 289606,
      "status": "overflow"
    },
    {
      "sections": 8,
      "own_evidence_bytes": 200000,
      "wire_bytes": 369606,
      "status": "overflow"
    }
  ]
}
```

## Mechanism and limitations

The current plan fixes abstract and conclusion before concurrent section writing. A closing author could reuse the last section call, receiving complete prior section responses plus their delivered evidence packets, without evicting its own evidence. The prototype uses full records rather than excerpt heuristics; it deliberately refuses the closing handoff on overflow. This does not block the ordinary publication path or imply that an unreconciled plan was reconciled. The actual production path does not currently retain these exact prior delivery packets as a closing-author contract; additional persistence and identity design would be required. The synthetic own-input field excludes the real additional instruction/schema overhead; numbers are illustrative, not actual provider tokens or paper timing.

The current four-slot section scheduler is modeled with equal 30-second durations and one heterogeneous vector. Serializing the final call increases the critical path in many cases despite unchanged call count (planning call is unchanged, not included in the table). A closing response would also be larger and could cost more tokens and wall time; no provider performance is inferred. The full packet frequently exceeds 220,000 bytes even with only synthetic 8 KB body + 16 KB evidence per prior section. Actual authoring can exceed these sizes. A compact packet of author-selected summaries would reduce cost but could hide decisive hypotheses or adverse evidence; no automatic safe summarization is established.

The model checks exact request identity, no replay of an uncertain dispatch, unchanged frozen plan, referenced claim membership, original source packet retention and prior body order. It does not validate claim meaning, semantic support, cross-section contradictions, final response schema, actual checkpoint migration or provider behavior. A returned proposal does not overwrite frozen/published claims. A narrowed judgment or status correction would still require evidence-aware authoring and review; the mock simply shows the data can be delivered. The one-section case has no prior-section dependency.

## Recommendation

Do not roll out the serial closing author as a default yet. Retain the existing parallel path and measure actual manuscript discrepancy rates and packet sizes in the next operator-generated ONP paper and mathematical regression samples. Examine an explicitly optional closing-author path only where full required inputs fit and evidence suggests the consistency benefit warrants the latency. An alternative low-cost experiment is author-provided exact material discrepancies recorded with existing section results for review, without forcing agreement or adding a call. No automatic prose rewrite, stronger claims, universal template, extra mandatory gate or live provider call is authorized by this study.