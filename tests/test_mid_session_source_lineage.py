"""Independent native Source Material lineage and transfer regression controls."""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from sigma import (
    editorial_guide,
    paper_scores,
    papers,
    project_evidence,
    project_transfer,
    research_sessions,
    research_source_projection,
    research_source_quality,
    research_source_versions,
    research_supplied_evidence,
)
from sigma.projects import ProjectError, initialize_project, inspect_project

URL_A = "https://example.org/old.txt"
URL_B = "https://example.org/replacement.txt"


def _record(path: Path) -> dict:
    return {
        "id": str(uuid4()),
        "project_id": inspect_project(path).project.id,
        "project_path": str(path.resolve()),
        "session_number": 1,
        "status": "paused",
        "idempotency_key": str(uuid4()),
        "model": "gpt-6.1-sol",
        "reasoning_effort": "high",
        "mode": "api_key",
        "problem": "Check the mathematical premise.",
        "uploaded_project_evidence": [],
        "supplied_evidence_compilation": {"status": "completed", "sources": [], "total": 0},
        "steps": [],
        "optional_external_evidence": [],
        "calls_used": 0,
    }


def _selection(path: Path) -> list[dict]:
    return [
        {
            **entry,
            **research_supplied_evidence.source_descriptor(str(path), entry),
        }
        for entry in project_evidence.evidence_context(str(path), limit=6000)
    ]


def _compile(path: Path, record: dict, entry: dict) -> dict:
    descriptor = research_supplied_evidence.source_descriptor(str(path), entry)
    key = research_supplied_evidence.source_version_key(descriptor)
    return research_supplied_evidence.compile_entry(
        str(path), {**entry, **descriptor}, record["id"], version_key=key
    )


def _activate(record: dict, selection: list[dict], compiled: list[dict]) -> None:
    research_source_versions.activate(
        record,
        selection,
        compiled,
        {"calls_used": record["calls_used"], "strategy_runs": []},
    )


def _verify(path: Path, record: dict, entry: dict, row: dict) -> bool:
    descriptor = research_supplied_evidence.source_descriptor(str(path), entry)
    return research_supplied_evidence.verify_compiled_source(
        str(path), record["id"], descriptor, row
    )


def _raw(path: Path, row: dict) -> bytes:
    return (path / (row["snapshot_path"] + ".bin")).read_bytes()


def _context(record: dict, row: dict) -> dict:
    passages = research_source_quality.query_passages(row, "mathematical premise")
    assert passages
    return {
        "problem": record["problem"],
        "question": record["problem"],
        "strategy": {"id": "strategy", "title": "Direct", "approach": "Check the premise"},
        "cycle": 1,
        "uploaded_project_evidence": deepcopy(record["uploaded_project_evidence"]),
        "source_material_generation": research_source_versions.wire_reference(record),
        "retrieved_source_passages": [passages[0]],
    }


def _accept_fixture_step(record: dict, context: dict) -> dict:
    # Exercise the native request serializer and exact audit encoder; only
    # the provider response is synthetic. Never make an actual provider call.
    audit = research_sessions._role_input_audit(record, "investigator", context, None)
    audit["status"] = "provider_response_received"
    pid = context["retrieved_source_passages"][0]["id"]
    claim = {
        "epistemic_status": "deduction",
        "basis_passage_ids": [pid],
        "claimed_inspected_passage_ids": [pid],
    }
    claim["passage_basis"] = research_source_quality.claim_basis(claim, context, record=record)
    step = {
        "id": str(uuid4()),
        "strategy_id": "strategy",
        "cycle": 1,
        "role": "investigator",
        "status": "completed",
        "output": {"reasoning_steps": [claim]},
        "provider_input_audit": audit,
    }
    record["steps"].append(step)
    record["calls_used"] += 1
    return step


