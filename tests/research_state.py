"""Current understanding: real saved archives and explicit synthetic schema cases.

Synthetic records test disposition semantics only; they are not research results.
"""

import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from sigma.api import app
from sigma.projects import ProjectError, initialize_project
from sigma.research_continuity import session_synthesis
from sigma.research_sessions import _obligation_identity, _save, _select_peer_artifacts
from sigma.research_state import build_current_understanding, current_understanding

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = (
    ROOT
    / "docs/evaluations/fixtures/t17-8-answer-free/live-session-91e96112-27ce-412e-841f-5cbf67cbba75.json"
)


def synthetic_artifact(
    identifier, sequence, *, strategy="strategy", text="Synthetic local finding", obligations=None
):
    return {
        "id": identifier,
        "project_id": "project",
        "session_id": "session",
        "strategy_id": strategy,
        "strategy_title": "Synthetic schema fixture",
        "sequence": sequence,
        "claim_or_question": text,
        "method": "Synthetic representation only",
        "assumptions": [],
        "evidence_status": "SYNTHETIC schema test; no live research",
        "objective_review": {
            "status": "partial",
            "claim": text,
            "verification_status": "incomplete",
            "assumptions": [],
        },
        "open_obligations": obligations or [],
        "skeptic_output": {},
    }


def synthetic_session(artifacts):
    return {
        "id": "session",
        "project_id": "project",
        "strategy_id": "strategy",
        "session_number": 1,
        "status": "ended",
        "artifacts": artifacts,
    }


def test_historical_archives():
    raw = ARCHIVE.read_bytes()
    data = json.loads(raw)
    before = deepcopy(data)
    result = build_current_understanding(data["project"]["id"], data["research_sessions"])
    assert len(result["findings"]) == 2
    assert len(result["current_finding_ids"]) == 1
    final = next(f for f in result["findings"] if f["id"] == result["current_finding_ids"][0])
    assert "1+n(n+1)/2" in final["text"] and "y=kx+k²" in final["text"]
    assert final["verification"] == "Convincing but unverified"
    assert result["project_status"] == "not_determined"
    # The original archive actually contains source-linked obligation reviews.
    # Report those as model-reported resolutions, never independent proof.
    assert result["obligations"] and not result["next_investigations"]
    assert all(not item["actionable"] for item in result["obligations"])
    resolved = [item for item in result["obligations"] if item["status"] == "resolved_reported"]
    assert len(resolved) == 4
    assert all(item["dispositions"][-1]["valid"] for item in resolved)
    assert any(
        item["status"] == "historical_unreconciled" and "Finish and state" in item["text"]
        for item in result["obligations"]
    )
    # Synthetic schema-absence variant tests narrative-only claims of resolution;
    # it must not be confused with the unaltered provider archive above.
    narrative_only = deepcopy(data["research_sessions"])
    narrative_only[0]["artifacts"][-1]["skeptic_output"]["obligation_reviews"] = []
    narrative = build_current_understanding(data["project"]["id"], narrative_only)
    noticed = [item for item in narrative["obligations"] if item["narrative_resolution_sources"]]
    assert noticed and all(
        item["status"] == "historical_unreconciled" and not item["actionable"] for item in noticed
    )
    assert data == before and ARCHIVE.read_bytes() == raw

    source = ROOT / "samples/nonconsecutive-subset-sums/sample-evidence.json"
    fixture_raw = source.read_bytes()
    fixture = json.loads(fixture_raw)
    # The canonical evidence uses a substitution token for the owning sample ID.
    records = json.loads(
        json.dumps(fixture["research_sessions"]).replace(
            "$SIGMA_SAMPLE_PROJECT_ID", "subset-project"
        )
    )
    result = build_current_understanding("subset-project", records)
    assert len(result["findings"]) == 5
    refutation = next(
        item for item in result["changes"] if item["kind"] == "local_refutation_reported"
    )
    assert "original problem remains open" in refutation["text"]
    assert "local claim only" in refutation["caution"]
    # The correction is a later saved finding, not an inferred retraction of the
    # earlier (correct-formula/wrong-explanation) artifact.
    correction = next(item for item in result["findings"] if "exponent explanation" in item["text"])
    assert correction["status"] == "partial_reported"
    assert any("gap-removal" in f["investigated_claim"] for f in result["findings"])
    assert not any(item["kind"] in {"supersedes", "refutes"} for item in result["changes"])
    assert result["next_investigations"]
    assert any(
        "asymptotic" in item["question"] or "limiting" in item["question"]
        for item in result["next_investigations"]
    )
    assert all("fixture" in f["evidence_kind"].casefold() for f in result["findings"])
    assert source.read_bytes() == fixture_raw
    assert result == build_current_understanding("subset-project", list(reversed(records)))


