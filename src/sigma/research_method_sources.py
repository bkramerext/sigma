"""Pre-investigation selection of readable research-method references.

References are selected exclusively from the unified Project Types catalog and
its ancestry, with a shared common-reference list. A separate legacy table only
annotates known sources with short, independently authored method notes. Unknown
user-provided URLs remain unverified; no external content is invented.

Every inherited reference is retained. Three is advisory, not a cap. Reference
snapshots are frozen for each session; changed type configuration applies only
to future sessions.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterable, Mapping
from typing import Any

# Advisory only: do not truncate inherited or user-specified references.
RECOMMENDED_SOURCE_COUNT = 3
# Keep a long list of broken sites from extending pre-session preparation indefinitely.
MAX_REFERENCE_SNAPSHOT_SECONDS = 15.0
# IDs and notes have been individually source-checked against readable HTML.
# "notes" are concise method implications written by the SIGMA coordinator.
CATALOG: tuple[dict[str, str], ...] = (
    {
        "id": "nasem-scientific-methods",
        "tier": "general",
        "title": "NASEM — Scientific Methods and Knowledge, chapter 2",
        "url": "https://www.nationalacademies.org/read/25303/chapter/5",
        "notes": "Specify the question, explicit assumptions, observation and inference standard. Distinguish discovery from independent confirmation; state uncertainty and corrections. Reproducible calculation is not independent replication.",
    },
    {
        "id": "tao-solving-mathematical-problems",
        "tier": "discipline",
        "mode": "mathematical",
        "title": "Terence Tao — Solving Mathematical Problems",
        "url": "https://terrytao.wordpress.com/career-advice/solving-mathematical-problems/",
        "notes": "Explore meaningful special cases and modified assumptions, then seek a proof with explicit hypotheses. Partial progress is useful; understanding the mechanism matters beyond obtaining a candidate answer.",
    },
    {
        "id": "nasem-physical-models",
        "tier": "discipline",
        "mode": "physics",
        "title": "NASEM — Assessing Reliability of Complex Models, Summary",
        "url": "https://www.nationalacademies.org/read/13395/chapter/2",
        "notes": "Identify physical quantity of interest; separate numerical verification, model-to-observation validation and uncertainty quantification. A mathematically consistent model does not itself demonstrate physical reality.",
    },
    {
        "id": "nc3rs-experimental-design",
        "tier": "discipline",
        "mode": "biology",
        "title": "NC3Rs — Experimental Design",
        "url": "https://eda.nc3rs.org.uk/experimental-design",
        "notes": "For proposed biological experiments identify intervention, independent and nuisance variables, experimental unit, allocation, controls, masking and outcome measurement. Do not turn proposed tests into performed results.",
    },
    {
        "id": "acm-software-research",
        "tier": "discipline",
        "mode": "computer_science",
        "title": "ACM SIGSOFT — Empirical Standards",
        "url": "https://www2.sigsoft.org/EmpiricalStandards/docs/standards",
        "notes": "Match method to engineering question; distinguish conceptual design, mathematical assertion and actual tested implementation. Define evaluated task and evidence collection, limitations and appropriate comparators.",
    },
    {
        "id": "nasa-systems-handbook",
        "tier": "discipline",
        "mode": "engineering",
        "title": "NASA Systems Engineering Handbook — 6.8 Decision Analysis",
        "url": "https://www.nasa.gov/reference/6-8-decision-analysis/",
        "notes": "Compare feasible alternatives against a common requirement and measurable acceptance criterion. Separate proposed design, analytical bound, implementation feasibility, risks and residual uncertainty.",
    },
    {
        "id": "nist-experimental-selection",
        "tier": "discipline",
        "mode": "economics",
        "title": "NIST/SEMATECH — Selecting an Experimental Design",
        "url": "https://www.itl.nist.gov/div898/handbook/pri/section3/pri33.htm",
        "notes": "Choose a comparative, screening or response-surface design according to the actual inference objective. State denominators, important factors and uncertainty before interpreting effects.",
    },
    {
        "id": "stanford-abduction",
        "tier": "discipline",
        "mode": "default",
        "title": "Stanford Encyclopedia — Abduction",
        "url": "https://plato.stanford.edu/entries/abduction/",
        "notes": "Inference to the best available explanation is not deductive proof. Develop serious alternatives and specify what observation would discriminate them.",
    },
    {
        "id": "applied-combinatorics",
        "tier": "branch",
        "branch": "combinatorics",
        "mode": "mathematical",
        "title": "Oscar Levin — Generating Functions (open HTML textbook)",
        "url": "https://discrete.openmathbooks.org/dmoi4/sec_addtops-genfun.html",
        "notes": "For finite counting use a bijection, generating function or recurrence only when its interpretation is derived. Verify initial conditions, weighted identities and exact finite cases; distinguish computationally fitted identities from global proof.",
    },
    {
        "id": "tong-einstein-equations",
        "tier": "branch",
        "branch": "relativity",
        "mode": "physics",
        "title": "David Tong — General Relativity, §4 Einstein Equations",
        "url": "https://davidtong.org/teaching/general-relativity/grhtml/S4.html",
        "notes": "In a spacetime metric project distinguish a prescribed geometry from a stress-energy source satisfying field equations. Track signature, coordinate choices, causal structure, conservation, and assumptions behind physical matter interpretations.",
    },
    {
        "id": "nc3rs-experimental-unit",
        "tier": "branch",
        "branch": "animal-regeneration",
        "mode": "biology",
        "title": "NC3Rs — Experimental Unit",
        "url": "https://eda.nc3rs.org.uk/experimental-design-unit",
        "notes": "In animal regeneration work define whether the independent unit is an animal, tissue or pooled sample, and check pairing and repeated measures. Distinguish wound-age from time-after-intervention and assay timing.",
    },
    {
        "id": "acm-engineering-method",
        "tier": "branch",
        "branch": "ai-reliability",
        "mode": "computer_science",
        "title": "ACM SIGSOFT — Engineering Research",
        "url": "https://www2.sigsoft.org/EmpiricalStandards/docs/standards",
        "notes": "For AI-agent reliability specify external ground-truth oracle, fault and retry model, observation horizon and task sampling. A proposed reliability test is not an executed benchmark; acceptance by an evaluator is not necessarily correctness.",
    },
    {
        "id": "nasa-federation-decisions",
        "tier": "branch",
        "branch": "federation",
        "mode": "computer_science",
        "title": "NASA — 6.8 Decision Analysis",
        "url": "https://www.nasa.gov/reference/6-8-decision-analysis/",
        "notes": "When designing federated computing systems compare feasible local, gateway, approved external and federation alternatives against common authorized tasks. Apply cost-benefit, sensitivity, constraints, and decision thresholds; report unknown source policies and implementation limits.",
    },
    {
        "id": "nist-comparative-design",
        "tier": "branch",
        "branch": "federation",
        "mode": "engineering",
        "title": "NIST/SEMATECH — Comparative Design",
        "url": "https://www.itl.nist.gov/div898/handbook/pri/section3/pri33.htm",
        "notes": "For federation or system routing compare plausible authorized alternatives on the same parent-task success and cost unit. Include failure/partition assumptions, subgroup fairness, and an explicit result that would reverse the decision.",
    },
)


# Source information below enriches *known* URLs, but never chooses references.
# Selection comes exclusively from the unified Project Types data model.
BY_URL = {row["url"]: row for row in reversed(CATALOG)}  # first catalog ID wins
BY_URL[
    "https://github.com/acmsigsoft/EmpiricalStandards/blob/master/docs/standards/EngineeringResearch.md"
] = {
    "id": "acm-engineering-method",
    "title": "ACM SIGSOFT — Engineering Research",
    "notes": "For software engineering distinguish conceptual designs, analytical results, tested implementations, and independently measured outcomes. Check the task, correctness oracle, and limitations.",
}
BY_URL["https://writing.wisc.edu/handbook/academicwriting/closereading/"] = {
    "id": "uw-madison-literary-close-reading",
    "title": "UW–Madison — A Short Guide to Close Reading for Literary Analysis",
    "notes": "Analyze diction, imagery, form, narrative voice and competing interpretations in identifiable passages; distinguish textual observations from assumptions about authorial intention.",
}
BY_URL["https://writingcenter.tamu.edu/guides/resources/lit-reviews.html"] = {
    "id": "tamu-critical-literature-synthesis",
    "title": "Texas A&M University Writing Center — Literature Reviews",
    "notes": "Compare and critically appraise relevant studies and arguments by shared themes or contested claims, rather than listing summaries. Trace source positions and evidentiary limits.",
}
CATALOG_VERSION = "project-type-methods-v1"


def _canonical_url(url: str) -> str:
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url)
    host = (parts.hostname or "").casefold()
    if parts.port and (parts.scheme.lower(), parts.port) not in {("https", 443), ("http", 80)}:
        host += f":{parts.port}"
    return urlunsplit((parts.scheme.lower(), host, parts.path or "/", parts.query, ""))


def _effective_sources(project_type_id: str) -> tuple[list[dict[str, Any]], str | None]:
    """Collect common + root-to-leaf Project Types references without truncation.

    Missing parents/cycles are bounded. Custom types are allowed; no keyword
    classifier can override an explicitly persisted project type.
    """
    from sigma.project_types import (
        builtin_custom_references,
        builtin_types,
        common_research_references,
        custom_types,
        get_type,
    )

    definitions = {t.id: t for t in [*builtin_types(), *custom_types()]}
    builtins_additions = builtin_custom_references()
    chain = []
    visited: set[str] = set()
    cursor: str | None = project_type_id
    while cursor and cursor not in visited:
        visited.add(cursor)
        item = definitions.get(cursor)
        if item is None:
            break
        chain.append(item)
        cursor = item.based_on
    chain.reverse()
    # A per-type switch may disable an inherited reference. The effective
    # type controls the complete set; provenance below still labels ancestry.
    effective = get_type(project_type_id)
    enabled_urls = (
        {ref["url"] for ref in effective.research_standards_references}
        if effective is not None
        else None
    )

    seen: set[str] = set()
    sources: list[dict[str, Any]] = []

    def add(
        reference: Mapping[str, str] | str,
        tier: str,
        owner_id: str,
        owner_name: str,
    ) -> None:
        """Keep named reference records from the Project Types model intact."""
        url = reference if isinstance(reference, str) else reference["url"]
        configured_name = None if isinstance(reference, str) else reference.get("name")
        canonical = _canonical_url(url)
        if canonical in seen:
            return
        seen.add(canonical)
        known = BY_URL.get(url) or BY_URL.get(canonical)
        from urllib.parse import urlsplit

        title = (
            configured_name
            or (known["title"] if known else None)
            or f"{owner_name} — {urlsplit(canonical).hostname or 'Research method'}"
        )
        notes = (
            known["notes"]
            if known
            else (
                "Project-type reference provided by the user or catalog; its contents "
                "have not been independently inspected here. Consult the reference "
                "before attributing a prescribed method to it, and state uncertainty."
            )
        )
        row: dict[str, Any] = {
            "id": known["id"]
            if known
            else "project-type-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16],
            "tier": tier,
            "title": title,
            "url": canonical,
            "notes": notes,
            "project_type_id": owner_id,
        }
        if tier == "branch":
            row["branch"] = owner_id
        sources.append(row)

    for reference in common_research_references():
        add(reference, "general", "common", "Common scientific methods")
    for index, item in enumerate(chain):
        tier = "discipline" if index == 0 else "branch"
        project_type_refs = [
            *item.research_standards_references,
            *builtins_additions.get(item.id, {}).get("research_standards_references", []),
        ]
        for reference in project_type_refs:
            if enabled_urls is not None and reference["url"] not in enabled_urls:
                continue
            add(reference, tier, item.id, item.name)
    return sources, (chain[-1].id if len(chain) > 1 else None)


def select_method_sources(
    mode: str,
    title: str,
    problem: str,
    strategies: Iterable[str],
    prior_sessions: Iterable[Mapping[str, Any]] = (),
    *,
    fetch_content: bool = False,
) -> dict[str, Any]:
    """Freeze the complete inherited reference set at session creation.

    The legacy signature is retained for callers; title/problem/strategies do
    *not* guess a methodology branch. A changed project-type reference set is
    applied on the next session, never retroactively to saved sessions.
    """
    relevance_text = " ".join([title, problem, *list(strategies)])[:16000]
    if not isinstance(mode, str):
        mode = "default"
    sources, branch = _effective_sources(mode)
    selection_key = hashlib.sha256(
        json.dumps(
            [
                {"url": row["url"], "tier": row["tier"], "type": row["project_type_id"]}
                for row in sources
            ],
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    old_sessions = sorted(
        (item for item in prior_sessions if isinstance(item, Mapping)),
        key=lambda item: (str(item.get("created_at") or ""), str(item.get("id") or "")),
        reverse=True,
    )
    status = "selected" if sources else "unavailable"
    source_session_id = None
    for previous in old_sessions:
        old = previous.get("research_method_sources")
        if not isinstance(old, Mapping) or old.get("selection_key") != selection_key:
            continue
        old_sources = old.get("sources")
        if not isinstance(old_sources, list) or len(old_sources) != len(sources):
            continue
        if not all(
            isinstance(row, dict)
            and row.get("url") == current["url"]
            and isinstance(row.get("notes"), str)
            and isinstance(row.get("title"), str)
            for row, current in zip(old_sources, sources)
        ):
            continue
        # Preserve previously supplied exact descriptions when URLs/ancestry
        # remain unchanged; annotations can be edited without mutating history.
        sources = [dict(row) for row in old_sources]
        status = "reused"
        source_session_id = str(previous.get("id") or "")
        break
    # The live research path explicitly opts in. Unit tests, previews and
    # metadata-only callers never perform surprise outbound network requests.
    # A successfully frozen prior snapshot is reused byte-for-byte; failures are
    # retried on a future session, without ever inventing missing source text.
    if fetch_content:
        from sigma.research_reference_content import freeze_reference_content

        started = time.monotonic()
        for row in sources:
            previous_retrieval = row.get("retrieval")
            if (
                isinstance(previous_retrieval, dict)
                and previous_retrieval.get("status") == "retrieved"
                and previous_retrieval.get("requested_url", row["url"]) == row["url"]
                and isinstance(previous_retrieval.get("excerpt"), str)
                and previous_retrieval["excerpt"].strip()
                and isinstance(previous_retrieval.get("excerpt_sha256"), str)
                and hashlib.sha256(previous_retrieval["excerpt"].encode("utf-8")).hexdigest()
                == previous_retrieval["excerpt_sha256"]
                and isinstance(previous_retrieval.get("content_sha256"), str)
                and len(previous_retrieval["content_sha256"]) == 64
                and all(
                    c in "0123456789abcdef" for c in previous_retrieval["content_sha256"].lower()
                )
            ):
                continue
            if time.monotonic() - started >= MAX_REFERENCE_SNAPSHOT_SECONDS:
                # The full configured source list is still frozen, but the
                # unattempted tail is explicitly uninspected, not silently
                # dropped or promoted to methodological evidence.
                row["retrieval"] = {
                    "status": "unavailable",
                    "url": row["url"],
                    "requested_url": row["url"],
                    "retrieved_at": None,
                    "content_sha256": None,
                    "excerpt_sha256": None,
                    "excerpt": None,
                    "reason": "reference_snapshot_time_budget_exhausted",
                }
                continue
            row["retrieval"] = freeze_reference_content(row["url"])
    # Keep every configured reference and frozen retrieval. For new snapshots
    # only, rank eligible methodological excerpts without changing old sessions.
    if fetch_content and any(
        isinstance(row.get("retrieval"), dict) and "extraction_quality" in row["retrieval"]
        for row in sources
    ):
        from sigma.research_source_quality import rank_method_sources

        rank_method_sources(sources, relevance_text)
    ranked = any("method_candidate" in row for row in sources)
    advisory = None
    if len(sources) > RECOMMENDED_SOURCE_COUNT:
        selection_note = (
            "only relevant eligible excerpts are selected"
            if ranked
            else "all selected references will still be supplied"
        )
        advisory = (
            f"{len(sources)} research-method references are configured. Three or fewer "
            f"is recommended for focus; {selection_note}."
        )
    return {
        "version": CATALOG_VERSION,
        "status": status,
        "mode": mode,
        "branch": branch,
        "sources": sources,
        "retrieval_summary": (
            {
                "retrieved": sum(
                    1
                    for row in sources
                    if isinstance(row.get("retrieval"), dict)
                    and row["retrieval"].get("status") == "retrieved"
                ),
                "unavailable": sum(
                    1
                    for row in sources
                    if isinstance(row.get("retrieval"), dict)
                    and row["retrieval"].get("status") != "retrieved"
                ),
            }
            if fetch_content
            else None
        ),
        "source_session_id": source_session_id,
        "selection_key": selection_key,
        "advisory": advisory,
        "selection_reason": (
            "Resolved common and inherited Project Types research references; "
            "all references are retained, with three as a nonbinding recommendation."
            if not ranked
            else "Configured references retained; relevant eligible excerpts selected, at most three."
        ),
    }


def retrieval_readiness_errors(selection: Mapping[str, Any]) -> list[str]:
    """Reject malformed or forged retrieval snapshots, not unreachable URLs.

    An unavailable link is a documented methodological limitation, never
    inspected evidence and never a reason to cancel a research session.
    Retrieved content must still pass exact frozen excerpt integrity checks.
    """
    rows = selection.get("sources")
    if not isinstance(rows, list):
        return ["Research-method sources must be a list."]
    if not rows:
        return []
    errors: list[str] = []
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, Mapping):
            errors.append(f"Reference {index}: invalid source record.")
            continue
        title = str(row.get("title") or row.get("url") or f"Reference {index}")[:100]
        retrieval = row.get("retrieval")
        if not isinstance(retrieval, Mapping):
            errors.append(f"{title}: no frozen retrieval result.")
            continue
        # Redirect targets may differ from the configured URL. For new frozen
        # snapshots the explicit request identity must still match exactly.
        requested = retrieval.get("requested_url")
        if requested is not None and requested != row.get("url"):
            errors.append(f"{title}: frozen retrieval source URL mismatch.")
            continue
        status = retrieval.get("status")
        if status == "unavailable":
            # HTTP 403/404, too-large payloads, timeouts, unsupported media,
            # invalid/private URLs and other fetch failures remain frozen as
            # uninspected pointers. Never promote them to source evidence.
            continue
        if status != "retrieved":
            errors.append(f"{title}: invalid frozen retrieval status.")
            continue
        excerpt = retrieval.get("excerpt")
        digest = retrieval.get("excerpt_sha256")
        if (
            not isinstance(excerpt, str)
            or not excerpt.strip()
            or not isinstance(digest, str)
            or hashlib.sha256(excerpt.encode("utf-8")).hexdigest() != digest
        ):
            errors.append(f"{title}: missing or invalid excerpt SHA-256.")
            continue
        content_digest = retrieval.get("content_sha256")
        if (
            not isinstance(content_digest, str)
            or len(content_digest) != 64
            or any(char not in "0123456789abcdef" for char in content_digest.lower())
        ):
            errors.append(f"{title}: missing or invalid source-content SHA-256.")
    return errors


def methodology_digest(selection: Mapping[str, Any]) -> str:
    payload = json.dumps(selection.get("sources", []), sort_keys=True, ensure_ascii=False).encode(
        "utf-8"
    )
    return hashlib.sha256(payload).hexdigest()
