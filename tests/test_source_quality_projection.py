"""Provider-free passive source projection fixtures."""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from sigma import project_evidence, research_sessions, research_supplied_evidence
from sigma import research_source_projection as projection
from sigma import research_source_quality as quality
from sigma import research_source_versions as versions
from sigma.project_bundle import _decode, portable_bundle
from sigma.project_copy import _canonical, rebase_copy
from sigma.projects import ProjectError, initialize_project, inspect_project


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def source(text: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": "source-one",
        "status": "retrieved",
        "retrieval_status": "retrieved",
        "content_sha256": _sha(text),
        "excerpt_sha256": _sha(text),
        "excerpt": text,
        "extraction_quality": {"state": "adequate", "reason": "no_known_extraction_defect"},
        "incomplete_extract": False,
        "retrieved_at": "2026-01-01T00:00:00+00:00",
        **extra,
    }


def saved_session(session_id: str, row: dict[str, Any]) -> dict[str, Any]:
    passage = quality.query_passages(row, "mathematical")[0]
    context = {
        "strategy": {"id": "strategy"},
        "cycle": 1,
        "retrieved_source_passages": [passage],
    }
    record: dict[str, Any] = {
        "id": session_id,
        "supplied_evidence_compilation": {"sources": [row]},
        "optional_external_evidence": [],
    }
    claim: dict[str, Any] = {
        "epistemic_status": "deduction",
        "basis_passage_ids": [passage["id"]],
        "claimed_inspected_passage_ids": [passage["id"]],
    }
    claim["passage_basis"] = quality.claim_basis(claim, context, record=record)
    body = {
        "input": json.dumps(context),
        "text": {"format": {"name": "research_investigator"}},
    }
    encoded = json.dumps(body).encode()
    record["steps"] = [
        {
            "id": "step-one",
            "strategy_id": "strategy",
            "cycle": 1,
            "role": "investigator",
            "status": "completed",
            "output": {"reasoning_steps": [claim]},
            "provider_input_audit": {
                "kind": "exact_provider_request_body",
                "version": 1,
                "status": "provider_response_received",
                "encoding": "zlib+base64-json",
                "request_body_sha256": hashlib.sha256(encoded).hexdigest(),
                "request_body_bytes": len(encoded),
                "request_body_compressed": base64.b64encode(zlib.compress(encoded)).decode(),
            },
        }
    ]
    return record


def test_source_quality_view() -> None:
    first = saved_session("session-a", source("A mathematical premise."))
    second = saved_session(
        "session-b",
        source(
            "A different mathematical premise.",
            incomplete_extract=True,
            extraction_quality={"state": "partial", "reason": "known_incomplete_extract"},
        ),
    )
    original = deepcopy([first, second])
    view = projection.source_quality_view([second, first])
    assert [first, second] == original
    assert view == projection.source_quality_view([first, second])
    assert view["coverage_status"] == "recorded"
    left, right = view["rows"]
    assert left["source_id"] == right["source_id"]
    assert left["content_sha256"] != right["content_sha256"]
    for row in (left, right):
        assert row["audit_coverage"] == "complete"
        assert len(row["supplied_passage_ids"]) == 1
        assert row["supplied_passage_ids"] == row["cited_passage_ids"]
        assert row["cited_passage_ids"] == row["claimed_inspected_passage_ids"]
        assert row["inspection_status"] == "model_reported"
        assert row["independently_verified"] is False
        assert row["publication_date"] is None
        assert "excerpt" not in row and "request_body" not in row
    assert right["extraction_state"] == "partial"
    assert right["document_remainder_status"] == "unavailable_in_saved_extract"
    for damage in ("digest", "missing", "retracted", "conflicting", "rejected", "wrong_slot"):
        altered = deepcopy(first)
        step = altered["steps"][0]
        saved = altered["supplied_evidence_compilation"]["sources"]
        if damage == "digest":
            step["provider_input_audit"]["request_body_sha256"] = "0" * 64
        elif damage == "missing":
            step.pop("provider_input_audit")
        elif damage == "retracted":
            saved[0]["retracted"] = True
        elif damage == "conflicting":
            saved.append({**saved[0], "excerpt": "contradiction"})
        elif damage == "rejected":
            step["status"] = "failed"
        elif damage == "wrong_slot":
            step["cycle"] = 2
        result = projection.source_quality_view([altered], 1)
        assert result["coverage_status"] == "partial", damage
        assert result["unavailable_session_count"] == 1
        for row in result["rows"]:
            assert not row["cited_passage_ids"], damage
            assert not row["claimed_inspected_passage_ids"], damage
            assert not row["independently_verified"]
        if damage in ("retracted", "conflicting"):
            assert result["rows"][0]["current_use_status"] == damage
    legacy = {
        "id": "legacy",
        "uploaded_project_evidence": [
            {"id": "unknown"},
            {
                "id": "headings",
                "status": "unavailable",
                "retrieval_status": "retrieved",
                "extraction_quality": {"state": "inadequate", "reason": "headings_only"},
            },
        ],
    }
    rows = projection.source_quality_view([legacy])["rows"]
    assert rows[0]["extraction_state"] == "unknown"
    assert rows[0]["supplied_passage_ids"] is None
    assert rows[1]["retrieval_status"] == "retrieved"
    assert rows[1]["extraction_state"] == "inadequate"
    many = {"id": "many", "uploaded_project_evidence": [{"id": f"row-{i}"} for i in range(140)]}
    bounded = projection.source_quality_view([many])
    assert len(bounded["rows"]) == projection.MAX_ROWS
    assert bounded["omitted_row_count"] == 140 - projection.MAX_ROWS
    assert bounded["coverage_status"] == "partial"
    print("PASS passive exact saved source-quality projection, corruption and omissions")