def test_explicit_dispositions_and_no_semantic_matching():
    text = "Prove the boundary case."
    first = synthetic_artifact("first", 1, obligations=[text])
    second = synthetic_artifact("second", 2, text="A later exact calculation is saved.")
    obligation_id = _obligation_identity(
        text, project_id="project", strategy_id="strategy", assumptions=[]
    )
    second["skeptic_output"]["obligation_reviews"] = [
        {
            "obligation_id": obligation_id,
            "status": "addressed",
            "basis_artifact_ids": ["second"],
            "rationale": "Synthetic explicit source-linked disposition.",
        }
    ]
    record = synthetic_session([first, second])
    before = deepcopy(record)
    result = build_current_understanding("project", [record])
    item = result["obligations"][0]
    assert item["id"] == obligation_id and item["status"] == "resolved_reported"
    assert (
        item["dispositions"][0]["valid"]
        and item["dispositions"][0]["basis"][0]["artifact_id"] == "second"
    )
    assert record == before
    third = synthetic_artifact("third", 3, obligations=[text])
    reopened = build_current_understanding("project", [synthetic_session([first, second, third])])
    assert reopened["obligations"][0]["status"] == "open_reported"
    assert reopened["obligations"][0]["actionable"]
    assert not reopened["obligations"][0]["dispositions"][0]["applied"]
    # Similar wording without an exact ID cannot close the original obligation.
    invalid = deepcopy(second)
    invalid["skeptic_output"]["obligation_reviews"][0]["obligation_id"] = "unrelated-id"
    assert (
        build_current_understanding("project", [synthetic_session([first, invalid])])[
            "obligations"
        ][0]["status"]
        == "historical_unreconciled"
    )
    for broken_basis in (["foreign-artifact"], [], ["future-artifact"]):
        invalid = deepcopy(second)
        invalid["skeptic_output"]["obligation_reviews"][0]["basis_artifact_ids"] = broken_basis
        candidate = build_current_understanding(
            "project",
            [synthetic_session([first, invalid, synthetic_artifact("future-artifact", 3)])],
        )
        assert candidate["obligations"][0]["status"] != "resolved_reported"
        assert not candidate["obligations"][0]["dispositions"][0]["valid"]
        assert any("could not be linked" in note for note in candidate["limitations"])
    # Exact same note under a different branch must retain its distinct scope.
    other = synthetic_artifact("other", 3, strategy="other-strategy", obligations=[text])
    scoped = build_current_understanding("project", [synthetic_session([first, second, other])])
    assert len(scoped["obligations"]) == 2 and len({o["id"] for o in scoped["obligations"]}) == 2
    assert (
        next(o for o in scoped["obligations"] if o["strategy_id"] == "other-strategy")["status"]
        == "open_reported"
    )


def test_relations_are_explicit_and_bounded_to_sources():
    first = synthetic_artifact("upper", 1, strategy="bound", text="An upper bound is 1+n(n+1)/2.")
    second = synthetic_artifact(
        "construction",
        2,
        strategy="construction",
        text="The parabolic line family attains the bound.",
    )
    unrelated = synthetic_artifact(
        "other", 3, strategy="unrelated", text="A finite sequence has five terms."
    )
    record = synthetic_session([first, second, unrelated])
    result = build_current_understanding("project", [record])
    assert len(result["current_finding_ids"]) == 3
    assert not result["changes"]
    assert all(not f["related_by"] for f in result["findings"])
    assert all(f["status"] == "partial_reported" for f in result["findings"])
    # A deliberately stored synthetic assessment, not a prose-inequality heuristic.
    unrelated["finding_relations"] = [
        {
            "source_session_id": "session",
            "source_artifact_id": "upper",
            "relation": "refutes",
            "basis_artifact_ids": ["other"],
            "rationale": "Synthetic relation test only, not a mathematical assertion.",
        }
    ]
    explicit = build_current_understanding("project", [record])
    assert explicit["findings"][0]["status"] == "refuted_reported"
    assert explicit["changes"][0]["kind"] == "refutes"
    earlier = explicit["changes"][0]["earlier"]
    assert earlier is not None and earlier["artifact_id"] == "upper"
    assert "not independent verification" in explicit["changes"][0]["caution"]
    unrelated["finding_relations"][0]["source_session_id"] = "foreign-session"
    assert (
        build_current_understanding("project", [record])["findings"][0]["status"]
        == "partial_reported"
    )
    duplicate = build_current_understanding(
        "project", [synthetic_session([first, deepcopy(first)])]
    )
    assert not duplicate["findings"] and any(
        "excluded" in note for note in duplicate["limitations"]
    )
    # Peer-handoff retraction must not be interpreted as retracting a whole finding.
    unrelated.pop("finding_relations")
    unrelated["skeptic_output"]["retracted_cross_strategy_source_artifact_ids"] = ["upper"]
    assert (
        build_current_understanding("project", [record])["findings"][0]["status"]
        == "partial_reported"
    )


