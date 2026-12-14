"""Lossless, portable snapshot of a legacy SIGMA project directory.

This module deliberately does not mutate live storage. The snapshot includes all
regular files, including research sessions, evidence and artifacts, so callers
can verify round trips before migrating project paths.
"""

from __future__ import annotations

import base64
import binascii
import fcntl
import json
import os
import stat
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sigma import project_collaboration
from sigma.zstd_codec import (
    MAX_BUNDLE_BYTES,
    MAX_COMPRESSED_MEMBER_BYTES,
    MAX_MEMBER_BYTES,
    ZstdCodecError,
    compress,
    decompress,
)

FORMAT = "sigma.project.bundle"
LEGACY_VERSION = 1
LEGACY_PORTABLE_VERSION = 2
VERSION = 3
PORTABLE_VERSION = 3
_PORTABLE_ENCODING_FIELD = "$sigma_bundle_encoding"
_COMPRESSED_ENCODING = "zstd+base64"


class BundleError(ValueError):
    """A project cannot be bundled or restored safely."""


def reject_matched_arm_publication(members: dict[str, bytes]) -> None:
    """A portable archive is not a transferable bounded experiment claim.

    Reject even malformed marker values. Publication into another executable
    project cannot prove the registry's original owner, path and session slot.
    Export and inspection intentionally do not use this guard.
    """
    for name, raw in members.items():
        if not name.startswith("research-sessions/") or not name.endswith(".json"):
            continue
        if name in {
            "research-sessions/limits.json",
            "research-sessions/sequence.json",
            "research-sessions/obligation-ids.json",
        }:
            continue
        try:
            record = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            # Ordinary historical unreadable members retain their existing
            # validation behavior; they are not executable session records.
            continue
        if isinstance(record, dict) and "matched_arm_admission" in record:
            raise BundleError(
                "Bounded experiment sessions may be exported for archival inspection, "
                "but cannot be copied, imported, restored or migrated into another project."
            )


def private_diagnostic_member(name: str) -> bool:
    return name == "diagnostics" or name.startswith("diagnostics/")


def without_private_diagnostics(members: dict[str, bytes]) -> dict[str, bytes]:
    return {name: data for name, data in members.items() if not private_diagnostic_member(name)}


def _files(directory: Path, *, include_private: bool = True) -> dict[str, bytes]:
    if directory.is_symlink() or not directory.is_dir():
        raise BundleError("Project source must be a real directory")
    entries: dict[str, bytes] = {}
    total_size = 0
    for root, dirs, files in os.walk(directory, followlinks=False):
        dirs.sort()
        files.sort()
        if Path(root) == directory:
            # Private members use their own bounded, validated descriptor read.
            dirs[:] = [name for name in dirs if name != "diagnostics"]
            files = [name for name in files if name != "diagnostics"]
        if any(name in files for name in dirs):
            raise BundleError("Project contains conflicting file and directory names")
        for name in dirs:
            child = Path(root) / name
            if child.is_symlink():
                raise BundleError("Symbolic links are not allowed in project storage")
        for name in files:
            child = Path(root) / name
            info = child.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise BundleError("Only regular project files can be bundled")
            if info.st_size > MAX_MEMBER_BYTES or total_size + info.st_size > MAX_BUNDLE_BYTES:
                raise BundleError("Project bundle exceeds allowed member or total size")
            relative = child.relative_to(directory).as_posix()
            data = child.read_bytes()
            total_size += len(data)
            if len(data) > MAX_MEMBER_BYTES or total_size > MAX_BUNDLE_BYTES:
                raise BundleError("Project bundle exceeds allowed member or total size")
            entries[relative] = data
    if "project.json" not in entries:
        raise BundleError("Project has no project.json")
    try:
        document = json.loads(entries["project.json"])
    except (ValueError, UnicodeDecodeError) as exc:
        raise BundleError("Invalid source project document") from exc
    if not isinstance(document, dict) or type(document.get("schema_version")) is not int:
        raise BundleError("Invalid source project schema")
    if not 1 <= document["schema_version"] <= 13:
        raise BundleError("Unsupported source project schema")
    if include_private and os.path.lexists(directory / "diagnostics"):
        from sigma import project_diagnostic_bundle

        entries.update(
            project_diagnostic_bundle.read_passive(
                directory, entries, budget=MAX_BUNDLE_BYTES - total_size
            )
        )
    return entries


def snapshot(directory: str | Path) -> dict[str, Any]:
    """Capture every project file, without omitting binary evidence or artifacts."""
    return stored_bundle(_files(Path(directory)))


