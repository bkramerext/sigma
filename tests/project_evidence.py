"""Project PDF evidence retention and paper provenance regression tests."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from sigma import papers, project_evidence, research_sessions, research_supplied_evidence
from sigma.context_optimization.wire_context import decode_context
from sigma.projects import ProjectError, initialize_project


def test_project_evidence_lifecycle() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "evidence.sigma"
        initialize_project(path, "Evidence", "What does the document establish?")
        pdf = b"%PDF-1.7 fake fixture"
        with patch.object(
            project_evidence, "_extract", return_value=(2, "[PDF page 1]\nClaim A", False)
        ):
            entry = project_evidence.add_evidence(str(path), "draft.pdf", pdf)
            same = project_evidence.add_evidence(str(path), "duplicate.pdf", pdf)
        assert entry == same
        assert entry["sha256"] == hashlib.sha256(pdf).hexdigest()
        assert len(project_evidence.list_evidence(str(path))) == 1
        assert project_evidence.get_pdf(str(path), entry["id"])[1] == pdf
        context = project_evidence.evidence_context(str(path))
        assert context[0]["filename"] == "draft.pdf"
        # The user-facing name is metadata, not a storage path. Retain long
        # publication filenames without imposing the former 120-char cap.
        long_name = "Long published document title " * 8 + "appendix.pdf"
        long_pdf = b"%PDF-1.7 long filename fixture"
        with patch.object(
            project_evidence, "_extract", return_value=(1, "[PDF page 1] Claim B", False)
        ):
            long_entry = project_evidence.add_evidence(str(path), long_name, long_pdf)
        assert long_entry["filename"] == long_name
        assert project_evidence.get_pdf(str(path), long_entry["id"])[1] == long_pdf
        assert any(
            row["filename"] == long_name for row in project_evidence.list_evidence(str(path))
        )
        project_evidence.remove_evidence(str(path), long_entry["id"])
        assert context[0]["id"] == "uploaded-pdf:" + entry["id"]
        assert "PDF page 1" in context[0]["excerpt"]
        assert "unverified" in context[0]["provenance"]
        paper, _ = papers._snapshot(str(path))
        sources = [item for item in paper["sources"] if item["kind"] == "uploaded_pdf"]
        assert len(sources) == 1
        assert sources[0]["id"] == context[0]["id"]
        project_evidence.remove_evidence(str(path), entry["id"])
        assert project_evidence.list_evidence(str(path)) == []


def test_project_collaborator_can_remove_another_users_source_material() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "shared-source.sigma"
        initialize_project(path, "Shared", "Test shared Source Material")
        with patch.object(project_evidence, "_extract", return_value=(1, "Document text", False)):
            attachment = project_evidence.add_evidence(
                str(path), "other-owner.pdf", b"%PDF-1.7 fixture"
            )
        # The uploader is a different person; authorized collaborators can
        # remove entries from this project just as they can edit them.
        assert attachment["uploaded_by"] is None
        member = SimpleNamespace(email="collaborator@example.org", role="member")
        with patch("sigma.cloud_auth.current_principal", return_value=member):
            project_evidence.remove_evidence(str(path), attachment["id"])
        assert project_evidence.list_evidence(str(path)) == []


def test_source_material_removal_rejects_guest() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "guest-source.sigma"
        initialize_project(path, "Guest", "Test read-only guest")
        with patch.object(project_evidence, "_extract", return_value=(1, "Document text", False)):
            attachment = project_evidence.add_evidence(
                str(path), "attached.pdf", b"%PDF-1.7 fixture"
            )
        guest = SimpleNamespace(email="guest@example.org", role="guest")
        with patch("sigma.cloud_auth.current_principal", return_value=guest):
            try:
                project_evidence.remove_evidence(str(path), attachment["id"])
            except ProjectError:
                pass
            else:
                raise AssertionError("Guest removed Source Material")
        assert len(project_evidence.list_evidence(str(path))) == 1


def test_project_evidence_validation() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "evidence.sigma"
        initialize_project(path, "Evidence", "PDF evidence")
        for name, data in (
            ("../outside.txt", b"%PDF-1.7 stub"),
            ("doc.pdf", b"not-a-pdf"),
            ("doc.pdf", b"%PDF-"),
        ):
            try:
                project_evidence.add_evidence(str(path), name, data)
            except ProjectError:
                pass
            else:
                raise AssertionError("Accepted invalid PDF evidence")
        with patch.object(project_evidence, "_extract", return_value=(1, "", False)):
            try:
                project_evidence.add_evidence(str(path), "blank.pdf", b"%PDF-1.7")
            except ProjectError:
                pass
            else:
                raise AssertionError("Accepted unreadable PDF evidence")


def test_compiled_evidence_is_never_silently_clipped() -> None:
    source = {
        "id": "uploaded-link:one",
        "excerpt": "A" * research_sessions.MAX_SUPPLIED_EVIDENCE_CHARACTERS,
    }
    assert research_sessions._bounded_supplied_evidence([source]) == [source]
    try:
        research_sessions._bounded_supplied_evidence([source, {"id": "two", "excerpt": "B"}])
    except ValueError as exc:
        assert "2,000,000" in str(exc)
    else:
        raise AssertionError("Oversized source material was silently clipped")


def test_large_source_corpus_dispatch_projection() -> None:
    from sigma import research_source_quality

    rows = []
    for index in range(2):
        excerpt = ("Relevant source premise " * 15000)[:331884]
        digest = hashlib.sha256(excerpt.encode()).hexdigest()
        rows.append(
            {
                "id": f"uploaded-pdf:{index}",
                "kind": "file",
                "filename": f"source-{index}.pdf",
                "status": "retrieved",
                "excerpt": excerpt,
                "excerpt_sha256": digest,
                "content_sha256": hashlib.sha256(str(index).encode()).hexdigest(),
                "incomplete_extract": False,
            }
        )
    assert sum(len(row["excerpt"]) for row in rows) == 663768
    assert research_sessions._bounded_supplied_evidence(rows) == rows
    record = {
        "research_context_version": 3,
        "problem": "Relevant source premise",
        "uploaded_project_evidence": rows,
    }
    branch = {
        "current_question": "Relevant premise",
        "strategy_id": "one",
        "strategy_title": "One",
        "strategy_text": "Inspect evidence",
    }
    context = research_sessions._mandatory_dispatch_lower_bound(record, branch)
    assert all("excerpt" not in row for row in context["uploaded_project_evidence"])
    assert all(
        row["dispatch_access"] == "pointer_only_original_not_supplied"
        for row in context["uploaded_project_evidence"]
    )
    context["supplied_evidence_policy"] = "Use exact saved evidence."
    research_sessions._seed_large_source_passages(record, context)
    passages = context["retrieved_source_passages"]
    assert passages
    assert research_source_quality.passage_permissions(context, record=record) == {
        row["id"] for row in passages
    }
    assert research_sessions._json_bytes(context) < research_sessions.MAX_AGENT_CONTEXT_BYTES
    assert record["uploaded_project_evidence"] == rows
    source = rows[0]
    target = (
        f"source-extract:{source['id']}:{source['content_sha256']}:"
        f"{source['excerpt_sha256']}:320000"
    )
    result = research_source_quality.lookup_saved_passages(record, query=target)
    assert result["status"] == "available"
    assert result["passages"][0]["text"] == source["excerpt"][320000:321600]


def test_pdf_extraction_covers_every_page() -> None:
    class TextPage:
        def __init__(self, text: str) -> None:
            self.text = text

        def get_text_range(self) -> str:
            return self.text

        def close(self) -> None:
            pass

    class Page:
        def __init__(self, number: int) -> None:
            self.number = number

        def get_textpage(self) -> TextPage:
            return TextPage(f"Unique premise on page {self.number + 1}: " + "x" * 2000)

        def close(self) -> None:
            pass

    class Document:
        def __len__(self) -> int:
            return 50

        def __getitem__(self, number: int) -> Page:
            return Page(number)

        def close(self) -> None:
            pass

    with patch.object(project_evidence.pypdfium2, "PdfDocument", return_value=Document()):
        pages, text, incomplete = project_evidence._extract(b"%PDF-1.7 fixture")
    assert pages == 50 and not incomplete
    assert "Unique premise on page 1" in text
    assert "Unique premise on page 50" in text


def test_attachment_snapshot_survives_source_removal() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "attached.sigma"
        initialize_project(path, "Attached", "Inspect the premise")
        pdf = b"%PDF-1.7 fixture source"
        with patch.object(
            project_evidence, "_extract", return_value=(1, "[PDF page 1]\nPremise A", False)
        ):
            attached = project_evidence.add_evidence(str(path), "source.pdf", pdf)
            compiled = research_supplied_evidence.compile_entry(
                str(path),
                {
                    "id": "uploaded-pdf:" + attached["id"],
                    "sha256": attached["sha256"],
                    "filename": attached["filename"],
                },
                "11111111-1111-4111-8111-111111111111",
            )
        assert compiled["status"] == "retrieved"
        project_evidence.remove_evidence(str(path), attached["id"])
        assert project_evidence._read(str(path), compiled["snapshot_path"]) == pdf


def test_link_snapshot_survives_resume() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "linked.sigma"
        initialize_project(path, "Linked evidence", "Inspect the supplied claim")
        link = project_evidence.add_link(str(path), "https://example.org/evidence.txt")
        entry = {"id": "uploaded-link:" + link["id"], "url": link["url"]}
        session_id = "11111111-1111-4111-8111-111111111111"
        with patch.object(
            research_supplied_evidence,
            "_fetch_url",
            return_value=(b"Claim A is supplied.", "text/plain", link["url"]),
        ) as fetch:
            first = research_supplied_evidence.compile_entry(str(path), entry, session_id)
            second = research_supplied_evidence.compile_entry(str(path), entry, session_id)
        assert fetch.call_count == 1
        assert first["status"] == second["status"] == "retrieved"
        assert first["content_sha256"] == second["content_sha256"]
        assert first["excerpt"] == "Claim A is supplied."
        assert project_evidence._read(str(path), first["snapshot_path"] + ".bin") == (
            b"Claim A is supplied."
        )
        project_evidence.remove_evidence(str(path), link["id"])
        with patch(
            "sigma.api.export_project_view",
            return_value={
                "project": {
                    "id": "paper-project",
                    "investigation_type": "default",
                    "strategies": [],
                },
                "research_sessions": [
                    {
                        "id": session_id,
                        "created_at": "2026-01-01T00:00:00+00:00",
                        "supplied_evidence_compilation": {
                            "status": "completed",
                            "sources": [first],
                        },
                    }
                ],
            },
        ):
            package, _ = papers._snapshot(str(path))
        source = next(item for item in package["sources"] if item["id"] == entry["id"])
        assert source["data"]["excerpt"] == "Claim A is supplied."
        assert source["data"]["content_sha256"] == first["content_sha256"]


def test_verify_legacy_link_snapshot_read_only() -> None:
    sm = research_supplied_evidence
    session = "11111111-1111-4111-8111-111111111111"
    with TemporaryDirectory() as temporary:
        for extension in (".sigma", ".json"):
            path = str(Path(temporary) / ("legacy" + extension))
            initialize_project(Path(path), "Legacy source", "Inspect supplied evidence")
            url = "https://example.org/legacy.txt"
            link = project_evidence.add_link(path, url)
            entry = {"id": "uploaded-link:" + link["id"], "url": url}
            with patch.object(
                sm, "_fetch_url", return_value=(b"Original legacy premise.", "text/plain", url)
            ):
                row = sm.compile_entry(path, entry, session)
            assert row["status"] == "retrieved"
            stem = row["snapshot_path"]
            original = {
                stem + suffix: project_evidence._read(path, stem + suffix)
                for suffix in (".bin", ".json")
            }
            with (
                patch.object(sm, "_fetch_url") as fetch,
                patch.object(sm, "read_link") as extract,
                patch.object(project_evidence, "_write", wraps=project_evidence._write) as write,
            ):
                assert sm.verify_legacy_link_snapshot(path, session, row) == "verified"
                write.assert_not_called()
                for bad in (
                    {**row, "content_sha256": "0" * 64},
                    {**row, "excerpt": "Changed excerpt"},
                    {**row, "snapshot_path": stem + "/foreign"},
                    {**row, "resolved_url": url + "/different"},
                ):
                    try:
                        sm.verify_legacy_link_snapshot(path, session, bad)
                    except ValueError as exc:
                        assert str(exc) == "source_snapshot_integrity_failed"
                    else:
                        raise AssertionError("Invalid legacy identity accepted")
                for suffix in (".bin", ".json"):
                    member = stem + suffix
                    project_evidence._write(path, {member: None})
                    try:
                        sm.verify_legacy_link_snapshot(path, session, row)
                    except ValueError as exc:
                        assert str(exc) == "source_snapshot_integrity_failed"
                    else:
                        raise AssertionError("Incomplete legacy snapshot accepted")
                    project_evidence._write(path, {member: original[member]})
                project_evidence._write(path, dict.fromkeys(original))
                assert sm.verify_legacy_link_snapshot(path, session, row) == "missing"
                assert (
                    sm.verify_legacy_link_snapshot(path, session, {**row, "snapshot_path": None})
                    == "missing"
                )
                fetch.assert_not_called()
                extract.assert_not_called()
            assert all(project_evidence._read(path, member) is None for member in original)


def test_damaged_frozen_link_snapshot_is_not_refetched() -> None:
    from sigma import research_source_quality

    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "damaged.sigma"
        initialize_project(path, "Damaged snapshot", "Inspect the supplied claim")
        link = project_evidence.add_link(str(path), "https://example.org/evidence.txt")
        entry = {"id": "uploaded-link:" + link["id"], "url": link["url"]}
        for index, suffix in enumerate((".bin", ".json"), 1):
            session_id = f"11111111-1111-4111-8111-{index:012d}"
            with patch.object(
                research_supplied_evidence,
                "_fetch_url",
                return_value=(b"Original premise", "text/plain", link["url"]),
            ) as fetch:
                first = research_supplied_evidence.compile_entry(str(path), entry, session_id)
                assert first["status"] == "retrieved"
                member = first["snapshot_path"] + suffix
                # One missing member or mismatched bytes is a damaged checkpoint.
                replacement = b"Changed bytes" if suffix == ".bin" else None
                project_evidence._write(str(path), {member: replacement})
                failed = research_supplied_evidence.compile_entry(str(path), entry, session_id)
                fetch.assert_called_once()
            assert failed["status"] == failed["retrieval_status"] == "unavailable"
            assert failed["reason"] == "source_snapshot_integrity_failed"
            assert failed["excerpt"] == ""
            assert project_evidence._read(str(path), member) == replacement
            stage: dict = {}
            research_source_quality.record_source_failure(stage, failed, recorded_at="recorded")
            assert stage["failure_history"][0]["cause"] == "source_snapshot_integrity_failed"


def test_concurrent_link_compilation_preserves_first_committed_snapshot() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "concurrent.sigma"
        initialize_project(path, "Concurrent snapshot", "Inspect the supplied claim")
        link = project_evidence.add_link(str(path), "https://example.org/evidence.txt")
        entry = {"id": "uploaded-link:" + link["id"], "url": link["url"]}
        session_id = "11111111-1111-4111-8111-111111111111"

        def interleaved_fetch(_url: str):
            # Simulate a second caller completing after the first cache miss
            # but before the first caller returns from transport.
            with patch.object(
                research_supplied_evidence,
                "_fetch_url",
                return_value=(b"First committed premise", "text/plain", link["url"]),
            ):
                winner = research_supplied_evidence.compile_entry(str(path), entry, session_id)
            assert winner["excerpt"] == "First committed premise"
            return b"Competing premise", "text/plain", link["url"]

        with patch.object(research_supplied_evidence, "_fetch_url", side_effect=interleaved_fetch):
            result = research_supplied_evidence.compile_entry(str(path), entry, session_id)
        assert result["excerpt"] == "First committed premise"
        assert result["content_sha256"] == hashlib.sha256(b"First committed premise").hexdigest()
        member = result["snapshot_path"] + ".json"
        raw = project_evidence._read(str(path), member)
        assert raw is not None
        saved = json.loads(raw)
        saved["import_metadata"] = {
            "status": "unavailable",
            "excerpt": "Injected text",
            "excerpt_sha256": "injected",
            "content_sha256": "injected",
            "resolved_url": "https://example.org/wrong.txt",
            "extraction_quality": {"state": "inadequate"},
            "requested_url": link["url"],
        }
        project_evidence._write(str(path), {member: json.dumps(saved).encode()})
        with patch.object(research_supplied_evidence, "_fetch_url") as fetch:
            restored = research_supplied_evidence.compile_entry(str(path), entry, session_id)
            fetch.assert_not_called()
        assert restored["status"] == "retrieved"
        assert restored["excerpt"] == result["excerpt"]
        assert restored["excerpt_sha256"] == result["excerpt_sha256"]
        assert restored["content_sha256"] == result["content_sha256"]
        assert restored["resolved_url"] == link["url"]
        assert restored["requested_url"] == link["url"]
        assert restored["extraction_quality"]["state"] == "adequate"


def test_versioned_source_reuse_replacement_and_integrity() -> None:
    sm = research_supplied_evidence
    session = "11111111-1111-4111-8111-111111111111"
    with TemporaryDirectory() as temporary:
        path = str(Path(temporary) / "versioned.sigma")
        initialize_project(Path(path), "Versioned source", "Inspect supplied evidence")
        url = "https://example.org/evidence.txt"
        link = project_evidence.add_link(path, url)
        entry = {"id": "uploaded-link:" + link["id"], "url": url}
        descriptor = sm.source_descriptor(path, entry)
        key = sm.source_version_key(descriptor)
        with patch.object(
            sm, "_fetch_url", return_value=(b"First verified premise.", "text/plain", url)
        ) as fetch:
            first = sm.compile_entry(path, {**entry, **descriptor}, session, version_key=key)
            fetch.assert_called_once_with(url)
        assert first["status"] == "retrieved", first
        assert sm.verify_compiled_source(path, session, descriptor, first)
        # Transfer preserves original receipt bytes while materializing a
        # destination-local snapshot path.
        other_session = "33333333-3333-4333-8333-333333333333"
        other_snapshot = first["snapshot_path"].replace(session, other_session)
        project_evidence._write(
            path,
            {
                other_snapshot + suffix: project_evidence._read(
                    path, first["snapshot_path"] + suffix
                )
                for suffix in (".json", ".bin")
            },
        )
        assert sm.verify_compiled_source(
            path, other_session, descriptor, {**first, "snapshot_path": other_snapshot}
        )
        with patch.object(sm, "_fetch_url") as fetch, patch.object(sm, "read_link") as extract:
            assert sm.compile_entry(path, descriptor, session, version_key=key) == first
            fetch.assert_not_called()
            extract.assert_not_called()
        with patch.object(
            sm, "_fetch_url", return_value=(b"Second verified premise.", "text/plain", url)
        ):
            assert (
                sm.import_link(path, url, identifier=link["id"], expected_url=url)["status"]
                == "imported"
            )
        replacement = sm.source_descriptor(path, entry)
        new_key = sm.source_version_key(replacement)
        assert new_key != key
        with patch.object(sm, "_fetch_url") as fetch:
            second = sm.compile_entry(path, replacement, session, version_key=new_key)
            fetch.assert_not_called()
        assert second["excerpt"] == "Second verified premise."
        assert second["snapshot_path"] != first["snapshot_path"]
        assert sm.verify_compiled_source(path, session, descriptor, first)
        assert sm.verify_compiled_source(path, session, replacement, second)
        with patch.object(
            sm, "_fetch_url", return_value=(b"Second verified premise.", "text/plain", url)
        ):
            sm.import_link(path, url, identifier=link["id"], expected_url=url)
        assert sm.source_descriptor(path, entry) == replacement
        with patch.object(
            sm, "_fetch_url", return_value=(b"Third verified premise.", "text/plain", url)
        ):
            sm.import_link(path, url, identifier=link["id"], expected_url=url)
        # A stale descriptor without a committed receipt cannot silently acquire
        # different imported content under its old key.
        stale = sm.compile_entry(
            path, replacement, "22222222-2222-4222-8222-222222222222", version_key=new_key
        )
        assert stale["reason"] == "source_descriptor_changed"
        assert stale["excerpt"] == ""
        forged = {**second, "excerpt": "Forged premise"}
        forged["excerpt_sha256"] = hashlib.sha256(forged["excerpt"].encode()).hexdigest()
        assert not sm.verify_compiled_source(path, session, replacement, forged)
        project_evidence._write(path, {second["snapshot_path"] + ".bin": b"corrupt"})
        assert not sm.verify_compiled_source(path, session, replacement, second)
        with patch.object(sm, "_fetch_url") as fetch:
            invalid = sm.compile_entry(path, replacement, session, version_key=new_key)
            fetch.assert_not_called()
        assert invalid["reason"] == "source_snapshot_integrity_failed"
        assert sm.verify_compiled_source(path, session, descriptor, first)


def test_versioned_pdf_and_failed_link_retry() -> None:
    sm = research_supplied_evidence
    session = "11111111-1111-4111-8111-111111111111"
    with TemporaryDirectory() as temporary:
        path = str(Path(temporary) / "versioned.sigma")
        initialize_project(Path(path), "Versioned source", "Inspect supplied evidence")
        raw = b"%PDF-1.7 fixture"
        with patch.object(
            project_evidence, "_extract", return_value=(1, "Verified PDF premise.", False)
        ) as extract:
            pdf = project_evidence.add_evidence(path, "paper.pdf", raw)
            descriptor = sm.source_descriptor(
                path, {"id": "uploaded-pdf:" + pdf["id"], "sha256": pdf["sha256"]}
            )
            key = sm.source_version_key(descriptor)
            first = sm.compile_entry(path, descriptor, session, version_key=key)
            assert first["status"] == "retrieved", first
            before = extract.call_count
            project_evidence.remove_evidence(path, pdf["id"])
            assert sm.compile_entry(path, descriptor, session, version_key=key) == first
            assert extract.call_count == before
        assert sm.verify_compiled_source(path, session, descriptor, first)
        link = project_evidence.add_link(path, "https://example.org/retry.txt")
        descriptor = sm.source_descriptor(
            path, {"id": "uploaded-link:" + link["id"], "url": link["url"]}
        )
        key = sm.source_version_key(descriptor)
        with patch.object(sm, "_fetch_url_once", side_effect=ValueError("http_403")) as fetch:
            failed = sm.compile_entry(path, descriptor, session, version_key=key)
            fetch.assert_called_once()
        assert failed["reason"] == "http_403"
        assert failed["excerpt"] == "" and failed["snapshot_path"] is None
        with (
            patch.object(
                sm,
                "_fetch_url_once",
                side_effect=[
                    ValueError("incomplete_http_document"),
                    (b"Recovered verified premise.", "text/plain", link["url"]),
                ],
            ) as fetch,
            patch.object(sm.time, "sleep") as sleep,
        ):
            ready = sm.compile_entry(path, descriptor, session, version_key=key)
            assert fetch.call_count == 2 and sleep.call_count == 1
        assert ready["status"] == "retrieved"
        assert sm.verify_compiled_source(path, session, descriptor, ready)


def test_versioned_publication_interruption_and_corrupt_pairs() -> None:
    sm = research_supplied_evidence
    session = "11111111-1111-4111-8111-111111111111"
    with TemporaryDirectory() as temporary:
        for extension in (".sigma", ".json"):
            path = str(Path(temporary) / ("atomic" + extension))
            initialize_project(Path(path), "Atomic source", "Inspect supplied evidence")
            url = "https://example.org/atomic.txt"
            link = project_evidence.add_link(path, url)
            descriptor = sm.source_descriptor(
                path, {"id": "uploaded-link:" + link["id"], "url": url}
            )
            key = sm.source_version_key(descriptor)
            stem = sm._version_snapshot(session, descriptor, key)
            response = (b"Atomic verified premise.", "text/plain", url)
            if extension == ".sigma":
                # Fail exactly at the publish boundary, after both staged
                # files have been written; no canonical member may appear.
                interruption = patch.object(sm.os, "rename", side_effect=OSError("interrupted"))
            else:
                from sigma import project_bundle

                interruption = patch.object(
                    project_bundle, "_publish_members", side_effect=OSError("interrupted")
                )
            with patch.object(sm, "_fetch_url", return_value=response), interruption:
                failed = sm.compile_entry(path, descriptor, session, version_key=key)
            assert failed["reason"] == "source_snapshot_integrity_failed", failed
            assert project_evidence._read(path, stem + ".bin") is None
            assert project_evidence._read(path, stem + ".json") is None
            # Explicit Resume can retry an uncommitted version normally.
            with patch.object(sm, "_fetch_url", return_value=response) as fetch:
                ready = sm.compile_entry(path, descriptor, session, version_key=key)
                fetch.assert_called_once()
            assert sm.verify_compiled_source(path, session, descriptor, ready)
            # Actual storage-layer failure must not be downgraded to an
            # advisory missing-document result by the acquisition caller.
            with (
                patch.object(project_evidence, "_read", side_effect=ProjectError("storage error")),
                patch.object(sm, "_fetch_url") as fetch,
            ):
                blocked = sm.compile_entry(path, descriptor, session, version_key=key)
                fetch.assert_not_called()
            assert blocked["reason"] == "source_snapshot_integrity_failed"
            if extension == ".sigma":
                member = Path(path) / (stem + ".bin")
                original = member.read_bytes()
                member.unlink()
                member.symlink_to(member.with_name("source.json"))
                with patch.object(sm, "_fetch_url") as fetch:
                    blocked = sm.compile_entry(path, descriptor, session, version_key=key)
                    fetch.assert_not_called()
                assert blocked["reason"] == "source_snapshot_integrity_failed"
                member.unlink()
                member.write_bytes(original)
            with patch.object(sm, "_fetch_url") as fetch, patch.object(sm, "read_link") as extract:
                assert sm.compile_entry(path, descriptor, session, version_key=key) == ready
                fetch.assert_not_called()
                extract.assert_not_called()
            # A committed pair with either member missing is a genuine
            # integrity failure, not an interrupted unpublished acquisition.
            for suffix in (".bin", ".json"):
                saved = project_evidence._read(path, stem + suffix)
                assert saved is not None
                project_evidence._write(path, {stem + suffix: None})
                with (
                    patch.object(sm, "_fetch_url") as fetch,
                    patch.object(sm, "read_link") as extract,
                ):
                    blocked = sm.compile_entry(path, descriptor, session, version_key=key)
                    fetch.assert_not_called()
                    extract.assert_not_called()
                assert blocked["reason"] == "source_snapshot_integrity_failed"
                assert not sm.verify_compiled_source(path, session, descriptor, ready)
                project_evidence._write(path, {stem + suffix: saved})
                assert sm.verify_compiled_source(path, session, descriptor, ready)


def test_unreadable_link_is_retried_without_caching_failure() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "retry.sigma"
        initialize_project(path, "Retry", "Inspect the source")
        link = project_evidence.add_link(str(path), "https://example.org/retry.txt")
        entry = {"id": "uploaded-link:" + link["id"], "url": link["url"]}
        with patch.object(
            research_supplied_evidence,
            "_fetch_url",
            side_effect=[
                (b"", "text/plain", link["url"]),
                (b"Recovered premise", "text/plain", link["url"]),
            ],
        ) as fetch:
            first = research_supplied_evidence.compile_entry(
                str(path), entry, "11111111-1111-4111-8111-111111111111"
            )
            second = research_supplied_evidence.compile_entry(
                str(path), entry, "11111111-1111-4111-8111-111111111111"
            )
        assert first["status"] == "unavailable"
        assert second["status"] == "retrieved"
        assert fetch.call_count == 2


def test_denied_link_retains_failure_cause_without_caching() -> None:
    from sigma import research_source_quality

    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "denied.sigma"
        initialize_project(path, "Denied", "Inspect the source")
        link = project_evidence.add_link(str(path), "https://example.org/denied.txt")
        entry = {"id": "uploaded-link:" + link["id"], "url": link["url"]}
        session_id = "11111111-1111-4111-8111-111111111111"
        with patch.object(
            research_supplied_evidence,
            "_fetch_url",
            side_effect=[ValueError("http_403"), (b"Recovered text", "text/plain", link["url"])],
        ) as fetch:
            failed = research_supplied_evidence.compile_entry(str(path), entry, session_id)
            assert failed["status"] == failed["retrieval_status"] == "unavailable"
            assert failed["reason"] == "http_403"
            assert failed["extraction_quality"]["state"] == "unknown"
            stage: dict = {}
            research_source_quality.record_source_failure(stage, failed, recorded_at="recorded")
            assert stage["failure_history"][0]["cause"] == "http_403"
            assert stage["failure_history"][0]["retrieval_status"] == "unavailable"
            assert (
                project_evidence._read(
                    str(path), f"artifacts/source_material/snapshots/{session_id}/{link['id']}.json"
                )
                is None
            )
            recovered = research_supplied_evidence.compile_entry(str(path), entry, session_id)
            assert recovered["status"] == "retrieved"
            assert fetch.call_count == 2

    for reason, expected in (
        ("http_401", "http_401"),
        ("http_404", "http_404"),
        ("http_410", "http_410"),
        ("http_429", "http_429"),
        ("http_503", "http_503"),
        ("timed out", "evidence_fetch_deadline"),
        ("unsupported_media_type", "unsupported_media_type"),
        ("imported_source_integrity_failed", "imported_source_integrity_failed"),
        ("http_403 arbitrary private detail", "retrieval_unavailable"),
    ):
        stage = {}
        research_source_quality.record_source_failure(
            stage, {"status": "unavailable", "reason": reason}, recorded_at="recorded"
        )
        assert stage["failure_history"][0]["cause"] == expected


def test_link_rejects_invalid_utf8() -> None:
    result = research_supplied_evidence.read_link(
        "https://example.org/binary.txt",
        (b"\xff\xfe", "text/plain", "https://example.org/binary.txt"),
    )
    assert result["status"] == "unavailable"
    assert result["reason"]


def test_link_policy_allows_http_and_rejects_unsafe_targets() -> None:
    import socket

    from sigma import research_reference_content

    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "urls.sigma"
        initialize_project(path, "URLs", "Validate linked sources")
        with patch("sigma.reference_titles.domain_status", return_value="valid"):
            link = project_evidence.add_link(str(path), "http://example.org/source.txt")
        assert link["url"] == "http://example.org/source.txt"
        assert link["enabled"] is True
        with patch("sigma.reference_titles.domain_status", return_value="invalid"):
            try:
                project_evidence.add_link(str(path), "https://nxdomain.invalid/source.txt")
            except ProjectError as exc:
                assert "Website could not be found" in str(exc)
            else:
                raise AssertionError("Accepted a definitively invalid Source Material host")

    try:
        research_reference_content._public_endpoint("http://example.org/source.txt")
    except ValueError:
        pass
    else:
        raise AssertionError("Research Standards' HTTPS-only endpoint was weakened")
    with patch(
        "sigma.research_reference_content.socket.getaddrinfo",
        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 80))],
    ):
        host, _, port, _, _ = research_reference_content._public_endpoint(
            "http://example.org/source.txt", allow_http=True
        )
    assert host == "example.org" and port == 80


def test_enable_disable_and_edit_applies_to_future_session_inputs() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "source-toggles.sigma"
        initialize_project(path, "Source toggles", "Research only enabled premises")
        with patch("sigma.reference_titles.domain_status", return_value="valid"):
            link = project_evidence.add_link(str(path), "http://example.org/a.txt")
        with patch.object(
            project_evidence,
            "_extract",
            return_value=(1, "[PDF page 1] Premise", False),
        ):
            file = project_evidence.add_evidence(str(path), "source.pdf", b"%PDF-1.7 fixture")
        assert len(project_evidence.evidence_context(str(path))) == 2
        assert project_evidence.has_enabled_evidence(str(path))
        disabled_link = project_evidence.set_enabled(str(path), link["id"], False)
        disabled_file = project_evidence.set_enabled(str(path), file["id"], False)
        assert not disabled_link["enabled"] and not disabled_file["enabled"]
        assert not project_evidence.has_enabled_evidence(str(path))
        assert project_evidence.evidence_context(str(path)) == []
        assert not any(item["enabled"] for item in project_evidence.list_evidence(str(path)))
        with patch("sigma.reference_titles.domain_status", return_value="valid"):
            edited = project_evidence.edit_link(
                str(path), link["id"], "https://example.org/updated.txt"
            )
        assert edited["id"] == link["id"] and edited["enabled"] is False
        assert edited["url"] == "https://example.org/updated.txt"
        project_evidence.set_enabled(str(path), file["id"], True)
        context = project_evidence.evidence_context(str(path))
        assert len(context) == 1 and context[0]["filename"] == "source.pdf"
        project_evidence.set_enabled(str(path), link["id"], True)
        assert len(project_evidence.evidence_context(str(path))) == 2


def test_combined_enabled_capacity_and_retained_sources() -> None:
    with TemporaryDirectory() as temporary:
        path = str(Path(temporary) / "source-capacity.sigma")
        initialize_project(Path(path), "Capacity", "Preserve disabled premises")

        def rejected(operation, message: str) -> None:
            try:
                operation()
            except ProjectError as exc:
                assert message in str(exc), str(exc)
            else:
                raise AssertionError("Source Material capacity was not enforced")

        with (
            patch("sigma.reference_titles.domain_status", return_value="valid"),
            patch.object(project_evidence, "_extract", return_value=(1, "Document text", False)),
        ):
            links = [
                project_evidence.add_link(path, f"https://example.org/source-{index}")
                for index in range(19)
            ]
            pdf = b"%PDF-1.7 first"
            first = project_evidence.add_evidence(path, "first.pdf", pdf)
            assert project_evidence.add_evidence(path, "duplicate.pdf", pdf) == first
            rejected(
                lambda: project_evidence.add_evidence(path, "second.pdf", b"%PDF-1.7 second"),
                "20 enabled",
            )
            rejected(
                lambda: project_evidence.add_link(path, "https://example.org/overflow"),
                "20 enabled",
            )
            project_evidence.set_enabled(path, links[0]["id"], False)
            second = project_evidence.add_evidence(path, "second.pdf", b"%PDF-1.7 second")
            rejected(lambda: project_evidence.set_enabled(path, links[0]["id"], True), "20 enabled")
            project_evidence.set_enabled(path, first["id"], False)
            project_evidence.set_enabled(path, links[0]["id"], True)
            rejected(lambda: project_evidence.set_enabled(path, first["id"], True), "20 enabled")
            project_evidence.set_enabled(path, second["id"], False)
            project_evidence.set_enabled(path, first["id"], True)
            rows = project_evidence.list_evidence(path)
            assert len(rows) == 21
            assert sum(row["enabled"] for row in rows) == 20
            assert project_evidence.get_pdf(path, second["id"])[1] == b"%PDF-1.7 second"
            assert len(project_evidence.evidence_context(path)) == 20
            # Exercise retained-record protection separately from enabled capacity.
            project_evidence.set_enabled(path, first["id"], False)
            with patch.object(project_evidence, "MAX_RETAINED_FILES", len(rows)):
                rejected(
                    lambda: project_evidence.add_link(path, "https://example.org/overflow"),
                    "100 retained",
                )
                rejected(
                    lambda: project_evidence.add_evidence(path, "third.pdf", b"%PDF-1.7 third"),
                    "100 retained",
                )
                project_evidence.set_enabled(path, first["id"], True)
            assert len(project_evidence.list_evidence(path)) == 21


def test_distinct_source_material_additions_survive_and_duplicate_additions_collapse() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "concurrent-source.sigma"
        initialize_project(path, "Shared sources", "Research with collaborators")
        with patch("sigma.reference_titles.domain_status", return_value="valid"):
            first = project_evidence.add_link(str(path), "https://example.org/first")
            second = project_evidence.add_link(str(path), "https://example.org/second")
            duplicate = project_evidence.add_link(str(path), "https://example.org/first")
        assert duplicate["id"] == first["id"]
        assert {row["id"] for row in project_evidence.list_evidence(str(path))} == {
            first["id"],
            second["id"],
        }


def test_source_material_edit_rejects_overlap_but_accepts_unrelated_additions() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "source-edit-conflict.sigma"
        initialize_project(path, "Shared sources", "Research with collaborators")
        with patch("sigma.reference_titles.domain_status", return_value="valid"):
            first = project_evidence.add_link(str(path), "https://example.org/first")
            # A second collaborator can add an unrelated source during this edit.
            added = project_evidence.add_link(str(path), "https://example.org/other")
            changed = project_evidence.edit_link(
                str(path),
                first["id"],
                "https://example.org/revised",
                expected_url=first["url"],
            )
            assert changed["url"] == "https://example.org/revised"
            try:
                project_evidence.edit_link(
                    str(path),
                    first["id"],
                    "https://example.org/stale",
                    expected_url=first["url"],
                )
            except ProjectError as exc:
                assert "another collaborator" in str(exc)
            else:
                raise AssertionError("Overlapping Source Material edit was accepted")
        assert {row["id"] for row in project_evidence.list_evidence(str(path))} == {
            first["id"],
            added["id"],
        }
        assert (
            next(
                row for row in project_evidence.list_evidence(str(path)) if row["id"] == first["id"]
            )["url"]
            == changed["url"]
        )


def test_validated_link_import_survives_network_failure() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "imported.sigma"
        initialize_project(path, "Imported evidence", "Inspect the source")
        original = "https://example.org/blocked"
        mirror = "https://example.org/readable"
        with patch.object(
            research_supplied_evidence, "_fetch_url", side_effect=ValueError("http_403")
        ):
            failed = research_supplied_evidence.import_link(str(path), original)
        assert failed["status"] == "unavailable"
        assert not project_evidence.list_evidence(str(path))
        with patch.object(
            research_supplied_evidence,
            "_fetch_url",
            return_value=(b"Complete premise", "text/plain", mirror),
        ):
            imported = research_supplied_evidence.import_link(
                str(path), mirror, requested_url=original
            )
        assert imported["status"] == "imported"
        entry = {"id": "uploaded-link:" + imported["entry"]["id"], "url": mirror}
        with patch.object(
            research_supplied_evidence, "_fetch_url", side_effect=ValueError("http_403")
        ) as fetch:
            compiled = research_supplied_evidence.compile_entry(
                str(path), entry, "11111111-1111-4111-8111-111111111111"
            )
        fetch.assert_not_called()
        assert compiled["status"] == "retrieved"
        assert compiled["excerpt"] == "Complete premise"
        assert compiled["requested_url"] == original


def test_extraction_quality_and_passages() -> None:
    from sigma import research_source_quality

    url = "https://example.org/source"
    for html, reason in [
        ("<html><h1>Doctrine document</h1></html>", "headings_only"),
        ("<main><a href='/paper'>Read the paper</a></main>", "navigation_or_index_only"),
        ("<div id='app'></div><script>boot()</script>", "no_extractable_text"),
        ("<p>Access denied.</p>", "access_or_script_interstitial"),
        (
            "<title>Access denied</title><p>" + "Boilerplate. " * 80 + "</p><h1>Access denied</h1>",
            "access_or_script_interstitial",
        ),
    ]:
        result = research_supplied_evidence.read_link(url, (html.encode(), "text/html", url))
        assert result["retrieval_status"] == "retrieved"
        assert result["status"] == "unavailable"
        assert result["extraction_quality"]["reason"] == reason
        assert result["content_sha256"] and result["retrieved_at"]
    for html in [
        "<p>命題成立。</p>",
        "<table><tr><td>x = 2</td></tr></table>",
        "<title>Access denied in security experiments</title><p>The response says Access denied.</p>",
    ]:
        result = research_supplied_evidence.read_link(url, (html.encode(), "text/html", url))
        assert result["extraction_quality"]["state"] == "adequate"
        assert result["status"] == "retrieved"
    fallback = research_supplied_evidence.read_link(
        url,
        (
            b"<script>boot()</script><noscript><article><p>Qualified lemma x > 0.</p></article></noscript>",
            "text/html",
            url,
        ),
    )
    assert fallback["status"] == "retrieved"
    assert fallback["extraction_method"] == "noscript_static_fallback"
    assert (
        research_source_quality.assess_extraction("Claim A", incomplete=True)["state"] == "partial"
    )
    source = research_supplied_evidence.read_link(
        url,
        (
            ("History. " * 500 + " Target qualification. " + "Context. " * 500).encode(),
            "text/plain",
            url,
        ),
    )
    source["id"] = "source-a"
    passages = research_source_quality.query_passages(source, "qualification")
    assert passages and len(passages) <= 4
    for passage in passages:
        assert passage["text"] == source["excerpt"][passage["start"] : passage["end"]]
        assert (
            passage["context"]
            == source["excerpt"][passage["context_start"] : passage["context_end"]]
        )
        assert passage["publication_date"] is None
    assert research_source_quality.query_passages(source, "qualification") == passages
    partial = {**source, "incomplete_extract": True}
    record = {"optional_external_evidence": [partial]}
    target = (
        f"source-extract:{partial['id']}:{partial['content_sha256']}:"
        f"{partial['excerpt_sha256']}:1600"
    )
    found = research_source_quality.lookup_saved_passages(record, query=target)
    assert found["status"] == "available"
    assert found["passages"][0]["start"] == 1600
    assert found["source_access"]["document_remainder_status"] == "unavailable_in_saved_extract"
    assert found["source_access"]["next_extract_offset"] == 3200
    assert (
        research_source_quality.lookup_saved_passages(record, query=target, byte_limit=1)["status"]
        == "omitted"
    )
    assert not research_source_quality.query_passages(
        {**source, "excerpt": "tampered"}, "qualification"
    )
    legacy = research_source_quality.source_readiness([{"id": "legacy"}])
    assert legacy["material_gaps"] == ["legacy"]
    assert legacy["sources"][0]["quality"] == "unknown"
    assert legacy["advisory_only"]
    readiness = research_source_quality.source_readiness(
        [
            {"id": "ready", "status": "retrieved", "extraction_quality": {"state": "adequate"}},
            {
                "id": "denied",
                "status": "unavailable",
                "retrieval_status": "unavailable",
                "reason": "http_403",
            },
            {
                "id": "partial",
                "status": "retrieved",
                "incomplete_extract": True,
                "extraction_quality": {"state": "adequate"},
            },
            {
                "id": "failed-save",
                "status": "unavailable",
                "retrieval_status": "retrieved",
                "extraction_quality": {"state": "adequate"},
            },
        ]
    )
    assert readiness["ready_count"] == 1
    assert readiness["gap_count"] == 3
    assert readiness["material_gaps"] == ["denied", "partial", "failed-save"]
    assert readiness["sources"][1]["acquisition_failure_reason"] == "http_403"
    assert readiness["status"] == "advisory_gaps"
    advisory = research_source_quality.evidence_gap_advisory({})
    assert advisory["optional"]["status"] == "no_external_prerequisite_declared"
    assert advisory["optional"]["material_gaps"] == []
    stage: dict = {}
    for _ in range(70):
        research_source_quality.record_source_failure(
            stage, {"id": "source-a", "status": "unavailable"}, recorded_at="recorded"
        )
    assert len(stage["failure_history"]) == 64
    assert stage["failure_history_omitted_count"] == 6
    assert stage["failure_history"][-1]["attempt_number"] == 70
    assert stage["failure_history"][-1]["cause"] == "retrieval_unavailable"


def test_relevant_link_policy() -> None:
    from sigma import research_source_quality

    base = "https://example.org/index"
    approved = frozenset({"https://example.org/paper", "https://example.org/index"})
    html = (
        "<a href='/paper'>Doctrine study</a>"
        "<a href='/index'>Doctrine index</a>"
        "<a href='http://127.0.0.1/'>Doctrine secret</a>"
        "<a href='/unknown'>Doctrine unknown</a>"
    )
    assert research_source_quality.relevant_links(html, base, "doctrine", approved) == [
        "https://example.org/paper"
    ]


def test_bounded_optional_acquisition_and_lookup() -> None:
    from sigma import research_sessions, research_source_quality

    base = "https://example.org/index"
    target = "https://example.org/paper"
    denied = "https://example.org/private"
    approved = frozenset({base, target, "https://example.org/third"})
    session_id = "11111111-1111-4111-8111-111111111111"
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "optional.sigma"
        initialize_project(path, "Optional evidence", "Investigate")
        with patch.object(research_sessions, "_read", return_value={"id": session_id}):
            calls = []

            def fetch(url: str):
                calls.append(url)
                if url == base:
                    return b"<nav><a href='/paper'>Evidence study</a></nav>", "text/html", url
                return b"Evidence study: qualified claim.", "text/plain", url

            def acquire(url: str):
                return research_supplied_evidence.acquire_external_evidence(
                    str(path),
                    session_id,
                    url,
                    port=research_sessions._evidence_io_port(),
                    query="evidence",
                    approved_urls=approved,
                    attempt_limit=2,
                    transport=fetch,
                )

            assert acquire(denied)["status"] == "denied"
            result = acquire(base)
            assert result["status"] == "available"
            assert calls == [base, target]
            assert result["sources"][0]["retrieval_status"] == "retrieved"
            assert result["sources"][1]["acquisition_parent_url"] == base
            assert acquire(target)["status"] == "available"
            assert acquire(base)["status"] == "available"
            assert acquire("https://example.org/third")["status"] == "exhausted"
            assert calls == [base, target]
            record = {"optional_external_evidence": result["sources"]}
            lookup = research_source_quality.lookup_saved_passages(record, query="evidence")
            assert lookup["status"] == "available"
            row = lookup["passages"][0]
            wire = {"retrieved_source_passages": [row]}
            assert research_source_quality.passage_permissions(wire, record=record) == {row["id"]}
            assert (
                research_source_quality.claim_basis(
                    {"epistemic_status": "assumption", "basis_passage_ids": [row["id"]]},
                    wire,
                    record=record,
                )["epistemic_basis"]
                == "assumption"
            )
            claimed = research_source_quality.claim_basis(
                {
                    "epistemic_status": "observation",
                    "basis_passage_ids": [row["id"]],
                    "claimed_inspected_passage_ids": [row["id"]],
                },
                wire,
                record=record,
            )
            assert claimed["inspection_status"] == "model_reported"
            assert claimed["evidence_relation"] == "validated_passage_citation"
            assert not claimed["independently_verified"]
            try:
                research_source_quality.claim_basis(
                    {"claimed_inspected_passage_ids": [row["id"]]}, wire, record=record
                )
            except ValueError:
                pass
            else:
                raise AssertionError("Inspection without validated citation accepted")
            assert not research_source_quality.passage_permissions(
                {"retrieved_source_passages": [row, {**row, "text": "fake"}]}, record=record
            )
            assert not research_source_quality.passage_permissions(wire)
            forged = {
                **row,
                "text": "x" * len(row["text"]),
                "context": "x" * len(row["context"]),
            }
            forged["passage_sha256"] = hashlib.sha256(forged["text"].encode()).hexdigest()
            forged["context_sha256"] = hashlib.sha256(forged["context"].encode()).hexdigest()
            assert research_source_quality.valid_passage(forged)
            assert not research_source_quality.passage_permissions(
                {"retrieved_source_passages": [forged]}, record=record
            )
            corrupt = {**result["sources"][1], "excerpt": "tampered"}
            withdrawn = {**result["sources"][1], "retracted": True}
            for bad in (corrupt, withdrawn):
                invalid = {"optional_external_evidence": [bad]}
                assert not research_source_quality.passage_permissions(wire, record=invalid)
                assert (
                    research_source_quality.lookup_saved_passages(invalid, query="evidence")[
                        "status"
                    ]
                    == "inaccessible"
                )
            conflicting = {"optional_external_evidence": [result["sources"][1], withdrawn]}
            assert not research_source_quality.passage_permissions(wire, record=conflicting)
            original = research_source_quality.read_saved_extract(
                record,
                source_id=row["source_id"],
                content_sha256=row["content_sha256"],
                extract_sha256=row["extract_sha256"],
            )
            assert original["excerpt"] == result["sources"][1]["excerpt"]
            assert (
                research_source_quality.lookup_saved_passages(
                    record, query="evidence", byte_limit=1
                )["status"]
                == "omitted"
            )


def test_optional_failure_retry_and_interruption() -> None:
    from sigma import research_source_quality

    session_id = "11111111-1111-4111-8111-111111111111"
    urls = frozenset(
        {
            "https://example.org/transient",
            "https://example.org/permanent",
            "https://example.org/utf",
        }
    )
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "optional-retry.sigma"
        initialize_project(path, "Retry optional evidence", "Investigate")
        transient = "https://example.org/transient"
        permanent = "https://example.org/permanent"
        malformed = "https://example.org/utf"
        with patch.object(research_sessions, "_read", return_value={"id": session_id}):

            def acquire(url: str, fetch, *, retry: bool = False):
                return research_supplied_evidence.acquire_external_evidence(
                    str(path),
                    session_id,
                    url,
                    port=research_sessions._evidence_io_port(),
                    query="evidence",
                    approved_urls=urls,
                    attempt_limit=4,
                    transport=fetch,
                    retry_failed=retry,
                )

            def unavailable(_url: str):
                raise OSError("temporary_failure")

            failed = acquire(transient, unavailable)
            assert failed["sources"][0]["retryable_failure"] is True
            recovered = acquire(
                transient, lambda url: (b"Evidence recovered", "text/plain", url), retry=True
            )
            assert recovered["status"] == "available"

            def forbidden(_url: str):
                raise ValueError("http_403")

            failed = acquire(permanent, forbidden)
            assert failed["sources"][0]["retryable_failure"] is False
            again = acquire(
                permanent,
                lambda _url: (_ for _ in ()).throw(AssertionError("refetched")),
                retry=True,
            )
            assert again == failed

            bad = acquire(malformed, lambda url: (bytes([255]), "text/html", url))
            assert bad["sources"][0]["retrieval_status"] == "retrieved"
            assert bad["sources"][0]["extraction_quality"]["state"] == "inadequate"
            assert (
                research_source_quality.evidence_gap_advisory(
                    {"optional_external_evidence": bad["sources"]}
                )["optional"]["status"]
                == "advisory_gaps"
            )


def test_optional_acquisition_pending_is_not_replayed() -> None:
    url = "https://example.org/evidence"
    session_id = "11111111-1111-4111-8111-111111111111"
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "pending.sigma"
        initialize_project(path, "Interrupted optional source", "Investigate")
        with patch.object(research_sessions, "_read", return_value={"id": session_id}):

            def acquire(transport=None):
                return research_supplied_evidence.acquire_external_evidence(
                    str(path),
                    session_id,
                    url,
                    port=research_sessions._evidence_io_port(),
                    query="evidence",
                    approved_urls=frozenset({url}),
                    attempt_limit=2,
                    transport=transport,
                )

            assert acquire()["status"] == "denied"

            def must_not_fetch(_url: str):
                raise AssertionError("duplicate network attempt")

            def interrupted(_url: str):
                # The reservation must already be visible to another requester.
                assert acquire(must_not_fetch)["status"] == "pending"
                raise KeyboardInterrupt

            try:
                acquire(interrupted)
            except KeyboardInterrupt:
                pass
            else:
                raise AssertionError("interruption swallowed")
            # Restart/re-entry must retain the durable uncertain attempt.
            assert acquire(must_not_fetch)["status"] == "pending"


def test_optional_role_request_authority() -> None:
    from sigma import research_source_quality

    url = "https://example.org/evidence"
    forbidden = "https://example.org/not-approved"
    session_id = "11111111-1111-4111-8111-111111111111"
    project_id = "project"
    strategy_id = "strategy"
    record: dict = {
        "id": session_id,
        "project_id": project_id,
        "research_context_version": 3,
        "status": "running",
        "cycle_limit": 3,
        "strategy_runs": [
            {
                "strategy_id": strategy_id,
                "status": "running",
                "cycle": 1,
                "pending_investigation": {"context_requests": []},
                "current_question": "Find the missing qualification.",
            }
        ],
    }
    policy = {
        "project_id": project_id,
        "session_id": session_id,
        "approved_urls": [url],
        "attempt_limit": 1,
        "allow_live": True,
    }
    calls = []

    def resolve(_record, _role, _cycle):
        return [
            {
                "request_id": hashlib.sha256(target.encode()).hexdigest(),
                "kind": "external_evidence",
                "target": target,
            }
            for target in (forbidden, url)
        ]

    def fetch(target: str):
        calls.append(target)
        return b"The qualification is x > 0.", "text/plain", target

    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "optional-role.sigma"
        view = initialize_project(path, "Role evidence", "Investigate")
        record["project_id"] = view.project.id
        record["project_path"] = str(path.resolve())
        policy["project_id"] = view.project.id
        policy["project_path"] = str(path.resolve())
        with (
            patch.object(research_sessions, "_read", return_value=record),
            patch.object(research_sessions, "_save"),
        ):

            def service():
                asyncio.run(
                    research_supplied_evidence.service_optional_role_evidence(
                        str(path),
                        session_id,
                        strategy_id,
                        "skeptic",
                        1,
                        asyncio.Lock(),
                        port=research_supplied_evidence.EvidenceIOPort(
                            read=research_sessions._read,
                            save=research_sessions._save,
                            current_authority=research_supplied_evidence._optional_authority,
                            resolve_requests=resolve,
                        ),
                        transport=fetch,
                    )
                )

            with patch.dict("os.environ", {"SIGMA_OPTIONAL_EVIDENCE_AUTHORITY": ""}):
                record["optional_evidence_authority"] = policy
                service()
                assert not calls
                assert all(
                    item["status"] == "unavailable"
                    and item["reason"] == "trusted_authority_unavailable"
                    for item in record["optional_external_evidence_requests"]
                )
            with patch.dict(
                "os.environ",
                {
                    "SIGMA_OPTIONAL_EVIDENCE_AUTHORITY": json.dumps(
                        {**policy, "session_id": "other"}
                    )
                },
            ):
                service()
                assert not calls
            with patch.dict(
                "os.environ",
                {
                    "SIGMA_OPTIONAL_EVIDENCE_AUTHORITY": json.dumps(
                        {**policy, "project_path": str(path.with_name("copied.sigma"))}
                    )
                },
            ):
                service()
                assert not calls
            with patch.dict(
                "os.environ", {"SIGMA_OPTIONAL_EVIDENCE_AUTHORITY": json.dumps(policy)}
            ):
                with research_supplied_evidence.optional_acquisition_offline():
                    service()
                    assert not calls
                service()
                service()
            assert calls == [url]
            assert [item["status"] for item in record["optional_external_evidence_requests"]] == [
                "denied",
                "available",
            ]
            assert len(record["optional_external_evidence"]) == 1
            lookup = research_source_quality.lookup_saved_passages(record, query=url)
            assert lookup["status"] == "available"
            assert lookup["passages"][0]["text"] == "The qualification is x > 0."
    _check_focused_landing_acquisition()


def _check_focused_landing_acquisition() -> None:
    from sigma import research_context_access, research_source_quality

    base = "https://example.org/index"
    wanted = "https://example.org/drainage"
    distractor = "https://example.org/wildlife"
    denied = "https://example.org/unauthorized"
    session_id = "11111111-1111-4111-8111-111111111111"
    strategy_id = "strategy"
    focus = "rainfall drainage intensity"
    selector = f"source-query:{base} | {focus}"
    html = (
        "<nav><a href='/wildlife'>Wildlife species census</a>"
        "<a href='/drainage'>Rainfall drainage intensity</a>"
        "<a href='/unauthorized'>Rainfall drainage intensity forbidden</a></nav>"
    )
    passage = b"Synthetic regional rainfall drainage intensity method."
    calls: list[str] = []

    def fetch(url: str) -> tuple[bytes, str, str]:
        calls.append(url)
        if url == base:
            return html.encode(), "text/html", url
        assert url == wanted, "Focused ranking followed the wrong or unauthorized link"
        return passage, "text/plain", url

    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "focused-landing.sigma"
        view = initialize_project(path, "Focused landing evidence", "Wildlife census")
        record: dict = {
            "id": session_id,
            "project_id": view.project.id,
            "project_path": str(path.resolve()),
            "research_context_version": 3,
            "status": "running",
            "cycle_limit": 3,
            "strategy_runs": [
                {
                    "strategy_id": strategy_id,
                    "status": "running",
                    "cycle": 1,
                    "pending_investigation": {
                        "context_requests": [{"kind": "external_evidence", "target": selector}]
                    },
                    "current_question": "Wildlife species census",
                }
            ],
        }
        policy = {
            "project_id": view.project.id,
            "project_path": str(path.resolve()),
            "session_id": session_id,
            "approved_urls": [base, wanted, distractor],
            "attempt_limit": 2,
            "allow_live": True,
        }
        with (
            patch.object(research_sessions, "_read", return_value=record),
            patch.object(research_sessions, "_save"),
            patch.dict(os.environ, {"SIGMA_OPTIONAL_EVIDENCE_AUTHORITY": json.dumps(policy)}),
        ):
            port = research_supplied_evidence.EvidenceIOPort(
                read=research_sessions._read,
                save=research_sessions._save,
                current_authority=research_supplied_evidence._optional_authority,
                resolve_requests=research_context_access.role_retrieval_requests,
            )

            async def service():
                await research_supplied_evidence.service_optional_role_evidence(
                    str(path),
                    session_id,
                    strategy_id,
                    "skeptic",
                    1,
                    asyncio.Lock(),
                    port=port,
                    transport=fetch,
                )

            asyncio.run(service())
            asyncio.run(service())
        assert calls == [base, wanted]
        assert denied not in calls and distractor not in calls
        receipt = record["optional_external_evidence_requests"][0]
        assert receipt["target"] == selector and receipt["query"] == focus
        assert receipt["status"] == "available"
        source = next(row for row in record["optional_external_evidence"] if row["url"] == wanted)
        assert source["acquisition_parent_url"] == base
        lookup = research_source_quality.lookup_saved_passages(record, query=selector)
        assert lookup["status"] == "available"
        assert len(lookup["passages"]) == 1
        row = lookup["passages"][0]
        assert row["text"].encode() == passage
        permissions = research_source_quality.passage_permissions(
            {"retrieved_source_passages": [row]}, record=record
        )
        assert permissions == {row["id"]}
        ledger = project_evidence._read(
            str(path), f"artifacts/source_material/snapshots/{session_id}/optional/acquisition.json"
        )
        assert ledger is not None
        assert [item["url"] for item in json.loads(ledger)["attempts"]] == calls


def test_optional_role_supersession_blocks_link_follow() -> None:
    index = "https://example.org/index"
    linked = "https://example.org/paper"
    session_id = "11111111-1111-4111-8111-111111111111"
    calls = []
    branch = {
        "strategy_id": "strategy",
        "status": "running",
        "cycle": 1,
        "pending_investigation": {"context_requests": [index]},
        "current_question": "Evidence study",
    }
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "superseded.sigma"
        view = initialize_project(path, "Superseded role", "Investigate")
        record = {
            "id": session_id,
            "project_id": view.project.id,
            "project_path": str(path.resolve()),
            "research_context_version": 3,
            "status": "running",
            "strategy_runs": [branch],
        }
        policy = {
            "project_id": view.project.id,
            "project_path": str(path.resolve()),
            "session_id": session_id,
            "approved_urls": [index, linked],
            "attempt_limit": 2,
            "allow_live": True,
        }

        def resolve(current, _role, _cycle):
            return [
                {
                    "request_id": hashlib.sha256(target.encode()).hexdigest(),
                    "kind": "external_evidence",
                    "target": target,
                }
                for target in current["pending_investigation"]["context_requests"]
            ]

        def fetch(target: str):
            calls.append(target)
            branch["pending_investigation"] = {"context_requests": []}
            return b"<a href='/paper'>Evidence study</a>", "text/html", target

        with (
            patch.object(research_sessions, "_read", return_value=record),
            patch.object(research_sessions, "_save"),
            patch.dict("os.environ", {"SIGMA_OPTIONAL_EVIDENCE_AUTHORITY": json.dumps(policy)}),
        ):
            asyncio.run(
                research_supplied_evidence.service_optional_role_evidence(
                    str(path),
                    session_id,
                    "strategy",
                    "skeptic",
                    1,
                    asyncio.Lock(),
                    port=research_supplied_evidence.EvidenceIOPort(
                        read=research_sessions._read,
                        save=research_sessions._save,
                        current_authority=research_supplied_evidence._optional_authority,
                        resolve_requests=resolve,
                    ),
                    transport=fetch,
                )
            )
            assert calls == [index]
            assert not record.get("optional_external_evidence")


def test_optional_authority_revocation_blocks_link_follow() -> None:
    url = "https://example.org/index"
    linked = "https://example.org/paper"
    session_id = "11111111-1111-4111-8111-111111111111"
    calls = []
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "revoked.sigma"
        initialize_project(path, "Revoked evidence", "Investigate")

        def fetch(target: str):
            calls.append(target)
            os.environ["SIGMA_TEST_OPTIONAL_AUTHORITY"] = "revoked"
            return b"<a href='/paper'>Evidence study</a>", "text/html", target

        with (
            patch.object(research_sessions, "_read", return_value={"id": session_id}),
            patch.dict("os.environ", {"SIGMA_TEST_OPTIONAL_AUTHORITY": "approved"}),
        ):
            result = research_supplied_evidence.acquire_external_evidence(
                str(path),
                session_id,
                url,
                port=research_sessions._evidence_io_port(),
                query="evidence",
                approved_urls=frozenset({url, linked}),
                attempt_limit=2,
                transport=fetch,
                authority_check=lambda: os.environ["SIGMA_TEST_OPTIONAL_AUTHORITY"] == "approved",
            )
            assert calls == [url]
            assert result["sources"][1]["reason"] == "external_authority_revoked"


def test_supplied_landing_approved_alternatives() -> None:
    base = "https://example.org/index"
    denied = "https://example.org/a"
    useful = "https://example.org/b"
    session_id = "11111111-1111-4111-8111-111111111111"
    entry = {"id": "uploaded-link:" + "a" * 32, "url": base}
    seed = (
        b"<nav><a href='/a'>Evidence study</a><a href='/b'>Evidence study</a></nav>",
        "text/html",
        base,
    )
    calls = []
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "landing.sigma"
        view = initialize_project(path, "Landing evidence", "Evidence study")
        record = {
            "id": session_id,
            "project_id": view.project.id,
            "project_path": str(path.resolve()),
            "status": "running",
            "problem": "Evidence study",
            "uploaded_project_evidence": [entry],
            "supplied_evidence_compilation": {"status": "running", "sources": []},
        }
        policy = {
            "project_id": view.project.id,
            "project_path": str(path.resolve()),
            "session_id": session_id,
            "approved_urls": [base, denied, useful],
            "attempt_limit": 3,
            "allow_live": True,
        }

        def fetch(target):
            calls.append(target)
            if target == denied:
                raise ValueError("http_403")
            assert target == useful
            return (
                b"<noscript><article><p>Evidence study proves a qualified lemma.</p></article></noscript>",
                "text/html",
                target,
            )

        with (
            patch.object(research_sessions, "_read", return_value=record),
            patch.object(research_supplied_evidence, "_fetch_url", return_value=seed),
            patch.dict("os.environ", {"SIGMA_OPTIONAL_EVIDENCE_AUTHORITY": ""}),
        ):
            result = research_supplied_evidence.compile_entry(
                str(path),
                entry,
                session_id,
                alternative_transport=fetch,
                port=research_sessions._evidence_io_port(),
            )
            assert result["status"] == "unavailable"
            assert not calls
            with patch.dict(
                "os.environ", {"SIGMA_OPTIONAL_EVIDENCE_AUTHORITY": json.dumps(policy)}
            ):
                result = research_supplied_evidence.compile_entry(
                    str(path),
                    entry,
                    session_id,
                    alternative_transport=fetch,
                    port=research_sessions._evidence_io_port(),
                )
                assert result["status"] == "unavailable"  # mandatory root unchanged
                alternatives = result["approved_alternative_discovery"]
                assert alternatives["status"] == "available"
                assert not alternatives["premise_replacement"]
                assert calls == [denied, useful]
                from sigma.project_bundle import read_file

                ledger = json.loads(
                    read_file(
                        str(path),
                        f"artifacts/source_material/snapshots/{session_id}/optional/acquisition.json",
                    )
                )
                assert len(ledger["attempts"]) == 3
                assert (
                    ledger["attempts"][2]["source"]["extraction_method"]
                    == "noscript_static_fallback"
                )
                again = research_supplied_evidence.compile_entry(
                    str(path),
                    entry,
                    session_id,
                    alternative_transport=fetch,
                    port=research_sessions._evidence_io_port(),
                )
                assert again["approved_alternative_discovery"] == alternatives
                assert calls == [denied, useful]


def test_method_reference_relevance() -> None:
    from sigma import research_reference_compiler, research_source_quality

    def row(identifier: str, title: str, tier: str = "general") -> dict:
        excerpt = title + " guidance"
        return {
            "id": identifier,
            "url": "https://example.org/" + identifier,
            "title": title,
            "tier": tier,
            "retrieval": {
                "status": "retrieved",
                "excerpt": excerpt,
                "excerpt_sha256": hashlib.sha256(excerpt.encode()).hexdigest(),
                "content_sha256": "a" * 64,
            },
        }

    rows = [
        row("relevant", "Statistical inference"),
        row("irrelevant", "Botanical taxonomy", "discipline"),
        row("common", "Research methods and guidance", "branch"),
    ]
    research_source_quality.rank_method_sources(rows, "Statistical inference confidence")
    assert [r["id"] for r in research_reference_compiler.compilation_eligible_sources(rows)] == [
        "relevant"
    ]
    assert len(rows) == 3
    assert all(r["method_candidate"] == "not_selected" for r in rows[1:])
    assert not research_reference_compiler.compilation_eligible_sources([])
    conflict = row("relevant", "Statistical inference")
    conflict["retrieval"]["content_sha256"] = "b" * 64
    rows.append(conflict)
    research_source_quality.rank_method_sources(rows, "Statistical inference confidence")
    assert not research_reference_compiler.compilation_eligible_sources(rows)


async def _production_authorized_acquisition(path: Path) -> None:
    """Actual v3 dispatch, accepted requests and durable external evidence, offline."""
    from importlib import import_module
    from uuid import uuid4

    import httpx
    from provider_replay import ReplayMismatch, synthetic_transport
    from research_sessions_part1 import investigation, provider_response, setup, skeptic, wait_for

    from sigma import research_source_quality, session_log

    resolve_dispatch_source_excerpt = import_module(
        "sigma.research_context_access"
    ).resolve_dispatch_source_excerpt

    view, strategy, credential, config = await setup(path)
    research_sessions.save_limits(
        str(path),
        {
            **research_sessions.NEW_DEFAULT_LIMITS,
            "research_rounds": 1,
            "turns_per_round": 3,
            "model_calls": 6,
        },
    )
    first = "https://example.invalid/first"
    second = "https://example.invalid/second"
    exhausted = "https://example.invalid/exhausted"
    denied = "https://example.invalid/denied"
    # Public synthetic fixtures, not a claim that SIGMA discovered either source.
    theorem = (
        b"Synthetic theorem fixture: a transcendence measure for e, with polynomial degree "
        b"and logarithmic height dependence, supersedes the weaker proposed estimate "
        b"only under its nonzero evaluation and integer polynomial hypotheses."
    )
    prior = b"Background historical narrative and general context. "
    prefix = (prior * (1600 // len(prior) + 1))[:1600]
    payloads = {
        first: prefix + theorem,
        second: b"Synthetic medical evidence: adult cohort, not pediatric efficacy.",
    }
    focus = "transcendence measure polynomial logarithmic height"
    first_selector = f"source-query:{first} | {focus}"
    refocus = "historical narrative"
    refocused_selector = f"source-query:{first} | {refocus}"
    missing_selector = f"source-query:{first} | nonexistentquasar"
    second_selector = f"source-query:{second} | adult cohort pediatric efficacy"
    denied_selector = f"source-query:{denied} | unverified theorem"
    exhausted_selector = f"source-query:{exhausted} | another result"
    transport_calls: list[str] = []
    receipts: list[tuple[int, str, str]] = []
    passage_ids: dict[str, str] = {}
    focused_receipts: dict[str, dict] = {}
    before_resume = asyncio.Event()
    resumed = asyncio.Event()
    real_call = research_sessions._portfolio_role_call

    def fake_external(url: str) -> tuple[bytes, str, str]:
        transport_calls.append(url)
        assert url in payloads, url
        return payloads[url], "text/plain", url

    async def ordered_call(session_id, saved_path, strategy_id, role, cycle, semaphore, state_lock):
        if role == "investigator" and cycle == 2 and not resumed.is_set():
            before_resume.set()
            await resumed.wait()
        return await real_call(
            session_id, saved_path, strategy_id, role, cycle, semaphore, state_lock
        )

    def request(target: str) -> dict[str, str]:
        return {"kind": "external_evidence", "target": target}

    def supplied(context: dict, target: str, selector: str, expected: bytes) -> str:
        identifier = "external:" + hashlib.sha256(target.encode()).hexdigest()
        matches = [
            row for row in context["retrieved_source_passages"] if row["source_id"] == identifier
        ]
        assert len(matches) == 1, matches
        row = dict(matches[0])
        for key in ("text", "context"):
            row[key] = resolve_dispatch_source_excerpt(context, row[key])
        assert isinstance(row["text"], str) and row["text"].encode() == expected
        assert row["content_sha256"] == hashlib.sha256(payloads[target]).hexdigest()
        assert research_source_quality.valid_passage(row)
        result = next(
            result
            for result in context["context_retrieval_results"]
            if result["target"] == selector
        )
        assert result["status"] == "available" and row["id"] in result["passage_ids"]
        focused_receipts[selector] = result
        passage_ids[selector] = row["id"]
        return row["id"]

    async def fixture_response(http_request: httpx.Request) -> httpx.Response:
        payload = json.loads(http_request.content)
        context = decode_context(payload["input"])
        cycle = context["cycle"]
        role = payload["text"]["format"]["name"].removeprefix("research_")
        receipts.append((cycle, role, hashlib.sha256(http_request.content).hexdigest()))
        assert (
            "Evaluate strategic value separately from local correctness" in payload["instructions"]
        )
        assert "source-query:" in payload["instructions"]
        if role == "investigator":
            assert "material objective gap" in payload["instructions"]
            output = investigation(cycle)
            if cycle == 1:
                output["context_requests"] = [request(first_selector)]
            elif cycle == 2:
                assert context["question"] == (
                    "Test whether a target-specific premise excludes the unresolved zero case."
                )
                identifier = supplied(context, second, second_selector, payloads[second])
                output["reasoning_steps"][0]["basis_passage_ids"] = [identifier]
                output["reasoning_steps"][0]["claimed_inspected_passage_ids"] = [identifier]
                output["reasoning_steps"][0]["argument"] = (
                    "Adult cohort evidence does not establish pediatric efficacy."
                )
                output["context_requests"] = [
                    request(refocused_selector),
                    request(missing_selector),
                ]
            else:
                outcomes = {row["target"]: row for row in context["context_retrieval_results"]}
                assert outcomes[denied_selector]["acquisition_status"] == "denied", outcomes
                assert outcomes[exhausted_selector]["acquisition_status"] == "exhausted", outcomes
                assert not outcomes[denied_selector].get("passage_ids")
                assert not outcomes[exhausted_selector].get("passage_ids")
        else:
            assert role == "skeptic"
            assert "Accept sound local reasoning" in payload["instructions"]
            output = skeptic(cycle)
            if cycle == 1:
                identifier = supplied(context, first, first_selector, theorem)
                output["reasoning_assessments"][0]["basis_passage_ids"] = [identifier]
                output["reasoning_assessments"][0]["claimed_inspected_passage_ids"] = [identifier]
                output["reasoning_assessments"][0]["rationale"] = (
                    "The synthetic theorem is stronger for nonzero integer polynomial "
                    "evaluations; it does not resolve the zero-evaluation obstruction."
                )
                output["strategy_contribution"] = "unproductive"
                output["contribution_rationale"] = (
                    "Locally sound but superseded by the stronger synthetic theorem; "
                    "no new independence case follows. Redirect to the unresolved zero case."
                )
                output["next_question"] = (
                    "Test whether a target-specific premise excludes the unresolved zero case."
                )
                output["context_requests"] = [request(second_selector)]
            elif cycle == 2:
                identifier = supplied(context, first, refocused_selector, prefix)
                assert identifier != passage_ids[first_selector]
                output["reasoning_assessments"][0]["basis_passage_ids"] = [identifier]
                output["reasoning_assessments"][0]["claimed_inspected_passage_ids"] = [identifier]
                missing = next(
                    row
                    for row in context["context_retrieval_results"]
                    if row["target"] == missing_selector
                )
                assert missing["status"] == "missing" and not missing.get("passage_ids")
                assert missing["acquisition_status"] == "available"
                focused_receipts[missing_selector] = missing
                output["context_requests"] = [request(denied_selector), request(exhausted_selector)]
        return httpx.Response(200, json=provider_response(output))

    async def handler(http_request: httpx.Request) -> httpx.Response:
        # A caught provider error must not conceal the first failed fixture assertion.
        try:
            return await fixture_response(http_request)
        except (AssertionError, KeyError, StopIteration, TypeError, ValueError) as exc:
            import traceback

            raise ReplayMismatch(
                f"External evidence receipt {len(receipts)}: {traceback.format_exc()}"
            ) from exc

    async def defer_worker(*_args) -> None:
        return None

    # The saved ID is required before installing the synthetic authority.
    with (
        synthetic_transport(credential, config, handler),
        patch.object(research_sessions, "_worker", new=defer_worker),
    ):
        started = await research_sessions.start_session(
            str(path), strategy.id, str(uuid4()), view.project.id, credential["identity"]
        )
    session_id = started["id"]
    initial = research_sessions._read(str(path), session_id)
    assert initial["research_context_version"] == 3
    assert initial["research_method_version"] == "phase2-i2-v5"
    assert initial["cycle_limit"] == 3 and initial["call_limit"] == 6
    assert initial["supervisor_ceiling_calls"] == 0
    policy = {
        "project_id": initial["project_id"],
        "project_path": initial["project_path"],
        "session_id": session_id,
        "approved_urls": [first, second, exhausted],
        "attempt_limit": 2,
        "allow_live": True,
    }
    with (
        synthetic_transport(credential, config, handler),
        research_supplied_evidence.optional_acquisition_test_transport(fake_external),
        patch.dict(os.environ, {"SIGMA_OPTIONAL_EVIDENCE_AUTHORITY": json.dumps(policy)}),
        patch.object(research_sessions, "_portfolio_role_call", side_effect=ordered_call),
        patch.object(
            research_supplied_evidence,
            "_fetch_url_once",
            side_effect=AssertionError("Live external transport must never run"),
        ) as live,
    ):
        # Start the actual worker from durable initial state, as after restart.
        worker = asyncio.create_task(research_sessions._worker(session_id, str(path)))
        research_sessions._tasks[session_id] = worker
        for _ in range(3000):
            if before_resume.is_set():
                break
            current = research_sessions._read(str(path), session_id)
            if worker.done() or current["status"] in {
                "ended",
                "failed",
                "stopped",
                "paused",
                "completed",
            }:
                branches = [
                    (row.get("status"), row.get("reason"))
                    for row in current.get("strategy_runs", [])
                ]
                steps = [
                    (row.get("cycle"), row.get("role"), row.get("status"), row.get("error"))
                    for row in current.get("steps", [])
                ]
                raise AssertionError(
                    f"External evidence worker ended before barrier: {current['message']}; "
                    f"branches={branches}; steps={steps}; receipts={receipts}; "
                    f"acquisitions={transport_calls}"
                )
            await asyncio.sleep(0.01)
        assert before_resume.is_set(), "External evidence worker did not reach pause boundary"
        saved = research_sessions._read(str(path), session_id)
        assert len(saved["artifacts"]) == 1 and len(receipts) == 2
        assert transport_calls == [first]
        await research_sessions.control_session(str(path), session_id, "pause")
        paused = await wait_for(path, session_id)
        assert paused["status"] == "paused"
        assert transport_calls == [first]
        resumed.set()
        await research_sessions.control_session(str(path), session_id, "resume")
        finished = await wait_for(path, session_id)
        live.assert_not_called()
        session_log.flush()
    assert finished["status"] == "ended", finished["message"]
    assert transport_calls == [first, second], transport_calls
    assert [(cycle, role) for cycle, role, _ in receipts] == [
        (cycle, role) for cycle in range(1, 4) for role in ("investigator", "skeptic")
    ]
    final = research_sessions._read(str(path), session_id)
    assert final["artifacts"][0] == saved["artifacts"][0]
    assert final["calls_used"] == final["call_limit"] == 6
    assert not final["supervisor_reviews"], final["supervisor_reviews"]
    assert len(final["artifacts"]) == 3
    assert len(final["optional_external_evidence"]) == 2
    raw_ledger = project_evidence._read(
        str(path), f"artifacts/source_material/snapshots/{session_id}/optional/acquisition.json"
    )
    assert raw_ledger is not None
    ledger = json.loads(raw_ledger)
    assert ledger["attempt_limit"] == 2
    assert [row["url"] for row in ledger["attempts"]] == transport_calls
    assert all(row["status"] == "finished" for row in ledger["attempts"])
    for row in ledger["attempts"]:
        source = row["source"]
        binary = project_evidence._read(str(path), source["snapshot_path"])
        assert binary == payloads[row["url"]]
        assert source in final["optional_external_evidence"]
    outcomes = final["optional_external_evidence_requests"]
    assert {row["status"] for row in outcomes} == {"available", "denied", "exhausted"}
    assert len({row["request_id"] for row in outcomes}) == len(outcomes)
    assert any(
        row.get("target") == first_selector and row.get("query") == focus for row in outcomes
    )
    assert any(
        row.get("target") == refocused_selector and row.get("query") == refocus for row in outcomes
    )
    request_ids = {row["request_id"] for row in focused_receipts.values()}
    dependency_keys = {row["dependency_key"] for row in focused_receipts.values()}
    assert len(request_ids) == len(dependency_keys) == len(focused_receipts)
    assert final["artifacts"][1]["investigator_output"]["reasoning_steps"][0]["argument"] == (
        "Adult cohort evidence does not establish pediatric efficacy."
    )
    first_review = final["artifacts"][0]["skeptic_output"]
    assert first_review["reasoning_assessments"][0]["disposition"] == "accepted"
    assert first_review["strategy_contribution"] == "unproductive"
    assert first_review["objective_status"] == "partial"
    assert "superseded" in first_review["contribution_rationale"]
    assert final["research_method_version"] == "phase2-i2-v5"
    assert final["artifacts"][0]["skeptic_output"]["next_question"] == (
        "Test whether a target-specific premise excludes the unresolved zero case."
    )
    assert (
        research_source_quality.lookup_saved_passages(
            final, query=f"source-query:{first} | nonexistentquasar"
        )["status"]
        == "missing"
    )
    assert (
        research_source_quality.lookup_saved_passages(
            final, query=f"source-query:{denied} | transcendence measure"
        )["status"]
        == "missing"
    )
    assert (
        research_source_quality.focused_source_target("source-query:https://example.invalid")
        is None
    )
    assert (
        research_source_quality.focused_source_target("source-query:http://example.invalid | x")
        is None
    )
    for cycle, role, digest in receipts:
        step = next(row for row in final["steps"] if row["cycle"] == cycle and row["role"] == role)
        assert step["provider_input_audit"]["request_body_sha256"] == digest
        if (cycle, role) in {(1, "skeptic"), (2, "investigator"), (2, "skeptic")}:
            key = "reasoning_steps" if role == "investigator" else "reasoning_assessments"
            basis = step["output"][key][0]["passage_basis"]
            assert basis["inspection_status"] == "model_reported"
            assert not basis["independently_verified"]
            assert basis["cited_passage_ids"] == basis["claimed_inspected_passage_ids"]
    # Verify aliases using independent saved source rows, including corruption
    # and dangling references, never authorizing a row from the wire itself.
    lookup = research_source_quality.lookup_saved_passages(final, query=first_selector)
    assert lookup["passages"]
    original = lookup["passages"][0]
    aliases = {
        **original,
        "text": {"$sigma_source_text": "E1"},
        "context": {"$sigma_source_text": "E2"},
    }
    pooled = {
        "retrieved_source_passages": [aliases],
        "dispatch_source_text_pool": {"E1": original["text"], "E2": original["context"]},
    }
    assert research_source_quality.passage_permissions(pooled, record=final) == {original["id"]}
    for bad in ("tampered", {"$sigma_source_text": "E2"}, None):
        corrupted = {**pooled, "dispatch_source_text_pool": {"E1": bad, "E2": original["context"]}}
        assert not research_source_quality.passage_permissions(corrupted, record=final)
    dangling = {**pooled, "dispatch_source_text_pool": {"E2": original["context"]}}
    assert not research_source_quality.passage_permissions(dangling, record=final)
    assert not research_source_quality.passage_permissions(
        {**pooled, "retrieved_source_passages": [aliases, {**aliases, "text": "tampered"}]},
        record=final,
    )
    from sigma.research_source_projection import source_quality_view

    source_view = source_quality_view([final])
    source_rows = {
        row["source_id"]: row for row in source_view["rows"] if row["origin"] == "optional"
    }
    assert len(source_rows) == 2
    for target, selectors in (
        (first, [first_selector, refocused_selector]),
        (second, [second_selector]),
    ):
        row = source_rows["external:" + hashlib.sha256(target.encode()).hexdigest()]
        expected_ids = {passage_ids[selector] for selector in selectors}
        assert set(row["supplied_passage_ids"]) == expected_ids, row
        assert set(row["cited_passage_ids"]) == expected_ids, row
        assert set(row["claimed_inspected_passage_ids"]) == expected_ids, row
        assert row["inspection_status"] == "model_reported"
        assert row["independently_verified"] is False
    print("PASS actual saved exact-source quality projection")
    print("PASS authorized external evidence through real paired scheduler and persisted resume")


def run_integrated_acquisition() -> None:
    with TemporaryDirectory(prefix="sigma-authorized-evidence-") as temporary:
        root = Path(temporary)
        for name in ("state", "projects", "auth"):
            (root / name).mkdir(mode=0o700)
        with patch.dict(
            os.environ,
            {
                "SIGMA_STATE_DIR": str(root / "state"),
                "SIGMA_PROJECTS_ROOT": str(root / "projects"),
                "SIGMA_AUTH_HOME": str(root / "auth"),
                "SIGMA_CLOUD_AUTH_ENABLED": "false",
                "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
            },
        ):
            asyncio.run(_production_authorized_acquisition(root / "projects" / "authorized.sigma"))


if __name__ == "__main__":
    import sys

    if "--integrated" in sys.argv:
        run_integrated_acquisition()
    from test_source_http_policy import run as run_source_http_policy
    from test_source_quality_projection import test_source_quality_view

    run_source_http_policy()
    test_source_quality_view()
    test_supplied_landing_approved_alternatives()
    test_optional_role_supersession_blocks_link_follow()
    test_optional_authority_revocation_blocks_link_follow()
    test_optional_role_request_authority()
    test_optional_acquisition_pending_is_not_replayed()
    test_optional_failure_retry_and_interruption()
    test_method_reference_relevance()
    test_bounded_optional_acquisition_and_lookup()
    test_extraction_quality_and_passages()
    test_relevant_link_policy()
    test_project_evidence_lifecycle()
    test_project_collaborator_can_remove_another_users_source_material()
    test_source_material_removal_rejects_guest()
    test_project_evidence_validation()
    test_compiled_evidence_is_never_silently_clipped()
    test_large_source_corpus_dispatch_projection()
    test_pdf_extraction_covers_every_page()
    test_attachment_snapshot_survives_source_removal()
    test_link_snapshot_survives_resume()
    test_verify_legacy_link_snapshot_read_only()
    test_damaged_frozen_link_snapshot_is_not_refetched()
    test_concurrent_link_compilation_preserves_first_committed_snapshot()
    test_versioned_source_reuse_replacement_and_integrity()
    test_versioned_pdf_and_failed_link_retry()
    test_versioned_publication_interruption_and_corrupt_pairs()
    test_unreadable_link_is_retried_without_caching_failure()
    test_denied_link_retains_failure_cause_without_caching()
    test_link_rejects_invalid_utf8()
    test_link_policy_allows_http_and_rejects_unsafe_targets()
    test_enable_disable_and_edit_applies_to_future_session_inputs()
    test_combined_enabled_capacity_and_retained_sources()
    test_distinct_source_material_additions_survive_and_duplicate_additions_collapse()
    test_source_material_edit_rejects_overlap_but_accepts_unrelated_additions()
    test_validated_link_import_survives_network_failure()
    print("Project evidence tests passed.")