def test_read_only_path_isolation_and_empty_failed():
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        view = initialize_project(root / "empty.sigma", "Empty", "A bounded question")
        before_files = sorted(str(p.relative_to(root)) for p in root.rglob("*"))
        state = current_understanding(view.path)
        assert not state["findings"] and not state["next_investigations"]
        assert sorted(str(p.relative_to(root)) for p in root.rglob("*")) == before_files
        bad_history = Path(view.path) / "research-sessions"
        bad_history.write_text("not a directory")
        try:
            current_understanding(view.path)
        except ProjectError as exc:
            assert "not a directory" in str(exc)
        else:
            raise AssertionError("Malformed history storage must not appear empty")
        assert bad_history.read_text() == "not a directory"
        bad_history.unlink()
        session_id = str(uuid4())
        record = {
            "id": session_id,
            "project_id": view.project.id,
            "project_path": view.path,
            "status": "running",
            "session_number": 1,
            "artifacts": [],
        }
        _save(view.path, record)
        foreign_id = str(uuid4())
        _save(
            view.path,
            {
                **record,
                "id": foreign_id,
                "project_id": "foreign",
                "project_path": "/unrelated/project",
            },
        )
        before = {p: p.read_bytes() for p in Path(view.path).rglob("*") if p.is_file()}
        with (
            patch(
                "sigma.research_sessions._recover",
                side_effect=AssertionError("Recovery is not a read"),
            ),
            patch("httpx.AsyncClient.send", side_effect=AssertionError("No external requests")),
        ):
            state = current_understanding(view.path)
            with TestClient(app) as client:
                response = client.get(
                    "/api/projects/current-understanding", params={"path": view.path}
                )
                assert response.status_code == 200
                assert response.json() == state
        assert state["session_count"] == 1 and state["failures"][0]["status"] == "running"
        assert any("excluded" in note for note in state["limitations"])
        assert not state["findings"]
        assert all(p.read_bytes() == content for p, content in before.items())
        assert (
            json.loads((Path(view.path) / "research-sessions" / f"{session_id}.json").read_text())[
                "status"
            ]
            == "running"
        )
        failed = build_current_understanding(
            "project",
            [{"id": "failed", "project_id": "project", "status": "failed", "artifacts": []}],
        )
        assert not failed["findings"] and failed["failures"][0]["status"] == "failed"
        assert (
            build_current_understanding(
                "project", [{"id": "foreign", "project_id": "elsewhere", "artifacts": []}]
            )["session_count"]
            == 0
        )