def encode(directory: str | Path) -> bytes:
    members = _files(Path(directory), include_private=False)
    return (
        json.dumps(portable_bundle(members), ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")


def _compressed_member(data: bytes) -> dict[str, Any]:
    """Every Base64 member in v3 contains one compressed Zstandard frame."""
    if not isinstance(data, bytes) or len(data) > MAX_MEMBER_BYTES:
        raise BundleError("Project bundle member exceeds allowed size")
    try:
        frame = compress(data)
    except ZstdCodecError as exc:
        raise BundleError(str(exc)) from exc
    return {
        _PORTABLE_ENCODING_FIELD: _COMPRESSED_ENCODING,
        "size": len(data),
        "data": base64.b64encode(frame).decode("ascii"),
    }


def stored_bundle(members: dict[str, bytes]) -> dict[str, Any]:
    """Encode *all* single-file project members with zstd before Base64."""
    if sum(len(data) for data in members.values()) > MAX_BUNDLE_BYTES:
        raise BundleError("Project bundle exceeds allowed total size")
    return {
        "format": FORMAT,
        "version": VERSION,
        "files": {name: _compressed_member(data) for name, data in sorted(members.items())},
    }


def portable_bundle(members: dict[str, bytes]) -> dict[str, Any]:
    """Make a readable interchange bundle from project member bytes.

    JSON files are embedded as JSON values and UTF-8 files as text. Only binary
    files need Base64. Operational lock files are regenerated by the runtime.
    """
    files: dict[str, Any] = {}
    total_size = 0
    for name, data in sorted(members.items()):
        if Path(name).name.endswith(".lock"):
            continue
        total_size += len(data)
        if len(data) > MAX_MEMBER_BYTES or total_size > MAX_BUNDLE_BYTES:
            raise BundleError("Project bundle exceeds allowed member or total size")
        if name.endswith(".json"):
            try:
                files[name] = json.loads(data)
                continue
            except (ValueError, UnicodeDecodeError):
                try:
                    content = data.decode("utf-8")
                except UnicodeDecodeError:
                    files[name] = _compressed_member(data)
                else:
                    files[name] = {_PORTABLE_ENCODING_FIELD: "text", "data": content}
                continue
        try:
            files[name] = data.decode("utf-8")
        except UnicodeDecodeError:
            files[name] = _compressed_member(data)
    return {"format": FORMAT, "version": PORTABLE_VERSION, "files": files}


def bundle_project_document(bundle: dict[str, Any]) -> dict[str, Any]:
    """Read the project document from either a stored or portable bundle."""
    try:
        document = json.loads(_decode(bundle)["project.json"])
    except (KeyError, ValueError, UnicodeDecodeError) as exc:
        raise BundleError("Project bundle has no valid project document") from exc
    if not isinstance(document, dict):
        raise BundleError("Project bundle has no valid project document")
    return document


def rename_bundle_project(bundle: dict[str, Any], title: str) -> dict[str, Any]:
    """Preserve the edit-history chain when importing under another title."""
    from sigma.projects import ProjectError
    from sigma.projects import _decode as validate_project

    members = _decode(bundle)
    try:
        document = json.loads(members["project.json"])
        validate_project(document)
        if document["title"] == title:
            return portable_bundle(members)
        if document["schema_version"] >= 6:
            previous = {
                "title": document["title"],
                "problem": document["problem"],
                "investigation_type": document.get(
                    "investigation_type", document.get("research_mode", "default")
                ),
                "ai_model": document.get("ai_model", "gpt-6.1-sol"),
                "reasoning_effort": document.get("reasoning_effort", "high"),
                "difficulty": document.get("difficulty"),
                "show_advanced_outcome_details": document.get(
                    "show_advanced_outcome_details", False
                ),
            }
            if document["schema_version"] >= 13:
                previous["desired_outcomes"] = document["desired_outcomes"]
                previous["paper_requirements"] = document["paper_requirements"]
            latest = datetime.fromisoformat(document["events"][-1]["timestamp"])
            stamp = max(datetime.now(UTC), latest).isoformat()
            document["events"].append(
                {
                    "sequence": len(document["events"]) + 1,
                    "kind": "project.updated",
                    "timestamp": stamp,
                    "project_change": {
                        "previous": previous,
                        "current": {**previous, "title": title},
                    },
                }
            )
        document["title"] = title
        validate_project(document)
        members["project.json"] = (
            json.dumps(document, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
    except (KeyError, TypeError, ValueError, UnicodeDecodeError, ProjectError) as exc:
        raise BundleError("Project bundle has no valid project document") from exc
    return portable_bundle(members)


def _member_name(name: str) -> str:
    """Normalize legacy directory project members for single-file storage."""
    if name.startswith("papers/.snapshots/"):
        return "artifacts/papers/snapshots/" + name[len("papers/.snapshots/") :]
    if name.startswith("papers/"):
        return "artifacts/papers/" + name[len("papers/") :]
    if name.startswith("agentic-runs/"):
        return "evidence/agentic-runs/" + name[len("agentic-runs/") :]
    return name


def _normalized_import_members(members: dict[str, bytes]) -> dict[str, bytes]:
    """Retain *every* input member; reject aliases that would overwrite data."""
    normalized: dict[str, bytes] = {}
    for name, data in members.items():
        target = _member_name(name)
        if target in normalized:
            raise BundleError(f"Project bundle contains conflicting artifact paths: {target}")
        normalized[target] = data
    return normalized


def _verify_imported_papers(members: dict[str, bytes]) -> None:
    """Fail before publication if any archived paper is incomplete/corrupt."""
    import hashlib
    import re

    for name, raw in members.items():
        if re.fullmatch(r"artifacts/papers/[0-9a-f]{32}\.json", name) is None:
            continue
        paper_id = name.rsplit("/", 1)[1][:-5]
        try:
            record = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise BundleError(f"Unreadable paper record in import: {name}") from exc
        if not isinstance(record, dict) or record.get("paper_id") != paper_id:
            raise BundleError(f"Invalid paper identity in import: {name}")
        pdf_name = f"artifacts/papers/{paper_id}.pdf"
        pdf = members.get(pdf_name)
        if pdf is None:
            raise BundleError(f"Paper PDF is missing from import: {paper_id}")
        expected_pdf_digest = record.get("pdf_sha256")
        expected_pdf_size = record.get("pdf_size_bytes")
        if expected_pdf_digest is not None and (
            not isinstance(expected_pdf_digest, str)
            or hashlib.sha256(pdf).hexdigest() != expected_pdf_digest
        ):
            raise BundleError(f"Paper PDF hash mismatch in import: {paper_id}")
        if expected_pdf_size is not None and (
            type(expected_pdf_size) is not int or len(pdf) != expected_pdf_size
        ):
            raise BundleError(f"Paper PDF length mismatch in import: {paper_id}")
        tex_name = f"artifacts/papers/{paper_id}.tex"
        tex = members.get(tex_name)
        if record.get("tex_sha256") is not None:
            if tex is None and isinstance(record.get("tex_source"), str):
                tex = record["tex_source"].encode("utf-8")
            if (
                tex is None
                or not isinstance(record["tex_sha256"], str)
                or hashlib.sha256(tex).hexdigest() != record["tex_sha256"]
            ):
                raise BundleError(f"Paper LaTeX is missing or corrupt in import: {paper_id}")
        if record.get("tex_size_bytes") is not None and (
            tex is None or len(tex) != record["tex_size_bytes"]
        ):
            raise BundleError(f"Paper LaTeX length mismatch in import: {paper_id}")
        snapshot = record.get("snapshot_ref")
        if snapshot is not None and (
            not isinstance(snapshot, str)
            or f"artifacts/papers/snapshots/{snapshot}.json.zlib" not in members
        ):
            raise BundleError(f"Paper frozen evidence is missing from import: {paper_id}")


def import_independent_bundle(bundle: dict[str, Any], destination: str | Path) -> Path:
    """Import a separate project, never reusing the original project's identity."""
    from uuid import uuid4

    from sigma.project_copy import rebase_copy
    from sigma.projects import ProjectError
    from sigma.projects import _decode as validate_project

    members = _decode(bundle)
    if any(private_diagnostic_member(name) for name in members):
        raise BundleError("Private diagnostic members require validated v4 transfer")
    try:
        project = json.loads(members["project.json"])
        validate_project(project)
        source_id = project["id"]
        copy_id = str(uuid4())
        project["id"] = copy_id
        members["project.json"] = (json.dumps(project, ensure_ascii=False, indent=2) + "\n").encode(
            "utf-8"
        )
        prepared = rebase_copy(
            portable_bundle(members),
            source_id=source_id,
            new_id=copy_id,
            source_path="/sigma-import-source-not-a-live-project",
            destination_path=str(Path(destination).resolve()),
        )
    except (ProjectError, KeyError, TypeError, ValueError, UnicodeDecodeError) as exc:
        raise BundleError(f"Cannot safely reidentify imported project: {exc}") from exc
    return import_bundle(prepared, destination, rekey_sessions=False)


def validate_member_paths(files: dict) -> None:
    """Linear in member count times path depth, without arbitrary count regression."""
    names = set(files)
    for name in names:
        if not isinstance(name, str) or not name or "\\" in name:
            raise BundleError("Unsafe bundle path")
        path = Path(name)
        if path.is_absolute() or any(part in ("", ".", "..") for part in name.split("/")):
            raise BundleError("Unsafe bundle path")
        if len(name) > 4096 or "\x00" in name:
            raise BundleError("Unsafe bundle path")
        parts = name.split("/")
        if any("/".join(parts[:index]) in names for index in range(1, len(parts))):
            raise BundleError("Bundle member conflicts with a directory")


def _decode(bundle: dict[str, Any]) -> dict[str, bytes]:
    if not isinstance(bundle, dict) or set(bundle) != {"format", "version", "files"}:
        raise BundleError("Invalid project bundle")
    version = bundle.get("version")
    if (
        bundle["format"] != FORMAT
        or type(version) is not int
        or version not in {LEGACY_VERSION, LEGACY_PORTABLE_VERSION, VERSION}
    ):
        raise BundleError("Unsupported project bundle format")
    files = bundle["files"]
    if not isinstance(files, dict) or "project.json" not in files:
        raise BundleError("Project bundle has no project document")
    validate_member_paths(files)
    result: dict[str, bytes] = {}
    total_size = 0
    for name, value in files.items():
        if version == LEGACY_VERSION:
            if not isinstance(value, str):
                raise BundleError("Invalid encoded file")
            if len(value) > ((MAX_MEMBER_BYTES + 2) // 3) * 4 + 4:
                raise BundleError("Encoded project member exceeds the allowed size")
            try:
                data = base64.b64decode(value, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise BundleError("Invalid encoded file") from exc
        elif isinstance(value, dict) and _PORTABLE_ENCODING_FIELD in value:
            encoding = value[_PORTABLE_ENCODING_FIELD]
            if version == VERSION and encoding == _COMPRESSED_ENCODING:
                if set(value) != {_PORTABLE_ENCODING_FIELD, "data", "size"}:
                    raise BundleError("Invalid compressed project member")
                encoded, size = value["data"], value["size"]
                if (
                    not isinstance(encoded, str)
                    or type(size) is not int
                    or size < 0
                    or size > MAX_MEMBER_BYTES
                    or total_size + size > MAX_BUNDLE_BYTES
                    or len(encoded) > ((MAX_COMPRESSED_MEMBER_BYTES + 2) // 3) * 4 + 4
                ):
                    raise BundleError("Invalid compressed project member size")
                try:
                    data = decompress(base64.b64decode(encoded, validate=True), size)
                except (ValueError, binascii.Error, ZstdCodecError) as exc:
                    raise BundleError("Invalid compressed project member") from exc
            elif (
                version in {LEGACY_PORTABLE_VERSION, VERSION}
                and set(value) == {_PORTABLE_ENCODING_FIELD, "data"}
                and isinstance(value["data"], str)
                and (
                    encoding == "text"
                    or (version == LEGACY_PORTABLE_VERSION and encoding == "base64")
                )
            ):
                if encoding == "text":
                    data = value["data"].encode("utf-8")
                else:
                    if len(value["data"]) > ((MAX_MEMBER_BYTES + 2) // 3) * 4 + 4:
                        raise BundleError("Encoded project member exceeds the allowed size")
                    try:
                        data = base64.b64decode(value["data"], validate=True)
                    except (ValueError, binascii.Error) as exc:
                        raise BundleError("Invalid encoded file") from exc
            elif (
                name.endswith(".json")
                and version == LEGACY_PORTABLE_VERSION
                and (
                    set(value) != {_PORTABLE_ENCODING_FIELD, "data"}
                    or encoding not in {"base64", "text"}
                )
            ):
                # In v2, this key may be ordinary JSON content. Only exact
                # recognized two-field v2 wrappers were reserved as encodings.
                data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            else:
                raise BundleError("Invalid project member encoding")
        elif name.endswith(".json"):
            try:
                data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise BundleError("Invalid JSON project member") from exc
        elif isinstance(value, str):
            data = value.encode("utf-8")
        else:
            raise BundleError("Invalid project file content")
        total_size += len(data)
        if len(data) > MAX_MEMBER_BYTES or total_size > MAX_BUNDLE_BYTES:
            raise BundleError("Project bundle exceeds allowed member or total size")
        result[name] = data
    try:
        document = json.loads(result["project.json"])
    except (ValueError, UnicodeDecodeError) as exc:
        raise BundleError("Invalid project document") from exc
    if not isinstance(document, dict) or type(document.get("schema_version")) is not int:
        raise BundleError("Invalid project document")
    if not 1 <= document["schema_version"] <= 13:
        raise BundleError("Unsupported project schema version")
    return result


def restore(bundle: dict[str, Any], destination: str | Path) -> None:
    """Restore only to a nonexistent directory; never overwrite live project data."""
    restore_members(_decode(bundle), destination)


def restore_members(files: dict[str, bytes], destination: str | Path) -> None:
    """Publish validated member bytes without another encode/decode cycle."""
    validate_member_paths(files)
    if (
        "project.json" not in files
        or any(len(data) > MAX_MEMBER_BYTES for data in files.values())
        or sum(map(len, files.values())) > MAX_BUNDLE_BYTES
    ):
        raise BundleError("Invalid or oversized project members")
    reject_matched_arm_publication(files)
    from sigma import research_source_versions
    from sigma.projects import ProjectError

    try:
        document = json.loads(files["project.json"])
        research_source_versions.validate_archive(files, document["id"])
    except (ProjectError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise BundleError("Invalid imported Source Material lineage.") from exc
    destination = Path(destination)
    if os.path.lexists(destination):
        raise BundleError("Project destination already exists")
    if destination.parent.is_symlink() or not destination.parent.is_dir():
        raise BundleError("Project destination parent must be a real directory")
    # Create the final destination exclusively. This cannot replace a competing
    # directory. On an interrupted restore, an incomplete destination remains
    # visible and must be handled explicitly rather than silently overwritten.
    try:
        destination.mkdir()
    except FileExistsError as exc:
        raise BundleError("Project destination already exists") from exc
    try:
        for name, data in files.items():
            target = destination / name
            if private_diagnostic_member(name):
                # mkdir(parents=True) applies mode only to the final parent.
                # Every directory in the reserved namespace must be private.
                private_parent = destination
                for part in target.parent.relative_to(destination).parts:
                    private_parent = private_parent / part
                    private_parent.mkdir(mode=0o700, exist_ok=True)
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                stream = os.fdopen(fd, "wb")
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                stream = target.open("xb")
            with stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        directory_fd = os.open(destination, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except BaseException as exc:
        raise BundleError(f"Restore incomplete at {destination}; inspect before retrying") from exc


def migrate(directory: str | Path, destination: str | Path) -> Path:
    """Publish a verified, immutable single-file snapshot without deleting source.

    A cooperative exclusive lock prevents another migration from publishing the
    same destination concurrently. Callers must quiesce live research writers
    before migrating: a directory snapshot cannot freeze independent writers.
    """
    source = Path(directory)
    target = Path(destination)
    if target.suffix != ".json" or target.is_symlink():
        raise BundleError("Migration destination must be a regular JSON path")
    if not target.parent.is_dir() or target.parent.is_symlink():
        raise BundleError("Migration destination parent is unavailable")
    lock = target.with_name("." + target.name + ".migration.lock")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    lock_fd = os.open(lock, flags, 0o600)
    with os.fdopen(lock_fd, "a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        if os.path.lexists(target):
            raise BundleError("Migration destination already exists")
        before = _files(source)
        reject_matched_arm_publication(before)
        # A directory-based research writer must be stopped by the caller.
        # Detect ordinary concurrent mutations before publishing.
        contents = (
            json.dumps(
                stored_bundle(before),
                sort_keys=True,
                indent=2,
            )
            + "\n"
        ).encode("utf-8")
        fd, name = tempfile.mkstemp(prefix=".sigma-migrate-", dir=target.parent)
        staged = Path(name)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(contents)
                output.flush()
                os.fsync(output.fileno())
            decoded = _decode(json.loads(staged.read_text(encoding="utf-8")))
            if decoded != before:
                raise BundleError("Migration verification failed")
            if _files(source) != before:
                raise BundleError("Project changed during migration")
            os.link(staged, target)
            directory_fd = os.open(target.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            staged.unlink(missing_ok=True)
    return target


def read_file(bundle_path: str | Path, relative_path: str) -> bytes:
    """Read one member of an authoritative JSON bundle."""
    path = Path(bundle_path)
    if path.suffix == ".sigma" and path.is_dir() and not path.is_symlink():
        if (
            not isinstance(relative_path, str)
            or not relative_path
            or "\\" in relative_path
            or relative_path.startswith("/")
            or any(part in {"", ".", ".."} for part in relative_path.split("/"))
        ):
            raise BundleError("Unsafe project member path")
        # Historical callers still use the pre-v4 paper member namespace.
        if relative_path.startswith("artifacts/papers/snapshots/"):
            relative_path = (
                "artifacts/generated_papers/.snapshots/"
                + relative_path[len("artifacts/papers/snapshots/") :]
            )
        elif relative_path.startswith("artifacts/papers/"):
            relative_path = (
                "artifacts/generated_papers/" + relative_path[len("artifacts/papers/") :]
            )
        member = path
        for component in relative_path.split("/"):
            member = member / component
            if member.is_symlink():
                raise BundleError("Project member must not be a symlink")
        try:
            if not member.is_file():
                raise BundleError("Project member not found")
            return member.read_bytes()
        except OSError as exc:
            raise BundleError("Cannot read project member") from exc
    if path.is_symlink() or not path.is_file():
        raise BundleError("Project JSON must be a regular file")
    try:
        bundle = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(bundle, dict) or not isinstance(bundle.get("files"), dict):
            raise BundleError("Invalid project bundle")
        # Validating/decompressing every member is appropriate for importing a
        # bundle, but not for reading a single file from a live project.
        # Project lists read project.json from every saved project; decoding all
        # papers and artifacts here made even lightweight listings very slow.
        selected = {relative_path: bundle["files"][relative_path]}
        if relative_path != "project.json":
            selected["project.json"] = bundle["files"]["project.json"]
        return _decode({**bundle, "files": selected})[relative_path]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise BundleError("Cannot read project bundle member") from exc


def write_file(bundle_path: str | Path, relative_path: str, contents: bytes) -> None:
    """Atomically update a bundle member while preserving concurrent member writes.

    Every cooperating writer takes a stable sidecar lock, re-reads the complete
    bundle while locked, then replaces it with a fsynced new version. The
    replace does not invalidate the sidecar lock.
    """
    path = Path(bundle_path)
    if path.suffix != ".json" or path.is_symlink() or not path.is_file():
        raise BundleError("Project JSON must be a regular file")
    if not isinstance(contents, bytes):
        raise BundleError("Project member contents must be bytes")
    if (
        not isinstance(relative_path, str)
        or not relative_path
        or "\\" in relative_path
        or relative_path.startswith("/")
        or any(part in ("", ".", "..") for part in relative_path.split("/"))
    ):
        raise BundleError("Unsafe bundle path")
    lock = path.with_name("." + path.name + ".write.lock")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lock, flags, 0o600)
    with os.fdopen(fd, "a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        if path.is_symlink() or not path.is_file():
            raise BundleError("Project JSON is no longer a regular file")
        members = _decode(json.loads(path.read_text(encoding="utf-8")))
        members[relative_path] = contents
        _publish_members(path, members, ".sigma-update-")


def _publish_members(path: Path, members: dict[str, bytes], prefix: str) -> None:
    """Replace a validated bundle with one fsynced atomic write."""
    payload = stored_bundle(members)
    fd, name = tempfile.mkstemp(prefix=prefix, dir=path.parent)
    staged = Path(name)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write((json.dumps(payload, sort_keys=True, indent=2) + "\n").encode("utf-8"))
            output.flush()
            os.fsync(output.fileno())
        os.replace(staged, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        staged.unlink(missing_ok=True)


def list_files(bundle_path: str | Path) -> tuple[str, ...]:
    """Enumerate all persisted members of a single-file project."""
    path = Path(bundle_path)
    if path.suffix == ".sigma" and path.is_dir() and not path.is_symlink():
        return tuple(sorted(_files(path)))
    if path.is_symlink() or not path.is_file():
        raise BundleError("Project JSON must be a regular file")
    try:
        members = _decode(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError) as exc:
        raise BundleError("Cannot inspect project bundle") from exc
    return tuple(sorted(members))


def delete_file(bundle_path: str | Path, relative_path: str) -> None:
    """Remove a member without losing unrelated session or evidence files.

    The project document is mandatory and cannot be removed.
    """
    path = Path(bundle_path)
    if relative_path == "project.json":
        raise BundleError("Cannot remove the project document")
    if (
        not isinstance(relative_path, str)
        or not relative_path
        or chr(92) in relative_path
        or relative_path.startswith("/")
        or any(part in ("", ".", "..") for part in relative_path.split("/"))
    ):
        raise BundleError("Unsafe bundle path")
    if path.is_symlink() or not path.is_file():
        raise BundleError("Project JSON must be a regular file")
    lock = path.with_name("." + path.name + ".write.lock")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lock, flags, 0o600)
    with os.fdopen(fd, "a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        if path.is_symlink() or not path.is_file():
            raise BundleError("Project JSON is no longer a regular file")
        members = _decode(json.loads(path.read_text(encoding="utf-8")))
        if relative_path not in members:
            raise BundleError("Project member does not exist")
        del members[relative_path]
        _publish_members(path, members, ".sigma-delete-")


def update_files(
    bundle_path: str | Path,
    changes: dict[str, bytes | None],
) -> None:
    """Apply a group of member writes/deletions in one atomic JSON replacement.

    None means delete; project.json must always remain present. This is the
    transaction boundary for saving a session alongside its evidence.
    """
    if not isinstance(changes, dict):
        raise BundleError("Bundle changes must be a dictionary")
    if not changes:
        return
    transform_members(bundle_path, lambda members: changes)


@project_collaboration.fenced_checkpoint
def transform_file(
    bundle_path: str | Path,
    relative_path: str,
    transform: Callable[[bytes], bytes],
) -> bytes:
    """Apply a read-modify-write transaction to one bundle member.

    The callback executes under the stable bundle lock, so concurrent strategy
    edits cannot both read the same version and lose one another's changes.
    """
    path = Path(bundle_path)
    if path.suffix != ".json" or path.is_symlink() or not path.is_file():
        raise BundleError("Project JSON must be a regular file")
    if (
        not isinstance(relative_path, str)
        or not relative_path
        or chr(92) in relative_path
        or relative_path.startswith("/")
        or any(part in ("", ".", "..") for part in relative_path.split("/"))
    ):
        raise BundleError("Unsafe bundle path")
    lock = path.with_name("." + path.name + ".write.lock")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lock, flags, 0o600)
    with os.fdopen(fd, "a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        if path.is_symlink() or not path.is_file():
            raise BundleError("Project JSON is no longer a regular file")
        members = _decode(json.loads(path.read_text(encoding="utf-8")))
        if relative_path not in members:
            raise BundleError("Project member does not exist")
        previous = members[relative_path]
        updated = transform(previous)
        if not isinstance(updated, bytes):
            raise BundleError("Transform must return bytes")
        if updated != previous:
            members[relative_path] = updated
            _publish_members(path, members, ".sigma-transform-")
        return updated


def read_bundle(bundle_path: str | Path) -> dict[str, Any]:
    """Read and validate a complete single-file project."""
    path = Path(bundle_path)
    if path.suffix != ".json" or path.is_symlink() or not path.is_file():
        raise BundleError("Project JSON must be a regular file")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        _decode(payload)
        return payload
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        raise BundleError("Cannot read project JSON") from exc


def download_bytes(bundle_path: str | Path) -> bytes:
    """Serialize every project member, including binary artifacts."""
    members = _decode(read_bundle(bundle_path))
    payload = portable_bundle(without_private_diagnostics(members))
    return (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(
        "utf-8"
    )


def import_bundle(
    payload: dict[str, Any], destination: str | Path, *, rekey_sessions: bool = True
) -> Path:
    """Import a complete JSON project with atomic no-replace publication.

    Save As has already rekeyed sessions and depends on that mapping for logs;
    only that internal path skips a second session rekey.
    """
    members = _normalized_import_members(_decode(payload))
    reject_matched_arm_publication(members)
    if any(private_diagnostic_member(name) for name in members):
        raise BundleError("Private diagnostics require validated v4 transfer")
    _verify_imported_papers(members)
    path = Path(destination)
    if path.suffix != ".json" or path.parent.is_symlink() or not path.parent.is_dir():
        raise BundleError("Invalid JSON project destination")
    if os.path.lexists(path):
        raise BundleError("Project destination already exists")
    # A new imported project must never share a live research execution identity
    # with the source. Both the in-process worker maps and the hosted billing
    # ledger use session UUIDs as global keys.
    project_document = json.loads(members["project.json"])
    project_id = project_document.get("id")
    from uuid import UUID, uuid4

    from sigma import research_source_versions
    from sigma.projects import ProjectError

    try:
        research_source_versions.validate_archive(members, project_id)
    except (ProjectError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise BundleError("Invalid imported Source Material lineage.") from exc

    session_members: dict[str, dict[str, Any]] = {}
    for member, raw in members.items():
        if not (member.startswith("research-sessions/") and member.endswith(".json")):
            continue
        if member in {
            "research-sessions/limits.json",
            "research-sessions/sequence.json",
            "research-sessions/obligation-ids.json",
        }:
            continue
        try:
            session = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise BundleError("Cannot import unreadable research session") from exc
        if not isinstance(session, dict) or session.get("project_id") != project_id:
            raise BundleError("Cannot import foreign research session")
        session_id = member.removeprefix("research-sessions/").removesuffix(".json")
        try:
            if str(UUID(session_id)) != session_id:
                raise ValueError("Noncanonical session identifier")
        except (ValueError, TypeError) as exc:
            raise BundleError("Cannot import invalid research session identifier") from exc
        if (
            session.get("id") != session_id
            or type(session.get("session_number")) is not int
            or session["session_number"] < 1
            or not isinstance(session.get("status"), str)
            or not isinstance(session.get("project_path"), str)
        ):
            raise BundleError("Cannot import malformed research session")
        session_members[session_id] = session

    replacements = (
        {session_id: str(uuid4()) for session_id in session_members} if rekey_sessions else {}
    )

    def rebase_refs(value: Any) -> Any:
        """Rewrite exact session references without altering evidence or prose."""
        if isinstance(value, str):
            if value in replacements:
                return replacements[value]
            prefix = "research-sessions/"
            if value.startswith(prefix) and value.endswith(".json"):
                old = value[len(prefix) : -len(".json")]
                if old in replacements:
                    return prefix + replacements[old] + ".json"
            return value
        if isinstance(value, list):
            return [rebase_refs(item) for item in value]
        if isinstance(value, dict):
            return {rebase_refs(key): rebase_refs(item) for key, item in value.items()}
        return value

    if replacements:
        rebased: dict[str, bytes] = {}
        for member, raw in members.items():
            old_session_id = (
                member.removeprefix("research-sessions/").removesuffix(".json")
                if member.startswith("research-sessions/") and member.endswith(".json")
                else None
            )
            new_member = (
                f"research-sessions/{replacements[old_session_id]}.json"
                if old_session_id in session_members
                else member
            )
            # Versioned source snapshots are immutable; rebase only the owning path.
            prefix = "artifacts/source_material/snapshots/"
            if member.startswith(prefix):
                owner, separator, suffix = member[len(prefix) :].partition("/")
                if (
                    separator
                    and owner in replacements
                    and research_source_versions.FIELD in session_members[owner]
                    and not suffix.startswith("optional/")
                ):
                    new_member = prefix + replacements[owner] + "/" + suffix
                    if new_member in rebased:
                        raise BundleError("Source Material snapshot path collision.")
                    rebased[new_member] = raw
                    continue
            if not member.endswith(".json"):
                rebased[new_member] = raw
                continue
            try:
                document = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                rebased[new_member] = raw
                continue
            updated = rebase_refs(document)
            if old_session_id in session_members:
                updated["project_path"] = str(path.resolve())
                updated["imported_via_bundle"] = True
                from sigma.research_history_lineage import rekeyed_origin

                try:
                    origin = rekeyed_origin(document)
                except ProjectError as exc:
                    raise BundleError("Invalid imported research session lineage.") from exc
                updated["continuation_history_origin"] = origin
                updated["source_session_id"] = origin["session_id"]
                # A sender's idempotency key is not transferable to a
                # recipient account or another copy of the same project.
                updated["idempotency_key"] = str(uuid4())
                if research_source_versions.FIELD in document:
                    research_source_versions.preserve_copy(document, updated)
                    updated.pop("pending_source_material", None)
                    for before, after in zip(
                        document.get("steps", []), updated.get("steps", []), strict=True
                    ):
                        if (
                            isinstance(before, dict)
                            and isinstance(after, dict)
                            and "provider_input_audit" in before
                        ):
                            after["provider_input_audit"] = before["provider_input_audit"]
            rebased[new_member] = (
                (json.dumps(updated, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
                if updated != document
                else raw
            )
        members = rebased
        try:
            research_source_versions.validate_archive(members, project_id)
        except (ProjectError, ValueError, TypeError, KeyError, AttributeError) as exc:
            raise BundleError("Invalid rebased Source Material lineage.") from exc
    canonical = stored_bundle(members)
    fd, name = tempfile.mkstemp(prefix=".sigma-import-", dir=path.parent)
    staged = Path(name)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write((json.dumps(canonical, sort_keys=True, indent=2) + "\n").encode("utf-8"))
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(staged, path)
        except FileExistsError as exc:
            raise BundleError("Project destination already exists") from exc
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        staged.unlink(missing_ok=True)
    return path


@project_collaboration.fenced_checkpoint
def transform_members(
    bundle_path: str | Path,
    update: Callable[[dict[str, bytes]], dict[str, bytes | None]],
) -> None:
    """Transactionally update bundle members after inspecting the locked snapshot.

    The callback sees a copy of every member and returns changed members only.
    Validation and quota decisions are made under the same lock as publication.
    """
    path = Path(bundle_path)
    if path.suffix != ".json" or path.is_symlink() or not path.is_file():
        raise BundleError("Project JSON must be a regular file")
    lock = path.with_name("." + path.name + ".write.lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        if path.is_symlink() or not path.is_file():
            raise BundleError("Project JSON is no longer a regular file")
        members = _decode(json.loads(path.read_text(encoding="utf-8")))
        changes = update(dict(members))
        if not isinstance(changes, dict):
            raise BundleError("Bundle transaction must return a dictionary")
        for name, value in changes.items():
            if (
                not isinstance(name, str)
                or not name
                or chr(92) in name
                or name.startswith("/")
                or any(part in ("", ".", "..") for part in name.split("/"))
            ):
                raise BundleError("Unsafe bundle path")
            if value is not None and not isinstance(value, bytes):
                raise BundleError("Bundle transaction values must be bytes or None")
            if name == "project.json" and value is None:
                raise BundleError("Cannot remove project document")
            if value is None:
                members.pop(name, None)
            else:
                members[name] = value
        if changes:
            _decode(stored_bundle(members))
            _publish_members(path, members, ".sigma-transaction-")