def _wire(audit: dict) -> bytes:
    raw = zlib.decompress(base64.b64decode(audit["request_body_compressed"]))
    assert hashlib.sha256(raw).hexdigest() == audit["request_body_sha256"]
    assert len(raw) == audit["request_body_bytes"]
    expanded = deepcopy(audit)
    research_sessions._expand_role_input_audit(expanded)
    assert expanded["request_body"] == json.loads(raw)
    return raw


def _save_fixture(path: Path, record: dict) -> str:
    # Use the actual bundle/session member format, not a fake transfer shim.
    member = f"research-sessions/{record['id']}.json"
    target = path / member
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    return member


def _paper_snapshot(path: Path, record: dict) -> tuple[dict, str]:
    # Use the actual snapshot builder and live project source selection.
    # The minimal synthetic saved session is supplied at the existing export
    # seam rather than starting another paid/real research session.
    view = {
        "project": {
            "id": record["project_id"],
            "investigation_type": "default",
            "problem": record["problem"],
        },
        "research_sessions": [deepcopy(record)],
    }
    with (
        patch("sigma.api.export_project_view", return_value=view),
        patch.object(
            research_supplied_evidence, "_fetch_url", side_effect=AssertionError("paper fetch")
        ) as fetch,
    ):
        result = papers._snapshot(str(path))
        fetch.assert_not_called()
        return result


def _paper_uploads(package: dict) -> list[dict]:
    return [source for source in package["sources"] if source["kind"] == "uploaded_link"]


def _scope(source: dict) -> str:
    return source["source_material_scope"]["disposition"]