def test_wave2_recorded_continuity_and_foundations():
    original = synthetic_artifact("a", 1, text="A local claim", obligations=["Open proof gap"])
    original["assumptions"] = ["Definition: x lies in the closed interval."]
    original["reasoning_steps"] = [
        {"number": 1, "title": "Definition", "argument": "Use the closed interval."}
    ]
    original["strategy_review"] = {"assessment": "productive", "rationale": "Local result only."}
    repeated = deepcopy(original)
    repeated.update(id="b", sequence=2)
    refined = deepcopy(repeated)
    refined.update(id="c", sequence=3)
    refined["reasoning_steps"].append(
        {"number": 2, "title": "Consequence", "argument": "A second recorded step."}
    )
    corrected = deepcopy(refined)
    corrected.update(id="d", sequence=4)
    corrected["reasoning_steps"][0]["argument"] = "Use the half-open interval instead."
    corrected["assumptions"] = ["Definition: x lies in the half-open interval."]
    corrected["finding_relations"] = [
        {
            "source_session_id": "session",
            "source_artifact_id": "c",
            "relation": "supersedes",
            "basis_artifact_ids": ["d"],
            "rationale": "Synthetic correction of the earlier definition.",
        }
    ]
    new_claim = deepcopy(corrected)
    new_claim.update(id="e", sequence=5, claim_or_question="A different local claim")
    new_claim["objective_review"]["claim"] = "A different local claim"
    new_claim.pop("finding_relations")
    uncertain = deepcopy(new_claim)
    uncertain.update(id="f", sequence=6)
    uncertain["method"] = "Different method; relationship to previous reasoning unknown."
    record = synthetic_session([original, repeated, refined, corrected, new_claim, uncertain])
    before = deepcopy(record)
    state = build_current_understanding("project", [record])
    continuity = state["continuity"]
    assert [row["kind"] for row in continuity["changes"]] == [
        "first_recorded",
        "repetition",
        "refinement_recorded",
        "correction_reported",
        "new_claim_recorded",
        "changed_unclassified",
    ]
    assert continuity["changes"][1]["earlier"]["artifact_id"] == "a"
    assert continuity["changes"][3]["earlier"]["artifact_id"] == "c"
    synthesis = session_synthesis(record, record["artifacts"])
    assert synthesis["change_counts"]["correction_reported"] == 1
    assert synthesis == session_synthesis(record, list(reversed(record["artifacts"])))
    assert continuity["objective_progress"][0]["state"] == "local_contribution_reported"
    versions = [
        row
        for row in continuity["foundational_versions"]
        if row["kind"] == "argument_step" and row["label"] == "Definition"
    ]
    assert len(versions) == 2
    assert versions[0]["version_id"] != versions[1]["version_id"]
    assert versions[0]["first_source"]["record_path"] == "artifacts/a/reasoning_steps/0/argument"
    assert versions[0]["occurrences"] == 3
    assert versions[1]["previous_recorded_slot_version"] == versions[0]["version_id"]
    assert continuity["compact_understanding"]["established_findings"] == []
    disputed = continuity["compact_understanding"]["groups"]["disputed_or_retracted"]["items"]
    assert any(row["source"]["artifact_id"] == "c" for row in disputed)
    assert record == before
    assert build_current_understanding("project", [record]) == state
    # Identical original text across sessions has stable content identity; new
    # project/session identities are not inferred from matching contents.
    later = deepcopy(original)
    later.update(id="later", session_id="session-two", sequence=1)
    later_record = {
        **synthetic_session([later]),
        "id": "session-two",
        "session_number": 2,
    }
    across = build_current_understanding("project", [later_record, record])
    assert across["continuity"]["changes"][-1]["kind"] == "repetition"
    stable = next(
        row
        for row in across["continuity"]["foundational_versions"]
        if row["version_id"] == versions[0]["version_id"]
    )
    assert stable["latest_source"]["session_id"] == "session-two"
    assert stable["occurrences"] == 4
    assert stable["current_recorded_slot_version"] is True
    assert stable["latest_slot_transition_from"] == versions[1]["version_id"]
    # Ambiguous session identity cannot establish two competing originals.
    assert not build_current_understanding("project", [record, deepcopy(record)])["findings"]


