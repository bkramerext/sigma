"""Unified project type catalog, transactional persistence and session safeguards."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import test_environment as _test_environment  # noqa: F401
from fastapi.testclient import TestClient

from sigma import project_types, research_sessions
from sigma.api import app
from sigma.projects import (
    ProjectError,
    create_project,
    create_strategy,
    initialize_project,
    inspect_project,
)


def check_common_catalog_upgrade() -> None:
    """Updating packaged defaults does not migrate a saved project on read."""
    upgraded = project_types._BUILTIN_FILE.read_text(encoding="utf-8")
    catalog = json.loads(upgraded)
    publication = "publication_standards_references"
    old_common = [
        ref
        for ref in catalog["common_references"][publication]
        if ref["name"].startswith(("UW–Madison", "Brandeis University"))
    ]
    promoted = next(
        ref
        for ref in catalog["common_references"][publication]
        if ref["name"] == "Purdue OWL — Reverse Outlining"
    )
    catalog["common_references"][publication] = old_common
    private_ref = {"name": "My reverse outline guide", "url": promoted["url"]}
    extra = {"name": "My other guide", "url": "https://example.org/other-guide"}
    preferences = {"common": {publication: [promoted["url"], old_common[0]["url"]]}}
    preferences["common"][publication].sort(key=str.casefold)

    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        old_file = root / "previous-catalog.json"
        old_file.write_text(json.dumps(catalog), encoding="utf-8")
        with patch.dict(os.environ, {"SIGMA_PROJECTS_ROOT": str(root)}), TestClient(app) as client:
            with patch.object(project_types, "_BUILTIN_FILE", old_file):
                revision = project_types.catalog_revision()
                result = client.put(
                    "/api/project-types",
                    json={
                        "project_types": [],
                        "expected_revision": revision,
                        "common_custom_references": {publication: [private_ref, extra]},
                        "reference_preferences": preferences,
                    },
                )
                assert result.status_code == 200, result.text
                project = create_project("Old catalog project", "Existing work", "mathematical")
                snapshot = inspect_project(project.path).project.project_type_snapshot
                assert snapshot is not None
                assert project_types.reference_preferences() == preferences
                old_project_bytes = (Path(project.path) / "project.json").read_bytes()
                catalog_path = project_types._store_path()
                old_catalog_bytes = catalog_path.read_bytes()

            # Now resolve against the newly shipped catalog, without a write.
            assert catalog_path.read_bytes() == old_catalog_bytes
            assert project_types.reference_preferences() == preferences
            assert project_types.common_custom_references()[publication] == [extra]
            effective = project_types.get_type("mathematical")
            assert effective is not None
            enabled = {ref["url"] for ref in effective.publication_standards_references}
            assert promoted["url"] not in enabled
            assert old_common[0]["url"] not in enabled
            assert extra["url"] in enabled
            assert len(enabled) == 10
            assert (Path(project.path) / "project.json").read_bytes() == old_project_bytes
            assert inspect_project(project.path).project.project_type_snapshot == snapshot
            assert project_types.normalize_project_snapshot(snapshot, "mathematical") == snapshot

            # The existing explicit catalog save is the synchronization boundary.
            loaded = client.get("/api/project-types").json()
            assert loaded["reference_preferences"] == preferences
            assert loaded["common_custom_references"][publication] == [extra]
            saved = client.put(
                "/api/project-types",
                json={
                    "project_types": [],
                    "expected_revision": loaded["revision"],
                    "reference_preferences": loaded["reference_preferences"],
                    "common_custom_references": loaded["common_custom_references"],
                },
            )
            assert saved.status_code == 200, saved.text
            current = inspect_project(project.path).project
            assert current.id == project.project.id
            assert current.project_type_snapshot == effective.record()
            assert snapshot != current.project_type_snapshot
            assert project_types.reference_preferences() == preferences


def check_common_catalog_capacity_upgrade() -> None:
    """Reject overflowing explicit synchronization without dropping a saved selection."""
    catalog = json.loads(project_types._BUILTIN_FILE.read_text(encoding="utf-8"))
    field = "publication_standards_references"
    all_common = catalog["common_references"][field]
    previous = [
        ref for ref in all_common if ref["name"].startswith(("UW–Madison", "Brandeis University"))
    ]
    new_urls = sorted({ref["url"] for ref in all_common} - {ref["url"] for ref in previous})
    catalog["common_references"][field] = previous
    custom = [
        {"name": f"Private guide {index}", "url": f"https://example.org/guide/{index}"}
        for index in range(project_types.MAX_REFERENCES - len(previous) - 1)
    ]
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        old_file = root / "previous-catalog.json"
        old_file.write_text(json.dumps(catalog), encoding="utf-8")
        with patch.dict(os.environ, {"SIGMA_PROJECTS_ROOT": str(root)}), TestClient(app) as client:
            with patch.object(project_types, "_BUILTIN_FILE", old_file):
                result = client.put(
                    "/api/project-types",
                    json={
                        "project_types": [],
                        "expected_revision": project_types.catalog_revision(),
                        "common_custom_references": {field: custom},
                    },
                )
                assert result.status_code == 200, result.text
                project = create_project("Near limit", "Preserve existing work", "mathematical")
                snapshot = project.project.project_type_snapshot
                assert snapshot is not None
                assert len(snapshot[field]) == project_types.MAX_REFERENCES
                project_file = Path(project.path) / "project.json"
                project_bytes = project_file.read_bytes()
                catalog_file = project_types._store_path()
                catalog_bytes = catalog_file.read_bytes()

            loaded = client.get("/api/project-types").json()
            assert loaded["common_custom_references"][field] == sorted(
                custom, key=lambda ref: ref["url"].casefold()
            )
            assert project_file.read_bytes() == project_bytes
            rejected = client.put(
                "/api/project-types",
                json={"project_types": [], "expected_revision": loaded["revision"]},
            )
            assert rejected.status_code == 400, rejected.text
            assert "Disable unneeded references" in rejected.text
            assert catalog_file.read_bytes() == catalog_bytes
            assert project_file.read_bytes() == project_bytes
            assert inspect_project(project.path).project.project_type_snapshot == snapshot
            try:
                create_project("Overflow", "Reject unsafe snapshot", "mathematical")
            except ProjectError as exc:
                assert "Disable unneeded references" in str(exc)
            else:
                raise AssertionError("Created a project with an oversized reference snapshot")

            # A deliberate user selection can restore capacity. Nothing is
            # silently truncated, including existing private references.
            saved = client.put(
                "/api/project-types",
                json={
                    "project_types": [],
                    "expected_revision": loaded["revision"],
                    "reference_preferences": {"common": {field: new_urls}},
                },
            )
            assert saved.status_code == 200, saved.text
            assert inspect_project(project.path).project.project_type_snapshot == snapshot
            assert project_types.reference_preferences() == {"common": {field: new_urls}}


def main() -> None:
    check_common_catalog_upgrade()
    check_common_catalog_capacity_upgrade()
    builtins = project_types.builtin_types()
    ids = {item.id for item in builtins}
    assert len(ids) == 13 and "other" not in ids and {"literature", "medical"} <= ids
    literature = next(item for item in builtins if item.id == "literature")
    assert literature.icon["key"] == "literature"
    medical = next(item for item in builtins if item.id == "medical")
    assert medical.icon["key"] == "medical"
    assert len(medical.icon["elements"][0]["children"]) >= 5
    assert "PRISMA" in medical.research_standards_references[0]["name"]
    assert "ICMJE" in medical.publication_standards_references[0]["name"]
    assert [item.id for item in builtins if (item.behavior or {}).get("lean")] == ["mathematical"]

    # Curated catalog entries stay immutable; all built-in reference guides are
    # enabled for new users and can be independently disabled.
    common = project_types.common_references()
    assert len(common["research_standards_references"]) == 2
    assert {ref["url"] for ref in common["publication_standards_references"]} == {
        "https://writing.wisc.edu/handbook/academicwriting/planresearchpaper/",
        "https://www.brandeis.edu/writing-program/resources/faculty/handouts/concision.html",
        "https://editors.ca/publications/professional-editorial-standards/structural-editing/",
        "https://editors.ca/publications/professional-editorial-standards/stylistic-editing/",
        "https://georgegopen.com/wp-content/uploads/2026/04/the-science-of-scientific-writing-1.pdf",
        "https://owl.purdue.edu/owl/general_writing/the_writing_process/reverse_outlining.html",
        "https://writingcenter.fas.harvard.edu/counterargument",
        "https://writingcenter.fas.harvard.edu/anatomy-body-paragraph",
        "https://writingcenter.fas.harvard.edu/transitions",
        (
            "https://owl.purdue.edu/owl/research_and_citation/using_research/"
            "quoting_paraphrasing_and_summarizing/index.html"
        ),
    }
    # Shared references and one research/publication pair for each discipline
    # must remain distinct, titled, secure-source references.
    all_standards = [
        *(ref for field in project_types.REFERENCE_FIELDS for ref in common[field]),
        *(
            ref
            for item in builtins
            for field in project_types.REFERENCE_FIELDS
            for ref in getattr(item, field)
        ),
    ]
    assert len(all_standards) == 12 + 2 * len(builtins)
    assert len({ref["url"] for ref in all_standards}) == len(all_standards)
    assert all(ref["name"].strip() and ref["url"].startswith("https://") for ref in all_standards)
    builtins_by_id = {item.id: item for item in builtins}
    # Every discipline contributes a curated pair beyond the shared guidance.
    assert {
        ref["url"]
        for item in builtins
        for field in project_types.REFERENCE_FIELDS
        for ref in getattr(item, field)
    }.isdisjoint({ref["url"] for field in project_types.REFERENCE_FIELDS for ref in common[field]})
    builtins_by_id = {item.id: item for item in builtins}
    # Regression checks for the compact methodology guides: no textbooks or
    # oversized handbooks, and no dead Army War College/Buffalo URLs.
    assert builtins_by_id["chemistry"].research_standards_references[0]["url"] == (
        "https://www.chemistry.ucla.edu/undergraduate/undergraduate-research/"
        "research-proposal-guidelines/"
    )
    assert builtins_by_id["mathematical"].research_standards_references[0]["url"] == (
        "https://dummit.cos.northeastern.edu/teaching_fa19_1365/1365_problemsolving"
    )
    assert (
        builtins_by_id["military"]
        .publication_standards_references[0]["url"]
        .endswith("/VDF%20Decision%20Paper.pdf")
    )
    # Plain, substantive HTML is acceptable along with compact PDFs and Markdown;
    # do not require PDF-only links when the source itself has a clean text body.
    for identifier, item in builtins_by_id.items():
        assert len(item.research_standards_references) == 1, identifier
        assert len(item.publication_standards_references) == 1, identifier
        effective = project_types.get_type(identifier)
        assert effective is not None
        for field in project_types.REFERENCE_FIELDS:
            own = getattr(item, field)
            assert all(ref["name"].strip() and ref["url"].startswith("https://") for ref in own)
            inherited = getattr(effective, field)
            assert len(inherited) == 1 + len(common[field]), (identifier, field)
            assert {ref["url"] for ref in own} <= {ref["url"] for ref in inherited}

    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        with patch.dict(os.environ, {"SIGMA_PROJECTS_ROOT": str(root)}), TestClient(app) as client:
            before = client.get("/api/project-types").json()
            assert before["common_references"] == common
            assert "builtin_references" not in before
            default_disabled = before["reference_preferences"]
            assert default_disabled == {}
            legacy_disabled = {
                "common": {field: [ref["url"] for ref in refs] for field, refs in common.items()}
            }
            assert len(project_types.common_research_references()) == 2
            # Invalid preferences may not change curated catalog definitions.
            rejected = client.put(
                "/api/project-types",
                json={
                    "project_types": [],
                    "expected_revision": before["revision"],
                    "reference_preferences": {
                        "common": {
                            "hidden_research": [common["research_standards_references"][0]["url"]]
                        }
                    },
                },
            )
            assert rejected.status_code == 400, rejected.text
            assert client.get("/api/project-types").json()["revision"] == before["revision"]
            assert client.get("/api/project-types").json()["common_references"] == common

            # One shared research reference enabled; the other shared references
            # remain off. Turn off mathematical research reference independently.
            math_ref = builtins_by_id["mathematical"].research_standards_references[0]["url"]
            custom_preferences = {
                "common": {
                    "research_standards_references": [
                        common["research_standards_references"][1]["url"]
                    ],
                    "publication_standards_references": [
                        ref["url"] for ref in common["publication_standards_references"]
                    ],
                },
                "mathematical": {"research_standards_references": [math_ref]},
            }
            updated = client.put(
                "/api/project-types",
                json={
                    "project_types": [],
                    "expected_revision": before["revision"],
                    "reference_preferences": custom_preferences,
                },
            )
            assert updated.status_code == 200, updated.text
            assert (
                client.get("/api/project-types").json()["reference_preferences"]
                == custom_preferences
            )
            enabled_math = project_types.get_type("mathematical")
            assert enabled_math is not None
            assert {ref["url"] for ref in enabled_math.research_standards_references} == {
                common["research_standards_references"][0]["url"]
            }
            # Other disciplines keep their own guides and no publication common references.
            enabled_physics = project_types.get_type("physics")
            assert enabled_physics is not None
            assert len(enabled_physics.research_standards_references) == 2
            assert len(enabled_physics.publication_standards_references) == 1
            from sigma import research_method_sources

            methods, _ = research_method_sources._effective_sources("mathematical")
            assert {ref["url"] for ref in methods} == {
                common["research_standards_references"][0]["url"]
            }
            # Saving unrelated custom types through an older API client must
            # preserve saved reference choices rather than silently resetting them.
            revision = updated.json()["revision"]
            older = client.put(
                "/api/project-types",
                json={"project_types": [], "expected_revision": revision},
            )
            assert older.status_code == 200, older.text
            assert project_types.reference_preferences() == custom_preferences

            # Restore defaults so remaining catalog tests run in their
            # original subject-only configuration.
            restored = client.put(
                "/api/project-types",
                json={
                    "project_types": [],
                    "expected_revision": older.json()["revision"],
                    "reference_preferences": default_disabled,
                },
            )
            assert restored.status_code == 200, restored.text
            restored_type = project_types.get_type("mathematical")
            assert restored_type is not None
            assert len(restored_type.research_standards_references) == 3

            # Per-user shared additions do not replace or remove curated guides.
            catalog = client.get("/api/project-types").json()
            research_ref = {"name": "User research guide", "url": "https://example.org/research"}
            publication_ref = {
                "name": "User publication guide",
                "url": "https://example.org/publication",
            }
            additions = {
                "research_standards_references": [research_ref],
                "publication_standards_references": [publication_ref],
            }
            saved = client.put(
                "/api/project-types",
                json={
                    "project_types": [],
                    "expected_revision": catalog["revision"],
                    "common_custom_references": additions,
                },
            )
            assert saved.status_code == 200, saved.text
            current = client.get("/api/project-types").json()
            assert current["common_references"] == common
            assert current["common_custom_references"] == additions
            assert project_types.common_custom_references() == additions
            assert {ref["url"] for ref in project_types.common_research_references()} == {
                research_ref["url"],
                *(ref["url"] for ref in common["research_standards_references"]),
            }
            # Legacy updates and independent toggle changes preserve additions.
            older = client.put(
                "/api/project-types",
                json={"project_types": [], "expected_revision": current["revision"]},
            )
            assert older.status_code == 200, older.text
            assert project_types.common_custom_references() == additions
            hidden = {
                **legacy_disabled,
                "common": {
                    **legacy_disabled["common"],
                    "research_standards_references": [
                        *legacy_disabled["common"]["research_standards_references"],
                        research_ref["url"],
                    ],
                },
            }
            disabled = client.put(
                "/api/project-types",
                json={
                    "project_types": [],
                    "expected_revision": older.json()["revision"],
                    "reference_preferences": hidden,
                },
            )
            assert disabled.status_code == 200, disabled.text
            assert project_types.common_research_references() == ()
            # Removing a disabled custom guide must also clear its preference.
            removed = client.put(
                "/api/project-types",
                json={
                    "project_types": [],
                    "expected_revision": disabled.json()["revision"],
                    "reference_preferences": default_disabled,
                    "common_custom_references": {
                        "research_standards_references": [],
                        "publication_standards_references": [publication_ref],
                    },
                },
            )
            assert removed.status_code == 200, removed.text
            assert len(project_types.common_research_references()) == 2
            # An attempt to replace a curated default is rejected atomically.
            bad = client.put(
                "/api/project-types",
                json={
                    "project_types": [],
                    "expected_revision": removed.json()["revision"],
                    "common_custom_references": {
                        "research_standards_references": [
                            {
                                "name": "Override",
                                "url": common["research_standards_references"][0]["url"],
                            }
                        ],
                    },
                },
            )
            assert bad.status_code == 400, bad.text
            assert client.get("/api/project-types").json()["revision"] == removed.json()["revision"]

            # Add removable user-owned references to an otherwise immutable built-in type.
            before_builtin = client.get("/api/project-types").json()
            math_builtin = next(
                item for item in before_builtin["project_types"] if item["id"] == "mathematical"
            )
            builtin_research = {
                "name": "Additional mathematics method",
                "url": "https://example.org/math-method",
            }
            builtin_publication = {
                "name": "Additional mathematics publication guide",
                "url": "https://example.org/math-writing",
            }
            math_additions = {
                "mathematical": {
                    "research_standards_references": [builtin_research],
                    "publication_standards_references": [builtin_publication],
                }
            }
            updated_builtin = client.put(
                "/api/project-types",
                json={
                    "project_types": [],
                    "expected_revision": before_builtin["revision"],
                    "builtin_custom_references": math_additions,
                },
            )
            assert updated_builtin.status_code == 200, updated_builtin.text
            current_builtin = client.get("/api/project-types").json()
            assert current_builtin["builtin_custom_references"] == math_additions
            assert (
                next(
                    item
                    for item in current_builtin["project_types"]
                    if item["id"] == "mathematical"
                )
                == math_builtin
            )
            effective_math = project_types.get_type("mathematical")
            assert effective_math is not None
            assert builtin_research in effective_math.research_standards_references
            assert builtin_publication in effective_math.publication_standards_references
            from sigma import research_method_sources

            sources, _ = research_method_sources._effective_sources("mathematical")
            assert builtin_research["url"] in {item["url"] for item in sources}
            # Older API clients must preserve additions made in the editor.
            legacy_builtin = client.put(
                "/api/project-types",
                json={
                    "project_types": [],
                    "expected_revision": current_builtin["revision"],
                },
            )
            assert legacy_builtin.status_code == 200, legacy_builtin.text
            assert project_types.builtin_custom_references() == math_additions
            # Built-in defaults cannot be replaced, even by a user's overlay.
            rejected_builtin = client.put(
                "/api/project-types",
                json={
                    "project_types": [],
                    "expected_revision": legacy_builtin.json()["revision"],
                    "builtin_custom_references": {
                        "mathematical": {
                            "research_standards_references": [
                                {
                                    "name": "Replace curated guide",
                                    "url": math_builtin["research_standards_references"][0]["url"],
                                }
                            ]
                        }
                    },
                },
            )
            assert rejected_builtin.status_code == 400, rejected_builtin.text
            assert project_types.builtin_custom_references() == math_additions
            # Disable and remove custom additions without changing the built-in records.
            hidden_builtin = client.put(
                "/api/project-types",
                json={
                    "project_types": [],
                    "expected_revision": legacy_builtin.json()["revision"],
                    "reference_preferences": {
                        **default_disabled,
                        "mathematical": {
                            "research_standards_references": [builtin_research["url"]]
                        },
                    },
                },
            )
            assert hidden_builtin.status_code == 200, hidden_builtin.text
            disabled_math = project_types.get_type("mathematical")
            assert disabled_math is not None
            assert builtin_research not in disabled_math.research_standards_references
            removed_builtin = client.put(
                "/api/project-types",
                json={
                    "project_types": [],
                    "expected_revision": hidden_builtin.json()["revision"],
                    "builtin_custom_references": {},
                    "reference_preferences": default_disabled,
                },
            )
            assert removed_builtin.status_code == 200, removed_builtin.text
            assert project_types.builtin_custom_references() == {}
            restored_math = project_types.get_type("mathematical")
            assert restored_math is not None
            restored_research_urls = {
                ref["url"] for ref in restored_math.research_standards_references
            }
            expected_research_urls = {
                ref["url"] for ref in builtins_by_id["mathematical"].research_standards_references
            } | {ref["url"] for ref in common["research_standards_references"]}
            assert restored_research_urls == expected_research_urls

    from sigma.reference_titles import _TitleParser, resolve_title

    parsed_title = _TitleParser()
    parsed_title.feed(
        '<html><head><title>Fallback</title><meta property="og:title" '
        'content="Preferred &amp; Tested"></head></html>'
    )
    assert parsed_title.og_title == "Preferred & Tested"
    assert resolve_title("http://127.0.0.1/secret") is None
    assert resolve_title("file:///etc/passwd") is None

    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        first = root / "first"
        second = root / "second"
        first.mkdir()
        second.mkdir()
        with patch.dict(os.environ, {"SIGMA_PROJECTS_ROOT": str(first)}):
            created = project_types.save_type(
                {
                    "name": "Field Notes",
                    "scope": "Field research",
                    "icon": _placeholder(),
                    "description": "Saved locally",
                    "based_on": "literature",
                    "research_standards_references": [],
                    "publication_standards_references": [],
                }
            )
            assert created.user_defined and created.origin == "literature"
            assert "description" not in created.record()
            assert project_types._store_path().stat().st_mode & 0o777 == 0o600
            assert (
                next(item for item in project_types.custom_types() if item.id == created.id)
                == created
            )
            resolved = project_types.get_type(created.id)
            assert resolved is not None and resolved.icon["key"] == "literature"
            assert project_types.safe_project_snapshot(created.record())
            normalized_snapshot = project_types.normalize_project_snapshot(
                created.record(), created.id
            )
            assert normalized_snapshot is not None
            assert normalized_snapshot["name"] == "Field Notes"
            assert "description" not in normalized_snapshot
            # Preferences are isolated to the currently selected user workspace.
            assert len(project_types.common_research_references()) == 2
            project_types.replace_custom_types(
                [created.record()],
                expected_revision=project_types.catalog_revision(),
                reference_preferences_update={},
            )
            assert len(project_types.common_research_references()) == 2
            for invalid in (
                {"name": "field notes", "scope": "duplicate", "icon": _placeholder()},
                {
                    "name": "Bad URL",
                    "scope": "Research",
                    "icon": _placeholder(),
                    "research_standards_references": ["javascript:alert(1)"],
                },
                *[
                    {
                        "name": f"Bad URL {index}",
                        "scope": "Research",
                        "icon": _placeholder(),
                        "research_standards_references": [url],
                    }
                    for index, url in enumerate(
                        (
                            "https://example.com:invalid/path",
                            "https://[broken/path",
                            "https://example.com:99999/",
                        ),
                        start=1,
                    )
                ],
            ):
                try:
                    project_types.save_type(invalid)
                except ProjectError:
                    pass
                else:
                    raise AssertionError("invalid custom project type was accepted")
        with patch.dict(os.environ, {"SIGMA_PROJECTS_ROOT": str(second)}):
            assert project_types.custom_types() == []
            assert len(project_types.common_research_references()) == 2
            assert (
                project_types.reference_preferences()
                == project_types._default_reference_preferences()
            )

    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        with patch.dict(os.environ, {"SIGMA_PROJECTS_ROOT": str(root)}), TestClient(app) as client:
            catalog = client.get("/api/project-types")
            assert catalog.status_code == 200
            revision = catalog.json()["revision"]
            placeholder = _placeholder()
            for bad_url in (
                "https://example.com:invalid/path",
                "https://[broken/path",
                "https://example.com:99999/",
            ):
                invalid = _record("bad-reference", "Bad reference", "Research", placeholder)
                invalid["research_standards_references"] = [bad_url]
                response = client.put(
                    "/api/project-types",
                    json={"project_types": [invalid], "expected_revision": revision},
                )
                assert response.status_code == 400, (bad_url, response.status_code, response.text)
                assert client.get("/api/project-types").json()["revision"] == revision
                assert project_types.custom_types() == []
            # References are normalized on Save: blanks and equivalent URLs
            # vanish, while a case-sensitive path remains distinct.
            clean = _record("ref-cleanup", "Reference Cleanup", "Testing URLs", placeholder)
            clean["research_standards_references"] = [
                " ",
                "HTTP://EXAMPLE.ORG:80/style.html",
                "http://example.org/style.html",
                "http://example.org/STYLE.html",
                "",
            ]
            clean["publication_standards_references"] = [
                "https://example.com:443/guide",
                "https://EXAMPLE.COM/guide",
                "   ",
            ]
            clean_response = client.put(
                "/api/project-types",
                json={"project_types": [clean], "expected_revision": revision},
            )
            assert clean_response.status_code == 200, clean_response.text
            cleaned = next(
                item
                for item in clean_response.json()["project_types"]
                if item["id"] == "ref-cleanup"
            )
            assert [item["url"] for item in cleaned["research_standards_references"]] == [
                "http://example.org/style.html",
                "http://example.org/STYLE.html",
            ]
            assert cleaned["publication_standards_references"] == [
                {"name": "https://example.com/guide", "url": "https://example.com/guide"},
            ]
            # Named records survive normalization; old URL strings stay readable.
            assert all(
                reference["name"] == reference["url"]
                for reference in cleaned["research_standards_references"]
            )
            named = _record("named-reference", "Named Reference", "Named tests", placeholder)
            named["research_standards_references"] = [
                {"name": "A Human-Readable Title", "url": "https://example.org/a-paper"}
            ]
            named_response = client.put(
                "/api/project-types",
                json={
                    "project_types": [clean, named],
                    "expected_revision": clean_response.json()["revision"],
                },
            )
            assert named_response.status_code == 200, named_response.text
            saved_named = next(
                item
                for item in named_response.json()["project_types"]
                if item["id"] == "named-reference"
            )
            assert saved_named["research_standards_references"] == [
                {"name": "A Human-Readable Title", "url": "https://example.org/a-paper"}
            ]
            revision = named_response.json()["revision"]
            clear_response = client.put(
                "/api/project-types",
                json={
                    "project_types": [],
                    "expected_revision": revision,
                    "confirmed_removals": {"ref-cleanup": 0, "named-reference": 0},
                },
            )
            assert clear_response.status_code == 200, clear_response.text
            revision = clear_response.json()["revision"]

            parent = _record("draft-parent", "Draft parent", "Copied scope", placeholder)
            child = _record(
                "draft-child",
                "Derived child",
                "Independent copied scope",
                placeholder,
                "draft-parent",
            )
            saved = client.put(
                "/api/project-types",
                json={
                    "project_types": [parent, child],
                    "expected_revision": revision,
                },
            )
            assert saved.status_code == 200, saved.text
            assert len(saved.json()["project_types"]) == 2

            # Cross-draft based_on is a provenance hint only: the saved fields are independent.
            child_saved = next(
                item for item in saved.json()["project_types"] if item["id"] == "draft-child"
            )
            assert child_saved["based_on"] == "draft-parent"
            assert child_saved["scope"] == "Independent copied scope"
            parent["scope"] = "Parent later changed"
            edited = client.put(
                "/api/project-types",
                json={
                    "project_types": [parent, child_saved],
                    "expected_revision": saved.json()["revision"],
                },
            )
            assert edited.status_code == 200, edited.text
            assert (
                next(
                    item for item in edited.json()["project_types"] if item["id"] == "draft-child"
                )["scope"]
                == "Independent copied scope"
            )

            # Stale catalog revisions reject the whole Save, including staged removals.
            stale = client.get("/api/project-types").json()
            other = _record("concurrent", "Concurrent", "Concurrent edit", placeholder)
            changed = client.put(
                "/api/project-types",
                json={
                    "project_types": [parent, child_saved, other],
                    "expected_revision": stale["revision"],
                },
            )
            assert changed.status_code == 200, changed.text
            conflict = client.put(
                "/api/project-types",
                json={
                    "project_types": [child_saved],
                    "expected_revision": stale["revision"],
                    "confirmed_removals": {"draft-parent": 0},
                },
            )
            assert (
                conflict.status_code == 400 and project_types.get_type("draft-parent") is not None
            )

            # A change in project usage after confirmation also rejects the atomic Save.
            child_project = create_project(
                "Saved child", "Retain its copied context", "draft-child"
            )
            child_usage = client.get("/api/project-types/draft-child/usage").json()["project_count"]
            assert child_usage == 1
            stale_usage = client.put(
                "/api/project-types",
                json={
                    "project_types": [parent, other],
                    "expected_revision": changed.json()["revision"],
                    "confirmed_removals": {"draft-child": 0},
                },
            )
            assert (
                stale_usage.status_code == 400 and project_types.get_type("draft-child") is not None
            )

            # Deleting the original leaves the derived type intact, including after edit/reopen.
            remove_parent = client.put(
                "/api/project-types",
                json={
                    "project_types": [child_saved, other],
                    "expected_revision": changed.json()["revision"],
                    "confirmed_removals": {"draft-parent": 0},
                },
            )
            assert remove_parent.status_code == 200, remove_parent.text
            assert project_types.get_type("draft-parent") is None
            retained_child = project_types.get_type("draft-child")
            assert retained_child is not None and retained_child.based_on == "draft-parent"
            assert retained_child.scope == "Independent copied scope"
            reopen = client.get("/api/project-types").json()
            edit_after_origin_delete = client.put(
                "/api/project-types",
                json={
                    "project_types": [retained_child.record(), other],
                    "expected_revision": reopen["revision"],
                },
            )
            assert edit_after_origin_delete.status_code == 200, edit_after_origin_delete.text

            # Delete with confirmed usage, preserve project identity/snapshot, then explicitly continue.
            usage = client.get("/api/project-types/draft-child/usage").json()["project_count"]
            assert usage == 1
            latest = client.get("/api/project-types").json()
            deleted = client.put(
                "/api/project-types",
                json={
                    "project_types": [other],
                    "expected_revision": latest["revision"],
                    "confirmed_removals": {"draft-child": usage},
                },
            )
            assert deleted.status_code == 200, deleted.text
            persisted = inspect_project(child_project.path).project
            assert persisted.investigation_type == "draft-child"
            assert persisted.project_type_snapshot is not None
            assert persisted.project_type_snapshot["scope"] == "Independent copied scope"
            strategy = create_strategy(
                child_project.path, "Read", "Inspect saved sources."
            ).project.strategies[0]
            try:
                research_sessions.mock_session(
                    child_project.path, strategy.id, str(uuid4()), "completed"
                )
            except ProjectError as exc:
                assert "unavailable" in str(exc)
            else:
                raise AssertionError("deleted project type silently started a session")
            session = research_sessions.mock_session(
                child_project.path, strategy.id, str(uuid4()), "completed", True
            )
            assert session["use_saved_project_type_settings"] is True
            assert session["project_type_snapshot"]["name"] == "Derived child"
            assert research_sessions._saved_project_type_context(session) == {
                "name": "Derived child",
                "scope": "Independent copied scope",
                "description": "",
                "behavior": {},
            }

            # Old default projects without a snapshot remain readable but cannot start silently.
            legacy = initialize_project(
                root / "legacy-default.sigma", "Legacy default", "Old saved work"
            )
            legacy_strategy = create_strategy(
                legacy.path, "Legacy", "Keep old work safe."
            ).project.strategies[0]
            assert inspect_project(legacy.path).project.project_type_snapshot is None
            try:
                research_sessions.mock_session(
                    legacy.path, legacy_strategy.id, str(uuid4()), "completed", True
                )
            except ProjectError as exc:
                assert "safe saved settings" in str(exc)
            else:
                raise AssertionError(
                    "legacy default without snapshot bypassed the missing-type safeguard"
                )

            # Existing projects use the OWNER's effective standards snapshot.
            # A collaborator's private catalog must not redefine those rules.
            # Editing by type ID updates future work without changing project
            # identity, saved strategies or previously frozen Session snapshots.
            standards = _record(
                "shared-standards",
                "Shared Standards",
                "Initial guidance",
                _placeholder(),
            )
            standards["research_standards_references"] = [
                {"name": "Research v1", "url": "https://example.org/research-v1"}
            ]
            standards["publication_standards_references"] = [
                {"name": "Publication v1", "url": "https://example.org/publication-v1"}
            ]
            previous_catalog = client.get("/api/project-types").json()
            custom_records = [
                item for item in previous_catalog["project_types"] if item["user_defined"]
            ]
            saved_standards = client.put(
                "/api/project-types",
                json={
                    "project_types": [*custom_records, standards],
                    "expected_revision": previous_catalog["revision"],
                },
            )
            assert saved_standards.status_code == 200, saved_standards.text
            shared_project = create_project(
                "Standards propagation",
                "Preserve source and future guidance",
                "shared-standards",
            )
            preserved_id = shared_project.project.id
            created_strategy = create_strategy(
                shared_project.path, "Existing evidence", "Do not replace history"
            ).project.strategies[0]
            snapshot_before = inspect_project(shared_project.path).project.project_type_snapshot
            assert snapshot_before is not None
            assert any(
                item["url"] == "https://example.org/research-v1"
                for item in snapshot_before["research_standards_references"]
            )
            standards["scope"] = "Revised guidance from the project owner"
            standards["research_standards_references"] = [
                {"name": "Research v2", "url": "https://example.org/research-v2"}
            ]
            standards["publication_standards_references"] = [
                {"name": "Publication v2", "url": "https://example.org/publication-v2"}
            ]
            revised_catalog = client.get("/api/project-types").json()
            changed_standards = client.put(
                "/api/project-types",
                json={
                    "project_types": [*custom_records, standards],
                    "expected_revision": revised_catalog["revision"],
                },
            )
            assert changed_standards.status_code == 200, changed_standards.text
            after_standard_change = inspect_project(shared_project.path).project
            assert after_standard_change.id == preserved_id
            assert after_standard_change.strategies[0] == created_strategy
            assert after_standard_change.project_type_snapshot != snapshot_before
            assert after_standard_change.project_type_snapshot is not None
            assert after_standard_change.project_type_snapshot["scope"] == standards["scope"]
            for field, suffix in (
                ("research_standards_references", "research-v2"),
                ("publication_standards_references", "publication-v2"),
            ):
                assert any(
                    item["url"] == f"https://example.org/{suffix}"
                    for item in after_standard_change.project_type_snapshot[field]
                )
            assert "https://example.org/research-v1" not in {
                item["url"]
                for item in after_standard_change.project_type_snapshot[
                    "research_standards_references"
                ]
            }
            # No-op catalog saves may be accepted but must not rewrite an
            # unchanged project snapshot or truncate existing project data.
            before_noop = (Path(shared_project.path) / "project.json").read_bytes()
            stable_catalog = client.get("/api/project-types").json()
            unchanged = client.put(
                "/api/project-types",
                json={
                    "project_types": [*custom_records, standards],
                    "expected_revision": stable_catalog["revision"],
                },
            )
            assert unchanged.status_code == 200, unchanged.text
            assert (Path(shared_project.path) / "project.json").read_bytes() == before_noop

            # The image service is intentionally absent from this PR; a fresh account needs no setup.
            assert (
                client.post("/api/project-types/icon", json={"name": "x", "scope": "y"}).status_code
                == 405
            )
    print(
        "PASS catalog, placeholder creation without AI, owner isolation, draft bases, transactional removal, snapshots, legacy safeguard and explicit session continuation"
    )


def _placeholder() -> dict[str, object]:
    return project_types.placeholder_icon()


def _record(
    identifier: str, name: str, scope: str, icon: dict[str, object], based_on: str | None = None
) -> dict[str, object]:
    return {
        "id": identifier,
        "name": name,
        "scope": scope,
        "description": "",
        "based_on": based_on,
        "origin": based_on,
        "user_defined": True,
        "icon": icon,
        "research_standards_references": [],
        "publication_standards_references": [],
        "behavior": {},
    }


if __name__ == "__main__":
    main()