def test_mid_session_source_lineage_transfer() -> None:
    """SM02/04/06/10: native snapshots, historical wire and real interchange."""
    with TemporaryDirectory() as temp:
        root = Path(temp)
        path = root / "source.sigma"
        initialize_project(path, "Source lineage", "Check the mathematical premise.")
        record = _record(path)
        literal = record["project_id"] + " " + record["id"]
        raw_a = ("Original mathematical premise. Literal identifiers: " + literal).encode()
        raw_b = b"Replacement mathematical premise. The original source is no longer active."
        link = project_evidence.add_link(str(path), URL_A)
        research_source_versions.initialize(record)
        old = _selection(path)
        with patch.object(
            research_supplied_evidence, "_fetch_url", return_value=(raw_a, "text/plain", URL_A)
        ) as fetch:
            first = _compile(path, record, old[0])
            assert first["status"] == "retrieved"
            assert _verify(path, record, old[0], first)
            fetch.assert_called_once()
        _activate(record, old, [first])
        old_receipt = deepcopy(research_source_versions.current_receipt(record))
        original_package, original_digest = _paper_snapshot(path, record)
        original_source = _paper_uploads(original_package)
        assert len(original_source) == 1
        assert original_source[0]["id"] == old[0]["id"]
        assert _scope(original_source[0]) == "prior_read_matches_selection"
        assert original_source[0]["data"] == first
        old_context = _context(record, first)
        step = _accept_fixture_step(record, old_context)
        audit = deepcopy(step["provider_input_audit"])
        old_wire = _wire(audit)
        assert literal.encode() in old_wire
        old_passage = old_context["retrieved_source_passages"][0]["id"]
        assert old_passage in research_source_quality.passage_permissions(
            old_context, record=record
        )

        # Same logical ID with changed URL must not overwrite the first snapshot.
        project_evidence.edit_link(str(path), link["id"], URL_B, expected_url=URL_A)
        new = _selection(path)
        assert old[0]["id"] == new[0]["id"]
        edited_package, _ = _paper_snapshot(path, record)
        edited = _paper_uploads(edited_package)
        assert len(edited) == 2
        unread = next(row for row in edited if _scope(row) == "current_unread")
        historic = next(row for row in edited if _scope(row) == "historical_only")
        assert unread["id"] == old[0]["id"]
        assert unread["data"]["url"] == URL_B
        assert not unread["data"]["excerpt"]
        assert unread["data"].get("status") != "retrieved"
        assert historic["data"] == first
        assert historic["id"] != unread["id"]
        notes, _ = papers._structured_evidence_index(edited_package)
        assert any(
            note.evidence_refs == [historic["id"]] and "historical_only/excerpt:" in note.statement
            for note in notes
        )
        # Unread selection remains in the immutable snapshot and reference
        # inventory, but cannot enter the research evidence note index.
        assert not any(unread["id"] in note.evidence_refs for note in notes)
        labels = {
            row["source_ref"]: row["label"]
            for row in papers._source_reference_records(edited_package)
        }
        assert "historical version" in labels[historic["id"]]
        assert "current unread" in labels[unread["id"]]
        batches = papers._evidence_batches(edited_package)
        fields = [
            field
            for batch in batches
            for field in batch["fields"]
            if field["source_ref"] == historic["id"]
        ]
        assert fields and all(
            field["source_material_disposition"] == "historical_only" for field in fields
        )
        with patch.object(paper_scores, "_pdf_excerpts", return_value={}):
            score = paper_scores._context(
                {
                    "snapshot": edited_package,
                    "draft": {"claims": [{"evidence_refs": [historic["id"], unread["id"]]}]},
                },
                b"",
            )
        samples = {row["id"]: row for row in score["saved_research_excerpts"]}
        for source in (historic, unread):
            prefix = json.dumps({"source_material_disposition": _scope(source)})[:-1]
            assert samples[source["id"]]["data_excerpt"].startswith(prefix)
        inventory = {row["id"]: row for row in score["saved_research_source_inventory"]}
        assert inventory[historic["id"]]["source_material_disposition"] == "historical_only"
        with patch.object(
            research_supplied_evidence, "_fetch_url", return_value=(raw_b, "text/plain", URL_B)
        ) as fetch:
            second = _compile(path, record, new[0])
            assert second["status"] == "retrieved"
            assert _verify(path, record, new[0], second)
            fetch.assert_called_once()
        assert first["content_sha256"] != second["content_sha256"]
        assert first["snapshot_path"] != second["snapshot_path"]
        _activate(record, new, [second])
        activated_package, _ = _paper_snapshot(path, record)
        activated = _paper_uploads(activated_package)
        assert len(activated) == 2
        assert len({row["id"] for row in activated}) == 2
        assert next(row for row in activated if _scope(row) == "historical_only") == historic
        matched = next(row for row in activated if _scope(row) == "prior_read_matches_selection")
        assert matched["data"] == second
        assert _raw(path, first) == raw_a
        assert _raw(path, second) == raw_b
        assert record["steps"][0]["provider_input_audit"] == audit
        assert _wire(record["steps"][0]["provider_input_audit"]) == old_wire
        assert record["calls_used"] == 1
        historical = research_source_versions.as_of_rows(record, old_context)
        assert historical == [first]
        forged = {
            **old_context,
            "source_material_generation": research_source_versions.wire_reference(record),
        }
        assert old_passage not in research_source_quality.passage_permissions(forged, record=record)
        assert old_passage not in research_source_quality.passage_permissions(
            old_context, record=record
        )
        assert old_passage in research_source_quality.passage_permissions(
            old_context, record=record, historical=True
        )
        view = research_source_projection.source_quality_view([record])
        historic_rows = [
            row for row in view["rows"] if row["content_sha256"] == first["content_sha256"]
        ]
        assert historic_rows
        assert any(old_passage in (row["cited_passage_ids"] or []) for row in historic_rows)
        assert all(row["current_use_status"] != "eligible" for row in historic_rows)

        # Native disabled/removal selection transitions retain earlier bytes.
        project_evidence.set_enabled(str(path), link["id"], False)
        assert _selection(path) == []
        _activate(record, [], [])
        assert research_source_versions.current_rows(record) == []
        project_evidence.set_enabled(str(path), link["id"], True)
        reenabled = _selection(path)
        with patch.object(
            research_supplied_evidence, "_fetch_url", side_effect=AssertionError("unexpected fetch")
        ) as fetch:
            reused = research_source_versions.reuse_rows(record, reenabled)
            assert reused == [second]
            assert _verify(path, record, reenabled[0], reused[0])
            _activate(record, reenabled, reused)
            fetch.assert_not_called()
        project_evidence.remove_evidence(str(path), link["id"])
        _activate(record, _selection(path), [])
        assert research_source_versions.current_rows(record) == []
        assert _raw(path, first) == raw_a and _raw(path, second) == raw_b
        removed_package, _ = _paper_snapshot(path, record)
        removed = _paper_uploads(removed_package)
        assert len(removed) == 2
        assert all(_scope(row) == "historical_only" for row in removed)
        assert {row["id"] for row in removed} == {row["id"] for row in activated}
        assert original_package["sources"][-1] == original_source[0]
        assert papers._validate_frozen_snapshot(original_package, record["project_id"])[1] == (
            original_digest
        )
        assert old_receipt in record["source_material_versions"]["generations"]
        member = _save_fixture(path, record)
        original_session_bytes = (path / member).read_bytes()

        # The publication snapshot embeds the full source history. A copy
        # must not silently rehash a package containing corrupted receipts.
        from paper_scores import _fixture_pdf, project_judgment

        package = {
            "schema": "sigma-paper-evidence-v2",
            "project_id": record["project_id"],
            "sources": [
                {"id": f"session:{record['id']}", "kind": "session", "data": deepcopy(record)},
                *[row for row in removed_package["sources"] if row["kind"] == "project"],
                *removed,
            ],
        }
        # Exercise the real legacy guide-parent binding as well as the outer hash.
        parent_digest = hashlib.sha256(papers._json(package)).hexdigest()
        package["editorial_guide"] = editorial_guide.frozen_snapshot()
        package["editorial_guide_source_snapshot_sha256"] = parent_digest
        _, digest = papers._validate_frozen_snapshot(package, record["project_id"])
        papers._store_frozen_snapshot(str(path), package, digest)
        paper_id = "a" * 32
        anchor = "The recorded premise remains conditional."
        pdf = _fixture_pdf([anchor])
        papers._save(
            str(path),
            {
                "schema_version": 1,
                "paper_id": paper_id,
                "project_id": record["project_id"],
                "created_at": "2026-11-01T00:00:00+00:00",
                "snapshot_sha256": digest,
                "snapshot": package,
                "draft": {
                    "title": "Recorded premise",
                    "claims": [{"evidence_refs": [row["id"] for row in removed]}],
                },
                "generation": {},
                "validation_warnings": [],
            },
            pdf,
        )
        archived_paper = papers._read_one(str(path), paper_id)
        packet = paper_scores._project_context(archived_paper, pdf)
        instructions = paper_scores._project_instructions(archived_paper)
        assert instructions.count(package["editorial_guide"]["markdown"]) == 1
        assert "prior_read_matches_selection" in instructions
        assert packet["editorial_guide_lineage"]["sha256"] == package["editorial_guide"]["sha256"]
        assert packet["saved_research_evidence_sampled"]
        assert packet["commissioned_intent"]["problem"] == record["problem"]
        scoped_inventory = {
            row["id"]: row.get("source_material_disposition")
            for row in packet["saved_research_source_inventory"]
        }
        assert all(scoped_inventory[row["id"]] == "historical_only" for row in removed)
        page_text = packet["pdf"]["pages"][0]["text"]
        score = paper_scores._make_project_score(
            project_judgment(
                status="conditional",
                problem=record["problem"],
                anchor=anchor,
                anchor_offset=page_text.index(anchor),
            ),
            archived_paper["pdf_sha256"],
            packet,
            instructions,
        )
        projected = paper_scores._save_score(str(path), paper_id, score)
        assert projected["editorial_assessment"]["disposition"] == "useful_partial"
        assert paper_scores.quality_eligible(projected)
        assert "evaluation_receipt" not in projected

        # The archive and exact restore must retain every raw version and the
        # original compressed provider body, including a literal original UUID.
        payload = json.loads(project_transfer.export_project(path))
        decoded = project_transfer.decode_bundle(payload)
        assert decoded[first["snapshot_path"] + ".bin"] == raw_a
        assert decoded[second["snapshot_path"] + ".bin"] == raw_b
        # V4 portable JSON embeds parsed values and normalizes whitespace/key
        # order on decode; require exact content and original wire/raw bytes.
        assert json.loads(decoded[member]) == json.loads(original_session_bytes)
        assert json.loads(decoded[member])["steps"][0]["provider_input_audit"] == audit
        restored = root / "restore.sigma"
        project_transfer.import_project(payload, restored, independent=False)
        restored_record = json.loads((restored / member).read_text(encoding="utf-8"))
        assert restored_record["id"] == record["id"]
        assert restored_record["source_material_versions"] == record["source_material_versions"]
        assert _raw(restored, first) == raw_a
        assert _wire(restored_record["steps"][0]["provider_input_audit"]) == old_wire
        assert papers.get_paper(str(restored), paper_id)["score"] == projected
        assert papers.get_pdf(str(restored), paper_id) == pdf

        independent = root / "copy.sigma"
        project_transfer.import_project(payload, independent, independent=True)
        assert inspect_project(independent).project.id != record["project_id"]
        members = list((independent / "research-sessions").glob("*.json"))
        assert len(members) == 1
        copied = json.loads(members[0].read_text(encoding="utf-8"))
        assert copied["id"] != record["id"]
        assert _wire(copied["steps"][0]["provider_input_audit"]) == old_wire
        originals = copied["source_material_versions"]["generations"]
        assert old_receipt in originals
        copied_raw = [
            item.read_bytes() for item in (independent / "artifacts/source_material").rglob("*.bin")
        ]
        assert raw_a in copied_raw and raw_b in copied_raw
        assert research_source_versions.current_rows(copied) == []
        assert research_source_versions.as_of_rows(copied, old_context) == [first]
        assert old_passage not in research_source_quality.passage_permissions(
            old_context, record=copied
        )
        assert old_passage in research_source_quality.passage_permissions(
            old_context, record=copied, historical=True
        )
        # As-of receipt paths remain immutable; reusable material must point
        # at the copy's local snapshot and pass the actual receipt verifier.
        copied_reuse = research_source_versions.reuse_rows(copied, old)
        assert len(copied_reuse) == 1
        local = copied_reuse[0]
        assert local["snapshot_path"] != first["snapshot_path"]
        assert copied["id"] in local["snapshot_path"]
        assert local["excerpt"] == first["excerpt"]
        assert local["excerpt_sha256"] == first["excerpt_sha256"]
        assert local["content_sha256"] == first["content_sha256"]
        assert _raw(independent, local) == raw_a
        assert research_supplied_evidence.verify_compiled_source(
            str(independent),
            copied["id"],
            research_source_versions.descriptor(first),
            local,
        )
        assert (path / member).read_bytes() == original_session_bytes
        copied_bundle = project_transfer.decode_bundle(
            json.loads(project_transfer.export_project(independent))
        )
        # Portable v4 uses the directory-style .snapshots namespace.
        prefix = "artifacts/generated_papers/.snapshots/"
        frozen = {
            name: zlib.decompress(raw)
            for name, raw in copied_bundle.items()
            if name.startswith(prefix) and name.endswith(".json.zlib")
        }
        assert len(frozen) == 1
        name, frozen_bytes = next(iter(frozen.items()))
        assert name == f"{prefix}{hashlib.sha256(frozen_bytes).hexdigest()}.json.zlib"
        frozen_package = json.loads(frozen_bytes)
        assert frozen_package["project_id"] == copied["project_id"]
        embedded = frozen_package["sources"][0]["data"]
        assert embedded["source_material_versions"] == record["source_material_versions"]
        assert research_source_versions.as_of_rows(embedded, old_context) == [first]
        assert _wire(embedded["steps"][0]["provider_input_audit"]) == old_wire
        assert _paper_uploads(frozen_package) == removed
        assert frozen_package["editorial_guide"] == package["editorial_guide"]
        parent = {
            key: value
            for key, value in frozen_package.items()
            if key not in {"editorial_guide", "editorial_guide_source_snapshot_sha256"}
        }
        assert (
            hashlib.sha256(papers._json(parent)).hexdigest()
            == (frozen_package["editorial_guide_source_snapshot_sha256"])
        )
        imported_paper = papers.get_paper(str(independent), paper_id)
        assert imported_paper["score_status"] == "stale"
        assert imported_paper["score"] is None
        assert (
            papers._read_one(str(independent), paper_id)["score"]["evaluation_receipt"]
            == (score["evaluation_receipt"])
        )
        assert papers.get_pdf(str(independent), paper_id) == pdf
        assert (
            papers._validate_frozen_snapshot(frozen_package, copied["project_id"])[1]
            == (imported_paper["snapshot_sha256"])
        )