def test_wave2_advisory_scope_blockers_coverage_and_peer_relations():
    first = synthetic_artifact("a", 1, strategy="one", text="A shared topic")
    second = synthetic_artifact("b", 2, strategy="two", text="A shared topic")
    third = synthetic_artifact("c", 3, strategy="three", text="A complementary approach")
    fourth = synthetic_artifact("d", 4, strategy="two", text="A later qualification")
    fifth = synthetic_artifact("e", 5, strategy="one", text="A local breakthrough")
    second["skeptic_output"]["cross_strategy_relations"] = [
        {
            "strategy_id": "one",
            "artifact_id": "a",
            "relation": "overlaps",
            "rationale": "Same scoped premise.",
        },
        {
            "strategy_id": "three",
            "artifact_id": "c",
            "relation": "complements",
            "rationale": "Future record is not available.",
        },
    ]
    third["skeptic_output"]["cross_strategy_relations"] = [
        {
            "strategy_id": "one",
            "artifact_id": "a",
            "relation": "complements",
            "rationale": "Different method supplies a missing bound.",
        },
        {
            "strategy_id": "two",
            "artifact_id": ["malformed"],
            "relation": "overlaps",
            "rationale": "Invalid pointer.",
        },
    ]
    fourth["skeptic_output"]["retracted_cross_strategy_source_artifact_ids"] = ["b"]
    fourth["skeptic_output"]["objective_retracted"] = True
    fifth["strategy_review"] = {
        "assessment": "productive",
        "rationale": "Unexpected useful local theorem.",
    }
    fifth["objective_review"]["blocking_reasons"] = [
        "critical_reasoning_incomplete",
        "historical_obligation_context_omitted",
        "unknown_code",
    ]
    fifth["skeptic_output"]["scientific_evidence_review"] = {
        "objective_requirements": ["Establish the bound"],
        "sufficiency": "insufficient",
        "rationale": "A reported partial assessment, not a solved outcome.",
        "basis_artifact_ids": ["a"],
    }
    fifth["open_obligations"] = ["Prove the remaining implication"]
    record = synthetic_session([first, second, third, fourth, fifth])
    record.update(
        status="paused",
        desired_outcomes="Establish the bound\nExplain the construction",
        strategy_runs=[
            {
                "strategy_id": "three",
                "status": "paused",
                "termination_reason_code": "context_limit",
                "reason": "Mandatory source not available.",
            },
            {
                "strategy_id": "two",
                "status": "failed",
                "termination_reason_code": "provider_or_strategy_failure",
            },
        ],
        supplied_evidence_compilation={"sources": [{"id": "source-a", "status": "failed"}]},
    )
    before = deepcopy(record)
    view = build_current_understanding("project", [record])
    continuity = view["continuity"]
    relationships = continuity["peer_relationships"]
    assert len(relationships) == 2
    overlap = next(row for row in relationships if row["relation"] == "overlaps")
    assert overlap["withdrawn_by"]["artifact_id"] == "d"
    assert overlap["target"]["artifact_id"] == "a"
    complement = next(row for row in relationships if row["relation"] == "complements")
    assert complement["withdrawn_by"] is None
    assert len(view["findings"]) == 5
    assert any(row["status"] == "objective_retraction_reported" for row in view["findings"])
    kinds = {row["kind"] for row in continuity["blockers"]}
    assert {
        "execution_prerequisite_unavailable",
        "source_prerequisite_unavailable",
        "intellectual_gap_reported",
        "information_access_gap",
        "unclassified_gap",
    } <= kinds
    assert not any(
        row.get("code") == "provider_or_strategy_failure" for row in continuity["blockers"]
    )
    coverage = continuity["desired_outcomes"][0]
    assert coverage["coverage"] == "partial_assessment_reported"
    assert coverage["unassessed_text_lines"] == ["Explain the construction"]
    assert coverage["reports"][0]["matched_requirements"] == ["Establish the bound"]
    assert coverage["reports"][0]["basis_state"] == "basis_records_present_access_unknown"
    assert "Explain the construction" in coverage["text"]
    assert continuity["objective_progress"][-1]["state"] == "local_contribution_reported"
    synthesis = session_synthesis(record, record["artifacts"])
    assert synthesis["partial"] and synthesis["status"] == "paused"
    assert all(
        "session_id" not in row["source"] and "project_id" not in row["source"]
        for row in synthesis["latest_changes"]
    )
    assert synthesis["change_counts"]["retraction_reported"] == 1
    assert synthesis == session_synthesis(record, list(reversed(record["artifacts"])))
    assert any(
        row["notes"] == ["Prove the remaining implication"] for row in synthesis["unresolved"]
    )
    assert record == before
    empty = build_current_understanding("project", [synthetic_session([])])
    assert empty["continuity"]["changes"] == []
    assert empty["continuity"]["compact_understanding"]["established_findings"] == []
    unassessed = {**synthetic_session([]), "desired_outcomes": "An unassessed objective"}
    assert (
        build_current_understanding("project", [unassessed])["continuity"]["desired_outcomes"][0][
            "coverage"
        ]
        == "unassessed"
    )
    current = build_current_understanding("project", [], current_desired_outcomes="New goal")
    assert current["continuity"]["desired_outcomes"][0]["current"] is True
    assert current["continuity"]["desired_outcomes"][0]["coverage"] == "unassessed"