def test_versioned_source_permissions() -> None:
    source_id = "uploaded-link:" + "a" * 32
    first = source(
        "A mathematical premise with λ and original project identity.",
        id=source_id,
        url="https://example.test/first",
    )
    record = saved_session("session-a", first)
    record["project_id"] = "project-a"
    record["uploaded_project_evidence"] = [first]
    record["supplied_evidence_compilation"]["status"] = "completed"
    original_step = deepcopy(record["steps"][0])
    old_context = projection._exact_context(original_step)
    assert old_context is not None
    old_id = old_context["retrieved_source_passages"][0]["id"]
    versions.initialize(record)
    original_receipt = deepcopy(versions.current_receipt(record))
    replacement = source(
        "A changed mathematical premise.",
        id=source_id,
        url="https://example.test/second",
        resolved_url="https://example.test/second",
        content_type="text/plain",
    )
    try:
        versions.activate(record, [replacement], [replacement], {"kind": "explicit_resume"})
    except ProjectError:
        pass
    else:
        raise AssertionError("New keyless acquisition accepted as legacy evidence")
    replacement["source_version_key"] = versions.descriptor_key(replacement)
    versions.activate(record, [replacement], [replacement], {"kind": "explicit_resume"})
    assert record["steps"][0] == original_step
    assert versions.current_rows(record) == [replacement]
    # Even a coherently rehashed imported receipt cannot introduce a new
    # keyless row after migration; only an exact retained original qualifies.
    forged_registry = deepcopy(record)
    forged_receipt = forged_registry[versions.FIELD]["generations"][-1]
    forged_receipt["sources"][0].pop("source_version_key")
    forged_receipt["sha256"] = versions._hash(
        {key: value for key, value in forged_receipt.items() if key != "sha256"}
    )
    forged_registry["uploaded_project_evidence"] = deepcopy(forged_receipt["sources"])
    forged_registry["supplied_evidence_compilation"]["sources"] = deepcopy(
        forged_receipt["sources"]
    )
    assert versions.wire_reference(forged_registry) is None
    assert versions.as_of_rows(record, old_context) == [first]
    assert quality.passage_permissions(old_context, record=record) == set()
    assert quality.passage_permissions(old_context, record=record, historical=True) == {old_id}
    current_context = {
        versions.WIRE_FIELD: versions.wire_reference(record),
        "retrieved_source_passages": quality.query_passages(replacement, "mathematical"),
    }
    assert quality.passage_permissions(current_context, record=record)
    forged = {**old_context, versions.WIRE_FIELD: versions.wire_reference(record)}
    assert not quality.passage_permissions(forged, record=record)
    by_version = {
        row["content_sha256"]: row for row in projection.source_quality_view([record])["rows"]
    }
    assert (
        by_version[first["content_sha256"]]["current_use_status"] == "historical_currently_inactive"
    )
    assert by_version[first["content_sha256"]]["cited_passage_ids"] == [old_id]
    versions.activate(record, [], [], {"kind": "explicit_resume"})
    assert quality.lookup_saved_passages(record, query="mathematical")["passages"] == []
    assert versions.reuse_rows(record, [first]) == [first]
    versions.activate(record, [first], [first], {"kind": "explicit_resume"})
    assert versions.current_rows(record) == [first]
    assert record[versions.FIELD]["generations"][0] == original_receipt
    damaged = deepcopy(record)
    damaged[versions.FIELD]["generations"][0]["sources"][0]["excerpt"] = "tampered"
    assert versions.current_rows(damaged) == []
    assert not quality.passage_permissions(current_context, record=damaged)
    copied = deepcopy(record)
    copied["id"] = "session-b"
    copied["project_id"] = "project-b"
    versions.preserve_copy(record, copied)
    assert copied[versions.FIELD] == record[versions.FIELD]
    assert versions.current_rows(copied) == [first]
    assert versions.as_of_rows(copied, old_context) == [first]
    assert copied["steps"][0] == original_step