def test_mid_session_source_import_replacement_and_integrity() -> None:
    """SM02/04/08/09: same-URL import identity, tamper and advisory gaps."""
    with TemporaryDirectory() as temp:
        path = Path(temp) / "import.sigma"
        initialize_project(path, "Explicit import", "Check the mathematical premise.")
        record = _record(path)
        research_source_versions.initialize(record)
        first_bytes = b"First mathematical premise, supplied in a verified import."
        second_bytes = b"Changed mathematical premise, explicitly imported at the same URL."
        with patch.object(
            research_supplied_evidence,
            "_fetch_url",
            return_value=(first_bytes, "text/plain", URL_A),
        ) as fetch:
            imported = research_supplied_evidence.import_link(str(path), URL_A)
            assert imported["status"] == "imported"
            old = _selection(path)
            first = _compile(path, record, old[0])
            assert first["status"] == "retrieved"
            fetch.assert_called_once()
        _activate(record, old, [first])
        with patch.object(
            research_supplied_evidence,
            "_fetch_url",
            return_value=(second_bytes, "text/plain", URL_A),
        ) as fetch:
            changed = research_supplied_evidence.import_link(
                str(path), URL_A, identifier=imported["entry"]["id"], expected_url=URL_A
            )
            assert changed["status"] == "imported"
            new = _selection(path)
            assert new[0]["id"] == old[0]["id"]
            assert new[0]["import_sha256"] != old[0]["import_sha256"]
            imported_package, _ = _paper_snapshot(path, record)
            imported_sources = _paper_uploads(imported_package)
            assert len(imported_sources) == 2
            pointer = next(row for row in imported_sources if _scope(row) == "current_unread")
            assert (
                pointer["source_material_scope"]["descriptor"]["import_sha256"]
                == (new[0]["import_sha256"])
            )
            assert not pointer["data"]["excerpt"]
            prior = next(row for row in imported_sources if _scope(row) == "historical_only")
            assert prior["data"] == first
            second = _compile(path, record, new[0])
            assert second["status"] == "retrieved"
            fetch.assert_called_once()
        _activate(record, new, [second])
        assert _raw(path, first) == first_bytes and _raw(path, second) == second_bytes
        assert first["snapshot_path"] != second["snapshot_path"]
        with patch.object(
            research_supplied_evidence, "_fetch_url", side_effect=AssertionError("refetch")
        ) as fetch:
            assert _verify(path, record, new[0], second)
            assert research_source_versions.reuse_rows(record, new) == [second]
            damaged = deepcopy(second)
            damaged["excerpt"] += " altered"
            assert not _verify(path, record, new[0], damaged)
            project_evidence._write(str(path), {second["snapshot_path"] + ".bin": b"tampered"})
            assert not _verify(path, record, new[0], second)
            failed = _compile(path, record, new[0])
            assert failed["status"] == "unavailable"
            assert failed["reason"] == "source_snapshot_integrity_failed"
            assert not failed.get("excerpt")
            fetch.assert_not_called()
        assert _raw(path, first) == first_bytes
        assert _raw(path, second) == b"tampered"
        # A different source can be unavailable without inventing an extract.
        project_evidence.edit_link(str(path), imported["entry"]["id"], URL_B, expected_url=URL_A)
        selection = _selection(path)
        with patch.object(
            research_supplied_evidence, "_fetch_url", side_effect=ValueError("access_denied")
        ):
            unavailable = _compile(path, record, selection[0])
        assert unavailable["status"] == "unavailable"
        gap = research_sessions._unavailable_source_material(unavailable)
        _activate(record, selection, [gap])
        readiness = research_source_quality.evidence_gap_advisory(record)
        assert readiness["mandatory"]["gap_count"] == 1
        assert not gap["excerpt"] and gap["excerpt_sha256"] is None
        assert (
            research_source_quality.lookup_saved_passages(record, query="mathematical premise")[
                "passages"
            ]
            == []
        )

        # The native mandatory size guard must reject rather than truncate.
        too_large = {"excerpt": "x" * 101}
        try:
            research_sessions._bounded_supplied_evidence([too_large], limit=100)
        except ValueError:
            pass
        else:
            raise AssertionError("Mandatory extract silently exceeded its limit")

        # A legacy extract with no raw snapshot cannot acquire new raw-byte
        # verification merely by being placed into an initialized history.
        legacy = _record(path)
        legacy_row = {**first, "snapshot_path": None}
        legacy_row.pop("source_version_key", None)
        legacy["uploaded_project_evidence"] = [legacy_row]
        legacy["supplied_evidence_compilation"]["sources"] = [legacy_row]
        legacy["supplied_evidence_compilation"]["total"] = 1
        research_source_versions.initialize(legacy)
        assert not _verify(path, legacy, old[0], legacy_row)
        rows = research_source_versions.current_rows(legacy)
        assert rows
        assert rows[0].get("snapshot_path") is None
        assert rows[0]["excerpt_sha256"] == legacy_row["excerpt_sha256"]
        assert not legacy["steps"]