def test_wave2_selective_peer_sharing_and_compact_bounds():
    older_relevant = synthetic_artifact("related", 1, strategy="peer", text="Spectral bound")
    older_irrelevant = synthetic_artifact(
        "irrelevant", 2, strategy="peer", text="Unrelated topology"
    )
    latest = synthetic_artifact("latest", 3, strategy="peer", text="Different avenue")
    independent = synthetic_artifact("other", 4, strategy="independent", text="Unexpected result")
    linked = synthetic_artifact("linked", 5, strategy="peer", text="Another topic")
    linked["skeptic_output"]["cross_strategy_relations"] = [
        {
            "strategy_id": "receiver",
            "artifact_id": "target",
            "relation": "complements",
            "rationale": "Explicit scoped relation.",
        }
    ]
    newest = synthetic_artifact("newest", 6, strategy="peer", text="Latest independent work")
    rows = [older_relevant, older_irrelevant, latest, independent, linked, newest]
    before = deepcopy(rows)
    # Under contention, related older evidence wins capacity over
    # irrelevant older rows; unconstrained small histories remain intact.
    with patch("sigma.research_sessions.MAX_PEER_CONTEXT_ARTIFACTS", 4):
        selected, omitted = _select_peer_artifacts(
            rows,
            query="Spectral bound",
            receiving_strategy_id="receiver",
            receiving_artifacts=[synthetic_artifact("target", 0, strategy="receiver")],
        )
    assert {row["id"] for row in selected} == {"related", "other", "linked", "newest"}
    assert set(omitted) == {"irrelevant", "latest"}
    assert rows == before
    with patch("sigma.research_sessions.MAX_PEER_CONTEXT_ARTIFACTS", 3):
        selected, _ = _select_peer_artifacts(
            rows, query="Spectral bound", receiving_strategy_id="receiver"
        )
        assert {row["id"] for row in selected} == {"related", "other", "newest"}
        target = synthetic_artifact("target", 0, strategy="receiver")
        selected, _ = _select_peer_artifacts(
            rows,
            query="Spectral bound",
            receiving_strategy_id="receiver",
            receiving_artifacts=[target],
        )
        assert {row["id"] for row in selected} == {"linked", "other", "newest"}
        target["retracted_by_artifact_ids"] = ["withdrawal"]
        selected, _ = _select_peer_artifacts(
            rows,
            query="Spectral bound",
            receiving_strategy_id="receiver",
            receiving_artifacts=[target],
        )
        assert {row["id"] for row in selected} == {"related", "other", "newest"}
    many = [
        synthetic_artifact(str(index), index, strategy=f"branch-{index}", text="x" * 4000)
        for index in range(20)
    ]
    view = build_current_understanding("project", [synthetic_session(many)])
    partial = view["continuity"]["compact_understanding"]["groups"]["partial_or_unassessed"]
    assert len(partial["items"]) == 8 and partial["omitted_count"] == 12
    assert all(len(row["preview"]) == 400 for row in partial["items"])
    assert len(view["findings"]) == 20 and all(len(row["text"]) == 4000 for row in view["findings"])


