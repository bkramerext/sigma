# SIGMA provider-agnostic inference architecture

**Status:** Target architecture for campaign [#1332](https://github.com/bkramerext/sigma/issues/1332), not a certification that every migration or acceptance gate is complete.

## Motivation

Gemini is the forcing function, not the ultimate objective. Introducing a second inference provider exposes assumptions that were harmless in a single-provider system but had leaked into scientific scheduling, context construction, persistence, funding, and recovery. The goal is to make these features genuinely provider-independent so that adding Claude, Grok, or another compatible provider does not require another domain migration.

## Architecture

```mermaid
flowchart TB
  subgraph Features["Provider-agnostic SIGMA features"]
    direction LR
    Research["Research"]
    Adaptive["Adaptive strategies"]
    Papers["Papers"]
    Context["Context optimization"]
    Agentic["Agentic"]
    Curation["Curation"]
  end
  Features --> Contract["SIGMA execution contract<br/>Semantic requests · Evidence · Checkpoints<br/>Authorization · Budgets · Receipts · Recovery"]
  Contract --> Adapters["Pydantic AI + transport adapters<br/>Native protocol and capability differences"]
  Adapters --> ChatGPT["ChatGPT<br/>This campaign"]
  Adapters --> Gemini["Gemini<br/>This campaign"]
  Adapters -.-> Claude["Claude<br/>Future"]
  Adapters -.-> Grok["Grok<br/>Future"]
  classDef domain fill:#eaf6ed,stroke:#278348,color:#183c25
  classDef contract fill:#e8f0ff,stroke:#3568ba,color:#163c73
  classDef adapter fill:#eef1f5,stroke:#64748b,color:#263345
  classDef future fill:#f5f5f5,stroke:#64748b,stroke-dasharray: 4 3,color:#374151
  class Research,Adaptive,Papers,Context,Agentic,Curation,ChatGPT,Gemini domain
  class Contract contract
  class Adapters adapter
  class Claude,Grok future
```

The arrows represent logical dependency and execution boundaries, not a proposal to introduce a separate service for each box. The existing approved Pydantic AI inference-only surface and minimal SIGMA-owned execution contract are the implementation basis; there is no new agent framework or custom compiler IR implied.

## Responsibilities

| Layer | Responsibility |
| --- | --- |
| Domain features | Scientific decisions, accepted findings, adaptive policies, evidence dependencies, publication and semantic checkpoints. No provider-native request or response protocol. |
| Execution contract | Bind each physical attempt to an authorized connection, model, thinking level and funding source; enforce budgets, validate structured output, expose normalized progress and usage, and preserve checkpoint/recovery semantics. |
| Integration boundary | Model discovery, capability checks, account/project authorization, credential custody, native transport and protocol translation, usage/pricing normalization, provider-specific continuation. |
| Persistence | Portable scientific state plus immutable per-attempt provider/model/funding provenance; no credentials or incompatible native continuation in transferable project bundles. |

Provider-agnostic features do not imply identical provider capabilities. Context limits, reasoning controls, structured output support, transport behavior, and usage reporting may differ. Capability checks belong at the integration boundary. Unsupported or unverified capabilities must remain explicit and fail closed; an adapter must not silently approximate a requested feature or reroute a dispatched or ambiguous-charge operation.

## A continuous scientific session

```mermaid
flowchart LR
  I["Investigator<br/>ChatGPT"] --> S["Skeptic<br/>Gemini"] --> V["Supervisor<br/>ChatGPT"]
  I --> H["Portable scientific state<br/>Evidence · Checkpoints · Accounting"]
  S --> H
  V --> H
```

This is the required portability model, not a requirement for a new per-role selector in the initial UI. A provider/model binding is immutable for a physical attempt and its receipt, not for a project or session. A subsequent authorized attempt can use another compatible connection without replaying accepted work. Financial settlement and scientific delivery are distinct: ambiguous or incomplete usage must not be interpreted as zero cost or permission to replay.

## Adding another provider

| Component | Expected additional work |
| --- | --- |
| Research scheduling, adaptive policies, papers, context optimization, scientific persistence | No provider-specific domain changes |
| Authentication and credentials | Provider-specific integration and isolation |
| Funding and pricing | Provider-specific policy and reviewed limits |
| Catalog and capabilities | Discovery and compatibility validation |
| Native inference | Adapter/transport and protocol validation |
| Tests | Provider compatibility, mixed-provider portability, recovery and regression acceptance |

The architectural litmus test is whether introducing Claude or Grok requires provider-specific protocol handling in research or paper domain modules. If it does, the abstraction is incomplete. A new provider may nevertheless require a deliberate extension of a genuinely provider-neutral capability contract, followed by regression testing across existing providers.

## Completion and limitations

Campaign #1332 remains the canonical scope and acceptance authority. This diagram does not expand that scope to implementation of Claude or Grok now, waive existing acceptance gates, or establish live provider compatibility. Existing ChatGPT behavior, actual Gemini portability, all supported consumer paths, immutable funding and accounting, credential isolation, and recovery must be verified. In particular, subscription-native Personal ChatGPT bounds and hosted transport authority must be demonstrated rather than assumed.

Gemini is analogous to a second compiler backend: the second target forces the separation of target-specific behavior from target-independent passes. Subsequent backends test whether that separation is real.