def test_fresh_paper_preflight_rejects_corrupt_current_import() -> None:
    with TemporaryDirectory() as temp:
        path = Path(temp) / "paper-preflight.sigma"
        view = initialize_project(path, "Imported premise", "Compare two benign methods.")
        payload = b"A benign source describing the measurements and uncertainty."
        with patch.object(
            research_supplied_evidence, "_fetch_url", return_value=(payload, "text/plain", URL_A)
        ) as fetch:
            result = research_supplied_evidence.import_link(str(path), URL_A)
            assert result["status"] == "imported"
            fetch.assert_called_once()
        with patch.object(
            research_supplied_evidence, "_fetch_url", side_effect=AssertionError("paper fetch")
        ) as fetch:
            preflight = papers.preflight(str(path), expected_project_id=view.project.id)
            assert preflight["snapshot_sha256"]
            member = research_supplied_evidence._import_member(URL_A)
            project_evidence._write(str(path), {member: b"invalid import receipt"})
            try:
                papers.preflight(str(path), expected_project_id=view.project.id)
            except ProjectError as exc:
                assert "Current Source Material identity cannot be verified." in str(exc)
                assert "imported source failed its integrity check" in str(exc)
            else:
                raise AssertionError("Corrupt imported source admitted to paper preflight")
            assert project_evidence._read(str(path), member) == b"invalid import receipt"
            assert not papers.list_papers(str(path))
            fetch.assert_not_called()


if __name__ == "__main__":
    test_fresh_paper_preflight_rejects_corrupt_current_import()
    test_mid_session_source_lineage_transfer()
    test_mid_session_source_import_replacement_and_integrity()