def test_wave2_review_adversaries():
    import hashlib

    from sigma.research_continuity import MAX_PROJECTION_BYTES, MAX_PROJECTION_ROWS
    from sigma.research_evidence_catalog import build_catalog
    from sigma.research_sessions import _peer_argument_extract, _serialized_role_request

    first = synthetic_artifact("basis", 1)
    second = synthetic_artifact("review", 2)
    second["strategy_cycle"] = 2
    second["reasoning_steps"] = [
        {"number": 1, "argument": "Synthetic accepted step", "review": {"disposition": "accepted"}}
    ]
    review = {
        "objective_requirements": ["Test goal"],
        "rationale": "Synthetic basis assessment.",
        "basis_artifact_ids": ["basis"],
        "basis_step_numbers": [1],
    }
    second["skeptic_output"]["scientific_evidence_review"] = review
    session = synthetic_session([first, second])
    session["desired_outcomes"] = "Test goal"
    session["optional_external_evidence"] = [
        {
            "id": "optional-source",
            "status": "unavailable",
            "retrieval_status": "retrieved",
            "extraction_quality": {"state": "inadequate", "reason": "headings_only"},
        }
    ]

    def coverage():
        return build_current_understanding("project", [session])["continuity"]

    def basis_state():
        return coverage()["desired_outcomes"][0]["reports"][0]["basis_state"]

    assert basis_state() == "basis_records_present_access_unknown"
    review["basis_artifact_ids"] = ["missing"]
    assert basis_state() == "basis_invalid_or_withdrawn"
    review["basis_artifact_ids"] = ["basis"]
    review["basis_step_numbers"] = [999]
    assert basis_state() == "basis_invalid_or_withdrawn"
    review["basis_step_numbers"] = []
    context: dict = {"prior_artifacts": [first]}
    context["evidence_catalog"] = build_catalog(context)
    body = {"input": json.dumps(context)}
    raw = _serialized_role_request(body)
    audit = {
        "kind": "exact_provider_request_body",
        "status": "provider_response_received",
        "request_body": body,
        "request_body_sha256": hashlib.sha256(raw).hexdigest(),
        "request_body_bytes": len(raw),
    }
    session["steps"] = [
        {
            "id": "review-step",
            "role": "skeptic",
            "status": "completed",
            "strategy_id": second["strategy_id"],
            "cycle": 2,
            "output": second["skeptic_output"],
            "provider_input_audit": audit,
        }
    ]
    assert basis_state() == "basis_supplied_not_independently_inspected"
    expected_digest = audit["request_body_sha256"]
    audit["request_body_sha256"] = "bad"
    assert basis_state() == "basis_records_present_access_unknown"
    audit["request_body_sha256"] = expected_digest
    context["prior_artifacts"] = [
        {
            "id": "basis",
            "strategy_id": "strategy",
            "evidence_availability": "pointer_only_original_not_supplied",
        }
    ]
    context["evidence_catalog"] = build_catalog(context)
    body["input"] = json.dumps(context)
    raw = _serialized_role_request(body)
    audit.update(request_body_sha256=hashlib.sha256(raw).hexdigest(), request_body_bytes=len(raw))
    assert basis_state() == "basis_not_supplied_or_conflicted"
    first["retracted_by_artifact_ids"] = ["later"]
    assert basis_state() == "basis_invalid_or_withdrawn"
    assert any(
        row["kind"] == "optional_source_access_gap" and row["code"] == "extraction_inadequate"
        for row in coverage()["blockers"]
    )
    session.pop("optional_external_evidence")
    assert not any(row["kind"] == "optional_source_access_gap" for row in coverage()["blockers"])
    session["supplied_evidence_compilation"] = {
        "sources": [
            {
                "id": "unavailable",
                "retrieval_status": "retrieved",
                "extraction_quality": {"state": "unavailable"},
            },
            {
                "id": "unknown",
                "retrieval_status": "retrieved",
                "extraction_quality": {"state": "unknown"},
            },
        ]
    }
    assert {row["code"] for row in coverage()["blockers"]} >= {
        "extraction_unavailable",
        "extraction_unknown",
    }

    long_peer = {"method": "m" * 2000, "reasoning_steps": [{"argument": "p" * 2000}] * 6}
    extract = _peer_argument_extract(long_peer)
    assert extract["reasoning_steps_omitted"] == 3
    assert "[truncated" in extract["method"]
    assert all("[truncated" in row["argument"] for row in extract["reasoning_steps"])

    records = []
    for index in range(MAX_PROJECTION_ROWS + 12):
        identifier = f"session-{index}"
        artifact = synthetic_artifact(f"finding-{index}", 1, text="x" * 4000)
        artifact.update(session_id=identifier, method=str(index) + "y" * 3000)
        saved = synthetic_session([artifact])
        saved.update(id=identifier, session_number=index + 1)
        records.append(saved)
    view = build_current_understanding("project", records)
    continuity = view["continuity"]
    assert len(view["findings"]) == len(records)
    assert continuity["omitted_counts"]["changes"] > 0
    assert continuity["omitted_counts"]["foundational_versions"] > 0
    assert len(json.dumps(continuity, ensure_ascii=False).encode("utf-8")) <= MAX_PROJECTION_BYTES


