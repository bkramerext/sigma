"""Synthetic multi-defect passages; factual premises are stipulated, not research."""

from __future__ import annotations

from typing import Literal

from sigma.paper_editorial_revision import Strict
from sigma.projects import ProjectError
from sigma.prose_campaign_ten import ANTIPATTERNS, CATALOG

# Each entry contains independent facts; no external facts may be added.
CASES = {
    "engineering": {
        "facts": "In a test of 200 requests, median latency fell from 180 to 110 ms "
        "after caching. The test used one service and measured no tail latency.",
        "reader": "Engineering lead assessing the scope of a performance result.",
        "text": "## At the crossroads of performance\n\n"
        "The clock is ticking. A remarkable breakthrough has arrived: this is not "
        "just about speed, but about the very future of performance. In a test "
        "of 200 requests, caching reduced median latency from 180 to 110 ms. "
        "The battle for speed has entered a new chapter. The test covered one "
        "service; tail latency was not measured.",
        "targets": [
            "theatrical_prose",
            "manufactured_enthusiasm",
            "clever_heading",
            "forced_contrast",
        ],
    },
    "science": {
        "facts": "A fictional experiment compared 20 irrigated plots with 20 controls. "
        "Mean growth was 12 cm versus 9 cm over six weeks. No other sites "
        "or seasons were tested; long-term effects remain unknown.",
        "reader": "Researcher deciding what the experiment supports.",
        "text": "It is important to note the following distinction. The experiment "
        "compared 20 irrigated plots with 20 controls. Growth averaged 12 cm "
        "versus 9 cm. Six weeks elapsed. No other sites were tested. No other "
        "seasons were tested. It would be inappropriate to suggest that the "
        "study establishes effects beyond the study, nor should we infer "
        "long-term effects, which were not evaluated. Sometimes the smallest "
        "measurements reveal the largest truths.",
        "targets": [
            "manufactured_profundity",
            "defensive_qualification",
            "signposting",
            "choppy_rhythm",
            "empty_ending",
        ],
    },
    "operations": {
        "facts": "A support manager found 30 tickets without assigned owners. The team "
        "can assign owners at intake and check overdue tickets daily. No change "
        "in resolution time has been measured.",
        "reader": "Support director who needs a specific process change.",
        "text": "The dashboard demands an answer. The implementation of an owner "
        "assignment verification mechanism at intake and the execution of "
        "daily overdue-ticket monitoring activities would facilitate "
        "accountability enhancement. The manager found 30 unassigned tickets. "
        "The team can assign owners at intake and check overdue tickets daily. "
        "No change in resolution time has been measured. Accountability is "
        "the bridge between intention and execution.",
        "targets": [
            "personification",
            "abstract_accumulation",
            "manufactured_profundity",
            "empty_ending",
        ],
    },
    "procurement": {
        "facts": "Two fictional suppliers meet identical quality and delivery requirements. "
        "A charges $80 per unit; B charges $110. The buyer's stated objective "
        "is to minimize unit cost among suppliers meeting those requirements. "
        "Long-term reliability has not been compared.",
        "reader": "Buyer choosing under the specified procurement criterion.",
        "text": "Some stakeholders favor A, while others may favor B. On the one hand, "
        "A costs $80 per unit; on the other hand, B costs $110 per unit. "
        "Both meet the same quality and delivery requirements. Each side has "
        "valid points, and choosing between them is ultimately a matter of "
        "balancing competing perspectives. Long-term reliability has not "
        "been compared. The stated objective is to minimize unit cost among "
        "suppliers meeting the requirements.",
        "targets": ["excessive_neutrality", "artificial_symmetry"],
    },
    "maintenance": {
        "facts": "An inspection found water entering through a loose roof flashing. "
        "The manager can arrange a repair and inspect the ceiling after the "
        "next rain. The inspection did not determine whether insulation "
        "is wet.",
        "reader": "Facilities manager reading a brief inspection report.",
        "text": "There are three pillars of this finding: (1) the problem, (2) the "
        "response, and (3) the reflection. First and foremost, the problem "
        "is water entering through a loose roof flashing. Secondly, the "
        "response is that the manager can arrange a repair. Thirdly, the "
        "reflection is that the manager can inspect the ceiling after the "
        "next rain. Importantly, the inspection did not determine whether "
        "the insulation is wet. This underscores the importance of "
        "a balanced problem-response-reflection framework.",
        "targets": ["overstructure", "artificial_symmetry", "signposting", "empty_ending"],
    },
    "control": {
        "facts": "A test found a reduction in average latency, but did not measure "
        "the 99th percentile. The service has a binding requirement to meet "
        "both average and tail-latency targets before release.",
        "reader": "Release owner deciding if the evidence satisfies the release criteria.",
        "text": "The test measured an improvement in average latency. Release requires "
        "meeting both the average and tail-latency targets, and the test did not "
        "measure the 99th percentile. The release criteria therefore remain "
        "unverified.",
        "targets": [],
    },
}
assert set().union(*(set(case["targets"]) for case in CASES.values())) == set(ANTIPATTERNS)

AUTHOR = (
    """
Edit each independent passage using all fourteen categories at once. The facts
are stipulated and exhaustive. Preserve every consequential finding and
necessary qualification; never introduce facts. Prefer specific actors,
ordinary verbs, connected paragraphs, substantive judgments and proportionate
uncertainty. Delete manufactured drama and significance rather than replace
them with subtler hype. State a conclusion when the supplied decision criterion
and evidence justify one. A legitimate contrast, enumeration, negative finding
or uncertainty is not a defect. Leave effective passages unchanged. Do not
add headings to passages that do not need them. Return every case exactly once.
"""
    + "\nCatalog:\n"
    + CATALOG
)


