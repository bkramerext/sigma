// Isolated provider-free feasibility model. Not imported by production SIGMA.
// Run with node; no dependencies, no network, no real provider response.
function run() {
    const check = (ok, label) => { if (!ok) throw new Error(label); };
    const bytes = (s) => Array.from(s).reduce((n, c) => {
        const cp = c.codePointAt(0);
        return n + (cp < 128 ? 1 : cp < 2048 ? 2 : cp < 65536 ? 3 : 4);
    }, 0);
    const wire = (x) => JSON.stringify(x);
    const limit = 220000;
    // A deliberately strict feasibility model: whole records or no closing handoff.
    // No assertion of completeness of underlying research, no semantic rewrite.
    function prepare(plan, ownInput, saved, bound = limit) {
        const prior = plan.sections.slice(0, -1);
        if (prior.some((section) => !Object.hasOwn(saved, section.id))) return {status: "pending"};
        const records = prior.map((section) => ({
            section, ...saved[section.id],
        }));
        const payload = wire({
            ...ownInput,
            closing_author_context: {
                planned_abstract: plan.abstract,
                planned_conclusions: plan.conclusions,
                claims: plan.claims,
                prior_sections: records,
                scope: "Complete saved prior section responses and supplied evidence packets only; not complete research.",
            },
        });
        const size = bytes(payload);
        return size <= bound ? {status: "ready", payload, size} :
            {status: "overflow", size, bound};
    }
    function accept(plan, checkpoint, exactRequest, response) {
        if (checkpoint.status !== "dispatched" || checkpoint.payload !== exactRequest)
            return {status: "rejected_identity"};
        const ids = new Set(plan.claims.map((claim) => claim.id));
        if (!response.abstract || !response.conclusion || !response.claim_ids.length ||
            response.claim_ids.some((id) => !ids.has(id)))
            return {status: "rejected_links"};
        // Keep the authored proposal distinct from authoritative frozen claims.
        // Semantic adequacy and applicability are NOT determined by this simulation.
        return {status: "complete", payload: exactRequest, response};
    }
    function resume(checkpoint) {
        if (checkpoint.status === "complete") return {action: "reuse", response: checkpoint.response};
        if (checkpoint.status === "dispatched") return {action: "no_replay"};
        return {action: "prepare"};
    }
    const base = {
        abstract: "A uniform bound is proposed.",
        conclusions: ["The uniform bound appears applicable."],
        claims: [
            {id: "C1", statement: "If H holds, the estimate follows.", status: "conditional", refs: ["S1"]},
            {id: "C2", statement: "At the endpoint H fails.", status: "established", refs: ["S2"]},
        ],
        sections: [{id: "1", claims: ["C1"]}, {id: "2", claims: ["C2"]}, {id: "3", claims: ["C1", "C2"]}],
    };
    const saved = {
        "2": {draft: {paragraphs: ["At the endpoint H fails. This is a counterexample to unconditional extension."], tables: [], examples: []}, supplied_excerpts: [{ref: "S2", text: "At the endpoint H fails."}]},
        "1": {draft: {paragraphs: ["The derivation requires H; the estimate follows under H."], tables: [], examples: []}, supplied_excerpts: [{ref: "S1", text: "If H holds, the estimate follows."}]},
    };
    const own = {section: base.sections[2], evidence: [{ref: "S1", text: "If H holds, the estimate follows."}, {ref: "S2", text: "At the endpoint H fails."}]};
    const original = wire(base);
    const request = prepare(base, own, saved);
    check(request.status === "ready", "complete prior material fits");
    const packet = JSON.parse(request.payload);
    check(packet.closing_author_context.prior_sections[0].section.id === "1", "outline order, not completion order");
    check(packet.closing_author_context.prior_sections[1].draft.paragraphs[0].includes("counterexample"), "counterexample retained");
    check(packet.closing_author_context.prior_sections[0].draft.paragraphs[0].includes("requires H"), "math hypothesis retained");
    check(wire(packet.evidence) === wire(own.evidence), "own evidence preserved");
    check(prepare(base, own, {"1": saved["1"]}).status === "pending", "missing prior body cannot be treated as complete");
    check(prepare(base, own, saved, request.size - 1).status === "overflow", "overflow rejects entire handoff");
    check(prepare(base, own, saved, request.size).status === "ready", "exact boundary");
    check(prepare(base, own, {"1": saved["1"], "2": saved["2"]}).payload === request.payload, "resume order identity");
    const dispatched = {status: "dispatched", payload: request.payload};
    check(resume(dispatched).action === "no_replay", "uncertain paid dispatch fenced");
    const narrowed = {abstract: "The estimate follows only under H.", conclusion: "The endpoint counterexample precludes unconditional extension.", claim_ids: ["C1", "C2"]};
    const result = accept(base, dispatched, request.payload, narrowed);
    check(result.status === "complete" && wire(resume(result).response) === wire(narrowed), "completed response reused");
    check(accept(base, dispatched, request.payload + " ", narrowed).status === "rejected_identity", "changed packet not replayed");
    check(accept(base, dispatched, request.payload, {...narrowed, claim_ids: ["C99"]}).status === "rejected_links", "unknown claim rejected");
    check(wire(base) === original, "frozen plan and claims remain unchanged");
    const unchanged = {abstract: base.abstract, conclusion: base.conclusions[0], claim_ids: ["C1"]};
    check(accept(base, dispatched, request.payload, unchanged).status === "complete", "unchanged authored summary allowed");
    const single = {...base, sections: [base.sections[0]]};
    const singlePacket = prepare(single, {section: single.sections[0], evidence: own.evidence}, {});
    check(singlePacket.status === "ready" && !JSON.parse(singlePacket.payload).closing_author_context.prior_sections.length, "one section no preceding dependency");
    check(bytes("α—😀") === 9, "UTF-8 byte accounting");
    function schedule(durations, concurrency = 4) {
        const makespan = (ds) => {
            const slots = Array(concurrency).fill(0);
            for (const d of ds) {
                const i = slots.indexOf(Math.min(...slots));
                slots[i] += d;
            }
            return Math.max(...slots);
        };
        const parallel = makespan(durations);
        const closing = makespan(durations.slice(0, -1)) + durations.at(-1);
        return {sections: durations.length, parallel, closing, extra: closing - parallel, calls: durations.length};
    }
    const timings = [1, 2, 3, 4, 5, 8].map((n) => schedule(Array(n).fill(30)));
    timings.push(schedule([15, 50, 20, 30, 15, 40, 25, 60]));
    const sizes = [];
    for (const n of [1, 3, 8]) {
        for (const ownSize of [40000, 120000, 200000]) {
            const plan = {...base, sections: Array.from({length: n}, (_, i) => ({id: String(i + 1), claims: ["C1", "C2"]}))};
            const records = Object.fromEntries(plan.sections.slice(0, -1).map((s) => [s.id, {
                draft: {paragraphs: Array(5).fill("a".repeat(1600)), tables: [], examples: []},
                supplied_excerpts: [{ref: "S1", text: "b".repeat(16000)}],
            }]));
            const proposal = prepare(plan, {section: plan.sections.at(-1), evidence: "c".repeat(ownSize)}, records);
            sizes.push({sections: n, own_evidence_bytes: ownSize, wire_bytes: proposal.size, status: proposal.status});
        }
    }
    return {checks: "17 structural assertions passed", packet_bytes: request.size, timing_seconds_model: timings, packet_scenarios: sizes};
}
console.log(JSON.stringify(run(), null, 2));