def test_wave2_cross_session_coverage_and_historical_issues():
    import hashlib

    from sigma.research_evidence_catalog import build_catalog
    from sigma.research_sessions import _outcome_conclusion, _serialized_role_request

    first = synthetic_artifact("basis", 1, obligations=["Earlier unresolved condition"])
    first["objections"] = ["Earlier objection"]
    second = synthetic_artifact("review", 1)
    second.update(session_id="session-two", strategy_cycle=1)
    evidence = {
        "objective_requirements": ["Test goal"],
        "rationale": "Reported assessment only.",
        "basis_artifact_ids": ["basis"],
        "basis_step_numbers": [],
    }
    second["skeptic_output"]["scientific_evidence_review"] = evidence
    old = synthetic_session([first])
    new = synthetic_session([second])
    new.update(id="session-two", session_number=2, desired_outcomes="Test goal")
    context: dict = {"prior_session_findings": [first]}

    def wire():
        context["evidence_catalog"] = build_catalog(context)
        body = {"input": json.dumps(context)}
        raw = _serialized_role_request(body)
        new["steps"] = [
            {
                "role": "skeptic",
                "status": "completed",
                "strategy_id": "strategy",
                "cycle": 1,
                "output": second["skeptic_output"],
                "provider_input_audit": {
                    "kind": "exact_provider_request_body",
                    "status": "provider_response_received",
                    "request_body": body,
                    "request_body_sha256": hashlib.sha256(raw).hexdigest(),
                    "request_body_bytes": len(raw),
                },
            }
        ]

    def report(records):
        result = build_current_understanding("project", records)
        return result["continuity"]["desired_outcomes"][0]["reports"][0]

    wire()
    assert report([old, new])["basis_state"] == "basis_supplied_not_independently_inspected"
    context["prior_session_findings"] = [{**first, "session_id": "foreign"}]
    wire()
    assert report([old, new])["basis_state"] == "basis_not_supplied_or_conflicted"
    context["prior_session_findings"] = []
    wire()
    assert report([old, new])["basis_state"] == "basis_not_supplied_or_conflicted"
    duplicate = synthetic_artifact("basis", 2)
    old["artifacts"].append(duplicate)
    context["prior_session_findings"] = [first]
    wire()
    assert report([old, new])["basis_state"] == "basis_invalid_or_withdrawn"
    old["artifacts"].pop()
    context["prior_session_findings"] = [first]
    wire()
    third = synthetic_artifact("correction", 1)
    third.update(session_id="session-three")
    third["finding_relations"] = [
        {
            "source_session_id": "session",
            "source_artifact_id": "basis",
            "relation": "supersedes",
            "basis_artifact_ids": ["correction"],
            "rationale": "Reported later correction.",
        }
    ]
    later = synthetic_session([third])
    later.update(id="session-three", session_number=3)
    first["retracted_by_artifact_ids"] = ["correction"]
    after = report([old, new, later])
    assert after["basis_state"] == "basis_supplied_not_independently_inspected"
    assert (
        after["basis_current_applicability"] == "withdrawal_reported_current_applicability_unknown"
    )
    # Newest local review may be satisfactory without resolving older objections.
    followup = synthetic_artifact("followup", 2)
    old["artifacts"].append(followup)
    synthesis = session_synthesis(old, old["artifacts"])
    assert any(
        "Earlier objection" in issue["notes"] for issue in synthesis["historical_open_issues"]
    )
    conclusion = _outcome_conclusion(old, {"continuity_synthesis": synthesis})
    assert "Historical, artifact 1" in conclusion
    compact = build_current_understanding("project", [old])["continuity"]["compact_understanding"]
    assert any(
        row["question"] == "Earlier objection" for row in compact["nonactionable_unresolved"]
    )


def test_wave2_bounded_projection_work():
    import time
    import tracemalloc

    from sigma import research_continuity

    rows = []
    saved = synthetic_session([])
    saved["desired_outcomes"] = "Test goal"
    for index in range(600):
        artifact = synthetic_artifact(str(index), index, text="Argument " * 500)
        artifact["method"] = f"Method {index}"
        artifact["skeptic_output"]["scientific_evidence_review"] = {
            "objective_requirements": ["Test goal"],
            "rationale": "Recorded assessment.",
            "basis_artifact_ids": [],
            "basis_step_numbers": [],
        }
        source = {
            "project_id": "project",
            "session_id": "session",
            "strategy_id": "strategy",
            "artifact_id": str(index),
            "record_path": f"artifacts/{index}",
        }
        rows.append((saved, artifact, source))
    tracemalloc.start()
    start = time.perf_counter()
    try:
        with (
            patch.object(
                research_continuity,
                "_desired_basis_state",
                wraps=research_continuity._desired_basis_state,
            ) as audit,
            patch.object(
                research_continuity,
                "recorded_changes",
                wraps=research_continuity.recorded_changes,
            ) as comparisons,
        ):
            result = research_continuity.build_continuity(rows, [saved])
            assert audit.call_count == research_continuity.MAX_DESIRED_REPORTS
            assert len(comparisons.call_args.args[0]) == research_continuity.MAX_COMPARISON_ENTRIES
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result["comparison_history_omitted"] == 88
    assert result["desired_outcomes"][0]["report_count"] == 600
    assert result["desired_outcomes"][0]["reports_omitted"] == 592
    assert len(result["changes"]) <= research_continuity.MAX_PROJECTION_ROWS
    assert rows[0][1]["claim_or_question"] == "Argument " * 500
    print(f"CONTINUITY 600 records: {time.perf_counter() - start:.3f}s, peak {peak} bytes")


def main():
    test_historical_archives()
    test_explicit_dispositions_and_no_semantic_matching()
    test_relations_are_explicit_and_bounded_to_sources()
    test_read_only_path_isolation_and_empty_failed()
    test_wave2_recorded_continuity_and_foundations()
    test_wave2_advisory_scope_blockers_coverage_and_peer_relations()
    test_wave2_selective_peer_sharing_and_compact_bounds()
    test_wave2_review_adversaries()
    test_wave2_cross_session_coverage_and_historical_issues()
    test_wave2_bounded_projection_work()
    print(
        "PASS read-only current understanding: original archives, explicit dispositions/relations, no semantic matching, stable ordering/IDs, path isolation, missing/failed history, no provider work"
    )


if __name__ == "__main__":
    main()