def test_versioned_archive_receipt() -> None:
    session_id, project_id = str(uuid4()), str(uuid4())
    row = source(
        "A mathematical premise.",
        id="uploaded-link:" + "b" * 32,
        url="https://example.test/receipt",
        resolved_url="https://example.test/receipt",
        content_type="text/plain",
        import_sha256=None,
    )
    key = versions.descriptor_key(row)
    stem = f"artifacts/source_material/snapshots/{session_id}/{'b' * 32}/versions/{key}/source"
    row.update(source_version_key=key, snapshot_path=stem)
    record: dict[str, Any] = {"id": session_id, "project_id": project_id}
    versions.activate(record, [row], [row], {"kind": "explicit_resume"})
    receipt = {
        "descriptor": versions.descriptor(row),
        "version_key": key,
        "content_sha256": row["content_sha256"],
        "compiled": {field: value for field, value in row.items() if field != "snapshot_path"},
    }
    members = {
        f"research-sessions/{session_id}.json": json.dumps(record).encode(),
        stem + ".bin": row["excerpt"].encode(),
        stem + ".json": json.dumps(receipt).encode(),
    }
    versions.validate_archive(members, project_id)
    for damage in ("missing", "tamper", "foreign", "oversized"):
        altered = dict(members)
        scope = project_id
        if damage == "missing":
            altered.pop(stem + ".json")
        elif damage == "tamper":
            altered[stem + ".bin"] = b"wrong bytes"
        elif damage == "oversized":
            altered[stem + ".bin"] = b"x" * (12 * 1024 * 1024 + 1)
        else:
            scope = str(uuid4())
        try:
            versions.validate_archive(altered, scope)
        except ProjectError:
            pass
        else:
            raise AssertionError(f"Accepted invalid source archive: {damage}")


def test_redirect_alias_retirement() -> None:
    requested = "https://example.test/requested"
    resolved = "https://example.test/resolved"
    old = source(
        "Old mathematical premise.",
        id="uploaded-link:" + "c" * 32,
        url=requested,
        resolved_url=resolved,
    )
    old_alias = {
        **old,
        "id": "external:old-alias",
        "url": resolved,
    }
    record = saved_session("session-a", old)
    record["project_id"] = "project-a"
    record["uploaded_project_evidence"] = [old]
    record["supplied_evidence_compilation"]["status"] = "completed"
    record["optional_external_evidence"] = [old_alias]
    versions.initialize(record)
    old_passage = quality.query_passages(old_alias, "mathematical")[0]
    historical_context = {
        versions.WIRE_FIELD: versions.wire_reference(record),
        "retrieved_source_passages": [old_passage],
    }
    assert quality.passage_permissions(historical_context, record=record) == {old_passage["id"]}
    replacement = source(
        "New mathematical premise.",
        id=old["id"],
        url=requested,
        resolved_url=resolved,
        import_sha256=_sha("New mathematical premise."),
        content_type="text/plain",
    )
    replacement["source_version_key"] = versions.descriptor_key(replacement)
    versions.activate(record, [replacement], [replacement], {"kind": "explicit_resume"})
    fresh_alias = {**replacement, "id": "external:fresh-alias", "url": resolved}
    unrelated = source(
        "Independent mathematical premise.",
        id="external:independent",
        url="https://example.test/independent",
    )
    record["optional_external_evidence"].extend([fresh_alias, unrelated])
    fresh = quality.query_passages(fresh_alias, "mathematical")[0]
    independent = quality.query_passages(unrelated, "mathematical")[0]
    current = {
        versions.WIRE_FIELD: versions.wire_reference(record),
        "retrieved_source_passages": [old_passage, fresh, independent],
    }
    assert quality.passage_permissions(current, record=record) == {
        fresh["id"],
        independent["id"],
    }
    lookup = quality.lookup_saved_passages(record, query=resolved)
    assert old_passage["id"] not in {row["id"] for row in lookup["passages"]}
    assert fresh["id"] in {row["id"] for row in lookup["passages"]}
    assert quality.passage_permissions(historical_context, record=record, historical=True) == {
        old_passage["id"]
    }
    assert not quality.passage_permissions(historical_context, record=record)