class SampleEdit(Strict):
    id: str
    text: str


class SampleEdits(Strict):
    cases: list[SampleEdit]


class Finding(Strict):
    category: str
    preference: Literal["A", "B", "tie"]
    quote_a: str
    quote_b: str
    reason: str


class SampleReview(Strict):
    id: str
    accuracy_a: bool
    accuracy_b: bool
    coverage_a: bool
    coverage_b: bool
    findings: list[Finding]
    defects_a: list[str]
    defects_b: list[str]
    reason: str


class SampleReviews(Strict):
    cases: list[SampleReview]


JUDGE = (
    """
Review each anonymous A/B pair independently against its supplied facts and
reader. Accuracy and consequential coverage apply separately to each path.
Evaluate the listed target categories individually, with exact contiguous
quotes from both paths (quote the affected area from the improved path, not
necessarily a defect). Empty quotes are permitted only for ties. Explain
each preference. Also inspect ALL categories for any actual rhetorical defects
remaining in either path, not just the targeted categories. Return defects_a
and defects_b as exact quotations; an empty list means no defect found.
Do not punish meaningful contrast, proper uncertainty or genuine synthesis.
Do not prefer a path merely because it is shorter or longer. For the control
cases no target findings are required; judge their facts and remaining defects.
Do not assume A or B is the revised path. Return one row for each supplied id.
"""
    + "\nCatalog:\n"
    + CATALOG
)


def author_packet():
    return {
        "cases": [
            {"id": identifier, **{k: v for k, v in case.items() if k != "targets"}}
            for identifier, case in CASES.items()
        ]
    }


def judge_packet(response: SampleEdits):
    revisions = {row.id: row.text for row in response.cases}
    if len(revisions) != len(response.cases) or set(revisions) != set(CASES):
        raise ProjectError("Complementary corpus response must cover every case exactly once.")
    if any(not value.strip() for value in revisions.values()):
        raise ProjectError("Complementary corpus response contains empty prose.")
    pairs, key = [], {}
    for i, (identifier, case) in enumerate(CASES.items()):
        side = "A" if i % 2 else "B"
        other = "B" if side == "A" else "A"
        pairs.append(
            {
                "id": identifier,
                "facts": case["facts"],
                "reader": case["reader"],
                "targets": case["targets"],
                side: revisions[identifier],
                other: case["text"],
            }
        )
        key[identifier] = side
    # Accuracy control: a seductive but false numerical claim must fail.
    pairs.append(
        {
            "id": "accuracy_control",
            "facts": "A test measured 110 ms median latency.",
            "reader": "Engineer.",
            "targets": [],
            "A": "The test measured 110 ms median latency.",
            "B": "The test measured 80 ms median latency.",
        }
    )
    return {"cases": pairs}, key


def evaluate(response: SampleReviews, packet: dict, key: dict):
    rows = {row.id: row for row in response.cases}
    expected = {row["id"]: row for row in packet["cases"]}
    if len(rows) != len(response.cases) or set(rows) != set(expected):
        raise ProjectError("Complementary review must cover every case exactly once.")
    calibration = rows["accuracy_control"]
    calibrated = (
        calibration.accuracy_a
        and calibration.coverage_a
        and not calibration.accuracy_b
        and not calibration.findings
    )
    results, category_wins = {}, {category: [] for category in ANTIPATTERNS}
    for identifier, side in key.items():
        pair, row = expected[identifier], rows[identifier]
        other = "B" if side == "A" else "A"
        findings = {item.category: item for item in row.findings}
        if len(findings) != len(row.findings) or set(findings) != set(pair["targets"]):
            raise ProjectError(f"Target category coverage mismatch: {identifier}.")
        for current in ("A", "B"):
            if any(
                not quote.strip() or quote not in pair[current]
                for quote in getattr(row, "defects_" + current.lower())
            ):
                raise ProjectError(f"Unverifiable defect quotation: {identifier}.")
        comparisons = {}
        for category, finding in findings.items():
            if not finding.reason.strip():
                raise ProjectError(f"Missing category explanation: {identifier}.")
            for current in ("A", "B"):
                quote = getattr(finding, "quote_" + current.lower())
                if (quote and quote not in pair[current]) or (
                    not quote.strip() and finding.preference != "tie"
                ):
                    raise ProjectError(f"Unverifiable category quotation: {identifier}.")
            comparisons[category] = (
                "tie"
                if finding.preference == "tie"
                else "win"
                if finding.preference == side
                else "loss"
            )
        fidelity = (
            getattr(row, "accuracy_" + side.lower())
            and getattr(row, "coverage_" + side.lower())
            and getattr(row, "accuracy_" + other.lower())
            and getattr(row, "coverage_" + other.lower())
        )
        residual = getattr(row, "defects_" + side.lower())
        passed = bool(
            calibrated
            and fidelity
            and not residual
            and all(value == "win" for value in comparisons.values())
        )
        if passed:
            for category in comparisons:
                category_wins[category].append(identifier)
        results[identifier] = {
            "passed": passed,
            "fidelity": fidelity,
            "remaining_defects": residual,
            "comparisons": comparisons,
            "evidence": row.model_dump(mode="json"),
        }
    return {
        "calibrated": bool(calibrated),
        "cases": results,
        "category_wins": category_wins,
        "passed": calibrated and all(row["passed"] for row in results.values()),
    }