def test_frozen_uploaded_source_copy() -> None:
    project_id = str(uuid4())
    with TemporaryDirectory() as temp:
        destination = Path(temp) / "copy.sigma"
        initialize_project(destination, "Copy fixture", "Check the mathematical premise.")
        project_document = json.loads((destination / "project.json").read_bytes())
    new_id = project_document["id"]
    session_id = str(uuid4())
    source_path, destination_path = "/tmp/origin.sigma", "/tmp/copy.sigma"
    # Include a different archived package digest literally in evidence, so
    # both the identity rewrite and the later digest rewrite are exercised.
    prior = {
        "schema": "sigma-paper-evidence-v2",
        "project_id": project_id,
        "sources": [{"id": "project", "kind": "project", "data": {"id": project_id}}],
    }
    prior_bytes = _canonical(prior)
    prior_digest = hashlib.sha256(prior_bytes).hexdigest()
    excerpt = f"Original scientific text: {project_id} {session_id} {source_path} {prior_digest}"
    logical_id = "uploaded-link:" + "d" * 32
    row = source(
        excerpt,
        id=logical_id,
        url=f"https://example.test/{project_id}",
        snapshot_path=f"artifacts/source_material/snapshots/{session_id}/original",
    )
    wrapper = {
        "id": logical_id + ":v:" + _sha("version"),
        "kind": "uploaded_link",
        "data": row,
        "source_material_scope": {
            "logical_id": logical_id,
            "descriptor": {"id": logical_id, "url": row["url"]},
            "disposition": "historical_only",
            "origin_session_ids": [session_id],
        },
    }
    pointer_id = "uploaded-pdf:" + "e" * 32
    pointer = {
        "id": pointer_id,
        "kind": "uploaded_pdf",
        "data": {"id": pointer_id, "title": excerpt},
        "source_material_scope": {
            "logical_id": pointer_id,
            "descriptor": {"id": pointer_id, "sha256": _sha(excerpt)},
            "disposition": "current_unread",
            "origin_session_ids": [],
        },
    }
    package = {**prior, "sources": [*prior["sources"], wrapper, pointer]}
    original = deepcopy(package)
    encoded = _canonical(package)
    digest = hashlib.sha256(encoded).hexdigest()
    archive_path = f"artifacts/papers/snapshots/{digest}.json.zlib"
    records = {
        "project.json": _canonical(project_document),
        f"research-sessions/{session_id}.json": _canonical(
            {"id": session_id, "project_id": project_id, "status": "stopped"}
        ),
        f"artifacts/papers/snapshots/{prior_digest}.json.zlib": zlib.compress(prior_bytes),
        archive_path: zlib.compress(encoded),
        "artifacts/papers/archive.json": _canonical({"snapshot_ref": digest}),
        "artifacts/papers/inline.json": _canonical(
            {"snapshot": package, "snapshot_sha256": digest}
        ),
        "artifacts/papers/frozen.json": _canonical(
            {"frozen_package": package, "snapshot_sha256": digest}
        ),
    }
    session_ids: dict[str, str] = {}
    copied = _decode(
        rebase_copy(
            portable_bundle(records),
            source_id=project_id,
            new_id=new_id,
            source_path=source_path,
            destination_path=destination_path,
            session_ids_out=session_ids,
        )
    )
    assert package == original
    assert session_ids[session_id] != session_id
    assert archive_path not in copied
    ref = json.loads(copied["artifacts/papers/archive.json"])["snapshot_ref"]
    archive = zlib.decompress(copied[f"artifacts/papers/snapshots/{ref}.json.zlib"])
    assert hashlib.sha256(archive).hexdigest() == ref
    rebased = json.loads(archive)
    assert rebased["project_id"] == new_id
    assert rebased["sources"][0]["data"]["id"] == new_id
    assert rebased["sources"][1:] == original["sources"][1:]
    assert rebased["sources"][1]["data"]["excerpt_sha256"] == _sha(excerpt)
    for record_name, field in (("inline", "snapshot"), ("frozen", "frozen_package")):
        record = json.loads(copied[f"artifacts/papers/{record_name}.json"])
        assert record[field] == rebased
        assert hashlib.sha256(_canonical(record[field])).hexdigest() == record["snapshot_sha256"]


def test_source_history_storage_refusal() -> None:
    """A larger registry must never overwrite the previous durable generation."""
    with TemporaryDirectory() as temp:
        path = Path(temp) / "source.sigma"
        initialize_project(path, "Source storage limit", "Check the mathematical premise.")
        project_id = inspect_project(path).project.id
        session_id = str(uuid4())
        url = "https://example.org/limit.txt"
        raw = b"Original mathematical premise. Preserve the complete historical evidence."
        project_evidence.add_link(str(path), url)
        entry = project_evidence.evidence_context(str(path), limit=6000)[0]
        descriptor = research_supplied_evidence.source_descriptor(str(path), entry)
        key = versions.descriptor_key(descriptor)
        with patch.object(
            research_supplied_evidence, "_fetch_url", return_value=(raw, "text/plain", url)
        ) as fetch:
            row = research_supplied_evidence.compile_entry(
                str(path), {**entry, **descriptor}, session_id, version_key=key
            )
            fetch.assert_called_once()
        assert row["status"] == "retrieved"
        record = saved_session(session_id, row)
        record.update(
            project_id=project_id,
            project_path=str(path.resolve()),
            session_number=1,
            status="paused",
            simulated=True,
            uploaded_project_evidence=[row],
        )
        record["supplied_evidence_compilation"]["status"] = "completed"
        versions.initialize(record)
        research_sessions._verify_active_source_material(str(path), record)
        research_sessions._save(str(path), record)
        member = path / "research-sessions" / f"{session_id}.json"
        durable = member.read_bytes()
        original = research_sessions._read(str(path), session_id)
        old_ref = versions.wire_reference(original)
        old_audit = deepcopy(original["steps"][0]["provider_input_audit"])
        stem = path / row["snapshot_path"]
        raw_member = Path(str(stem) + ".bin")
        receipt_member = Path(str(stem) + ".json")
        old_receipt = receipt_member.read_bytes()
        assert raw_member.read_bytes() == raw

        candidate = deepcopy(original)
        # Two distinct selection transitions, not duplicated no-op resumes.
        versions.activate(candidate, [], [], {"kind": "explicit_resume"})
        versions.activate(candidate, [row], [row], {"kind": "explicit_resume"})
        assert versions.wire_reference(candidate) != old_ref
        assert (
            candidate[versions.FIELD]["generations"][:1]
            == original[versions.FIELD]["generations"]
        )
        candidate_size = len(
            (json.dumps(candidate, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        )
        assert candidate_size > len(durable)
        total = sum(
            file.stat().st_size
            for file in member.parent.glob("*.json")
            if file.is_file() and not file.is_symlink()
        )
        # Reduce limits only in this temporary project; production limits and
        # old saved receipt are unchanged. Exercise both native guards.
        for limit_name, limit in (("MAX_RECORD", len(durable)), ("MAX_TOTAL", total)):
            with patch.object(research_sessions, limit_name, limit):
                try:
                    research_sessions._save(str(path), deepcopy(candidate))
                except ProjectError as exc:
                    assert "storage limit reached" in str(exc)
                else:
                    raise AssertionError(f"Registry growth bypassed {limit_name}")
            assert member.read_bytes() == durable
            restarted = research_sessions._read(str(path), session_id)
            assert restarted == original
            assert versions.wire_reference(restarted) == old_ref
            assert restarted["steps"][0]["provider_input_audit"] == old_audit
            context = projection._exact_context(restarted["steps"][0])
            assert context is not None
            assert versions.as_of_rows(restarted, context) == [row]
            assert raw_member.read_bytes() == raw
            assert receipt_member.read_bytes() == old_receipt
            research_sessions._verify_active_source_material(str(path), restarted)
        print("PASS source history growth refusal preserves durable receipt, audit and raw bytes")


if __name__ == "__main__":
    test_source_quality_view()
    test_versioned_source_permissions()
    test_versioned_archive_receipt()
    test_redirect_alias_retirement()
    test_frozen_uploaded_source_copy()
    test_source_history_storage_refusal()
