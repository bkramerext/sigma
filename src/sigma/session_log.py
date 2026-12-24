"""Append-only, best-effort session diagnostics, isolated from research storage."""

from __future__ import annotations

import atexit
import fcntl
import hashlib
import json
import os
import queue
import re
import threading
import unicodedata
from datetime import UTC, datetime
from decimal import Decimal, DecimalException
from pathlib import Path
from stat import S_ISREG
from typing import Any
from uuid import UUID, uuid4

from sigma import cloud_workspaces
from sigma.projects import inspect_project, project_path

MAX_LOG_BYTES = 32 * 1024 * 1024
MAX_EVENT_BYTES = 18 * 1024 * 1024
_locks_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}
_queues_guard = threading.RLock()
_queues: dict[
    str, queue.Queue[tuple[str, tuple[Any, ...], threading.Event | None, list[Exception] | None]]
] = {}
_queue_running: set[str] = set()
_closing_projects: set[str] = set()
_SECRET = re.compile(
    r"(?i)(authorization\s*:\s*bearer\s+|\bbearer\s+|\b(?:access_token|refresh_token|api_key|client_secret|password)\b\s*[=:]\s*)([^\s,;]+)"
)
_SECRET_VALUES = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
)


def _lock(path: Path) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(str(path), threading.Lock())


def _root(project_file: Path) -> Path:
    workspace = cloud_workspaces.current()
    if workspace is not None:
        return workspace.path / ".sigma-session-logs"
    return project_file.parent / ".sigma-session-logs"


def _path(
    project_file: Path, project_id: str, session_id: str, root_hint: Path | None = None
) -> Path:
    # Both identifiers are server-validated UUIDs. User titles/paths never form components.
    UUID(project_id)
    UUID(session_id)
    root = root_hint or _root(project_file)
    project_dir = root / project_id
    if root.is_symlink() or project_dir.is_symlink():
        raise OSError("Session log directory is a symbolic link")
    return project_dir / f"{session_id}.md"


_NAME_STOPWORDS = {
    "a",
    "an",
    "why",
    "how",
    "what",
    "when",
    "where",
    "the",
    "and",
    "or",
    "but",
    "of",
    "for",
    "by",
    "with",
    "from",
    "to",
    "in",
    "on",
    "at",
    "as",
    "is",
    "are",
    "was",
    "were",
    "be",
    "been",
    "being",
    "suggests",
    "suggest",
    "indicates",
    "indicate",
    "shows",
    "show",
    "demonstrates",
    "demonstrate",
    "supports",
    "support",
    "that",
    "which",
    "this",
    "these",
    "those",
    "it",
    "its",
    "may",
    "might",
    "can",
    "could",
    "would",
    "should",
    "has",
    "have",
    "had",
    "does",
    "do",
    "did",
    "there",
    "here",
    "under",
    "after",
    "using",
    "use",
    "based",
    "likely",
    "appears",
    "remain",
    "remains",
    "consistent",
    "claim",
    "candidate",
    "follows",
    "forms",
    "form",
    "formed",
    "finds",
    "find",
    "concludes",
    "conclude",
}


def subject_name_from_context(title: str, problem: str, claim: str) -> str | None:
    """Use an existing validated claim to corroborate a project-context subject.

    Names come from the project title/problem, never from generic claim framing or
    incidental result words. The existing AI response is used only as evidence
    that a project subject is relevant; no schema or provider call is added.
    """

    def subject_tokens(value: str) -> list[tuple[str, str]]:
        words = re.findall(r"[\w]+(?:[-'][\w]+)*", value, flags=re.UNICODE)
        return [
            (word.casefold().rstrip("s"), word)
            for word in words
            if word.casefold() not in _NAME_STOPWORDS
            and word.casefold().rstrip("s") not in _NAME_STOPWORDS
            and len(word) >= 3
        ]

    claim_tokens = [word for word, _original in subject_tokens(claim)]
    for context in (title, problem):
        tokens = subject_tokens(context)
        for width in range(2, min(4, len(tokens)) + 1):
            for start in range(len(tokens) - width + 1):
                candidate = [word for word, _original in tokens[start : start + width]]
                if any(
                    claim_tokens[offset : offset + width] == candidate
                    for offset in range(len(claim_tokens) - width + 1)
                ):
                    words = [original for _word, original in tokens[start : start + width]]
                    return " ".join(
                        word.upper() if word.isupper() else word.capitalize() for word in words
                    )[:64]
    return None


def fallback_project_name(title: str, problem: str = "") -> str:
    """Return a deterministic, title-derived display fallback (not AI naming)."""
    words = re.findall(r"[\w]+(?:[-'][\w]+)*", title, flags=re.UNICODE)
    selected = [
        word
        for word in words
        if word.casefold() not in _NAME_STOPWORDS
        and word.casefold().rstrip("s") not in _NAME_STOPWORDS
    ]
    if len(selected) < 2:
        selected.extend(
            word
            for word in re.findall(r"[\w]+(?:[-'][\w]+)*", problem, flags=re.UNICODE)
            if word.casefold().rstrip("s") not in _NAME_STOPWORDS
            and word.casefold() not in {item.casefold() for item in selected}
        )
    selected = selected[:2]
    if not selected:
        return "Research Project"
    return " ".join(word.upper() if word.isupper() else word.capitalize() for word in selected)


def _short_name(
    project_file: Path,
    project_id: str,
    root_hint: Path | None = None,
    title: str = "",
    problem: str = "",
) -> str:
    root = root_hint or _root(project_file)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    from sigma.ui_instance import private_directory

    private_directory(root)
    directory = root / project_id
    directory.mkdir(mode=0o700, exist_ok=True)
    private_directory(directory)
    name_file = directory / ".short-name"
    if name_file.is_symlink():
        raise OSError("Session log project metadata is a symbolic link")
    if name_file.is_file() and not name_file.is_symlink():
        value = name_file.read_text(encoding="utf-8").strip()
        if value:
            return value
    # This is a display-only fallback. The first matching validated claim is
    # persisted separately as the stable project name without changing schema.
    return fallback_project_name(title, problem)


def _save_short_name(
    project_file: Path, project_id: str, name: str, root_hint: Path | None = None
) -> None:
    root = root_hint or _root(project_file)
    directory = root / project_id
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    from sigma.ui_instance import private_directory

    private_directory(root)
    private_directory(directory)
    name_file = directory / ".short-name"
    if name_file.is_symlink():
        raise OSError("Session log project metadata is a symbolic link")
    if name_file.exists():
        return
    temporary = name_file.with_name(f".short-name-{uuid4().hex}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(name[:64].strip() + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.link(temporary, name_file)
        directory_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except FileExistsError:
        pass
    finally:
        temporary.unlink(missing_ok=True)


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if re.search(
                r"(?i)(authorization|cookie|access[_-]?token|refresh[_-]?token|client[_-]?secret|api[_-]?key|password|credential)",
                str(key),
            ):
                result[str(key)] = "[REDACTED]"
            else:
                result[str(key)] = _redact(item)
        return result
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        value = _SECRET.sub(r"\1[REDACTED]", value)
        for pattern in _SECRET_VALUES:
            value = pattern.sub("[REDACTED]", value)
        return value
    return value


def _ensure(path: Path, project_id: str, session_id: str, session_number: int) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    from sigma.ui_instance import private_directory

    private_directory(path.parent.parent)
    private_directory(path.parent)
    if path.exists():
        info = path.lstat()
        if (
            not path.is_file()
            or path.is_symlink()
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
        ):
            raise OSError("Session log file has unsafe ownership or permissions")
        return
    header = f"# SIGMA Session {session_number} Log\n\nProject: `{project_id}`  \nSession: `{session_id}`\n\nEvents are appended as readable Markdown with canonical structured records in collapsible JSON sections.\n"
    temporary = path.with_name(f".session-header-{session_id}-{uuid4().hex}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(header.encode())
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.link(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except FileExistsError:
        pass
    finally:
        temporary.unlink(missing_ok=True)


def append(path_value: str, session: dict[str, Any], event: dict[str, Any]) -> None:
    """Queue a diagnostic append; disk work never runs on the research task."""
    try:
        _enqueue("append", path_value, dict(session), dict(event), _root(Path(path_value)))
    except Exception:  # noqa: BLE001 - logging must never change a research call's outcome.
        return


def record_ai_name(
    project_path_value: str, project_id: str, title: str, problem: str, claim: str
) -> None:
    try:
        name = subject_name_from_context(title, problem, claim)
        if name is None:
            return
        _enqueue(
            "name",
            project_path_value,
            project_id,
            name,
            _root(Path(project_path_value)),
        )
    except Exception:  # noqa: BLE001
        return


def _enqueue(
    kind: str,
    *args: Any,
    completion: threading.Event | None = None,
    errors: list[Exception] | None = None,
) -> None:
    key = _queue_key(kind, args)
    project_dir = _project_dir_for(kind, args)
    with _queues_guard:
        if project_dir is not None and str(project_dir) in _closing_projects:
            if completion is not None:
                if errors is not None:
                    errors.append(OSError("Project session logs are being deleted"))
                completion.set()
            return
        work = _queues.get(key)
        if work is None:
            work = queue.Queue()
            _queues[key] = work
        work.put((kind, args, completion, errors))
        if key not in _queue_running:
            _queue_running.add(key)
            threading.Thread(
                target=_worker, args=(key, work), name="sigma-session-log", daemon=True
            ).start()


def _project_dir_for(kind: str, args: tuple[Any, ...]) -> Path | None:
    if kind in {"append", "delete_session"}:
        project_id = str(args[1]["project_id"]) if kind == "append" else str(args[1])
        return Path(args[3]) / project_id
    if kind == "name":
        return Path(args[3]) / str(args[1])
    if kind == "delete_project":
        return Path(args[2]) / str(args[0])
    return None


def _queue_key(kind: str, args: tuple[Any, ...]) -> str:
    project_dir = _project_dir_for(kind, args)
    if project_dir is None:
        raise ValueError(f"Unsupported session log work kind: {kind}")
    if kind in {"append", "delete_session"}:
        session_id = str(args[1]["id"]) if kind == "append" else str(args[2])
        return str(project_dir / f"{session_id}.md")
    if kind == "name":
        return str(project_dir / ".short-name")
    return str(project_dir / ".delete")


def _worker(key: str, work: queue.Queue) -> None:
    while True:
        try:
            kind, args, completion, errors = work.get(timeout=0.1)
        except queue.Empty:
            with _queues_guard:
                if work.empty() and _queues.get(key) is work:
                    del _queues[key]
                    _queue_running.discard(key)
                    return
            continue
        try:
            if kind == "append":
                _append_sync(*args)
            elif kind == "name":
                project_path_value, project_id, name, root_hint = args
                project_file = Path(str(project_path_value)).resolve(strict=True)
                UUID(str(project_id))
                _save_short_name(project_file, str(project_id), str(name), root_hint)
            elif kind == "delete_session":
                _delete_session_sync(*args)
            elif kind == "delete_project":
                _delete_project_sync(*args)
        except Exception as exc:  # noqa: BLE001 - worker failure never reaches research.
            if errors is not None:
                errors.append(exc)
        finally:
            work.task_done()
            if completion is not None:
                completion.set()


def _append_sync(
    path_value: str, session: dict[str, Any], event: dict[str, Any], root_hint: Path
) -> None:
    project_file = Path(path_value).resolve(strict=True)
    project_id, session_id = str(session["project_id"]), str(session["id"])
    target = _path(project_file, project_id, session_id, root_hint)
    root_hint.mkdir(mode=0o700, parents=True, exist_ok=True)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = _lock(target)
    with lock:
        lockfile_fd = os.open(target.with_suffix(".lock"), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lockfile_fd, fcntl.LOCK_EX)
            _ensure(target, project_id, session_id, int(session.get("session_number", 1)))
            prior_events, _ = _frames(target)
            data = _redact(
                {
                    "seq": (prior_events[-1].get("seq", len(prior_events)) if prior_events else 0)
                    + 1,
                    "timestamp": datetime.now(UTC).isoformat(),
                    **event,
                }
            )
            body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            markdown = _event_markdown(data, prior_events)
            if len(body) > MAX_EVENT_BYTES:
                data = {
                    "seq": data["seq"],
                    "timestamp": data["timestamp"],
                    "type": "event_omitted",
                    "reason": "event exceeds 18 MiB bound",
                }
                body = json.dumps(data, separators=(",", ":")).encode()
                markdown = _event_markdown(data, prior_events)
            growth = _frame_growth(data, markdown)
            if target.stat().st_size + growth > MAX_LOG_BYTES:
                if not _has_limit_marker(target):
                    _append_frame(
                        target,
                        {
                            "seq": _next_sequence(target),
                            "timestamp": datetime.now(UTC).isoformat(),
                            "type": "retention_limit",
                            "message": "32 MiB session log limit reached; later events are omitted.",
                        },
                    )
                return
            _append_frame(target, data, markdown)
        finally:
            fcntl.flock(lockfile_fd, fcntl.LOCK_UN)
            os.close(lockfile_fd)


def _append_frame(path: Path, value: dict[str, Any], markdown: str = "") -> None:
    body = _encoded_event(value, pretty=bool(markdown))
    if markdown:
        markdown = _escape_frame_markers(markdown)
    with path.open("ab") as stream:
        stream.write(f"\n<!-- SIGMA_EVENT {len(body)} -->\n".encode())
        if markdown:
            stream.write(markdown.encode("utf-8"))
            stream.write(b"\n\n")
            stream.write(b"<details><summary>Canonical structured event data (JSON)</summary>\n\n")
            stream.write(f"<!-- SIGMA_JSON {len(body)} -->\n```json\n".encode())
        stream.write(body)
        if markdown:
            stream.write(b"\n```\n</details>")
        stream.write(b"\n<!-- END_SIGMA_EVENT -->")
        stream.flush()
        os.fsync(stream.fileno())


def _frame_growth(value: dict[str, Any], markdown: str) -> int:
    body_size = len(_encoded_event(value, pretty=True))
    return body_size + len(markdown.encode("utf-8")) + 256


def _encoded_event(value: dict[str, Any], *, pretty: bool) -> bytes:
    rendered = json.dumps(
        value,
        ensure_ascii=False,
        indent=2 if pretty else None,
        separators=None if pretty else (",", ":"),
    )
    # Prevent a provider-controlled string from impersonating a frame marker.
    for marker in ("<!-- SIGMA_EVENT", "<!-- SIGMA_JSON", "<!-- END_SIGMA_EVENT"):
        rendered = rendered.replace(marker, r"\u003c" + marker[1:])
    return rendered.encode("utf-8")


def _escape_frame_markers(markdown: str) -> str:
    for marker in ("<!-- SIGMA_EVENT", "<!-- SIGMA_JSON", "<!-- END_SIGMA_EVENT"):
        markdown = markdown.replace(marker, "&lt;!--" + marker[len("<!--") :])
    return markdown


def _frames(
    path: Path, repair: bool = False, start_offset: int = 0
) -> tuple[list[dict[str, Any]], int]:
    """Read valid frames and skip torn records without changing stored bytes."""
    del repair  # Retained as a compatibility parameter; recovery is strictly read-only.
    file_size = path.stat().st_size
    base = start_offset if 0 <= start_offset <= file_size else 0
    with path.open("rb") as stream:
        stream.seek(base)
        raw = stream.read()
    return _parse_frames(raw), file_size


def _parse_frames(raw: bytes) -> list[dict[str, Any]]:
    """Parse one caller-supplied observation without filesystem access."""
    marker = b"\n<!-- SIGMA_EVENT "
    terminator = b"\n<!-- END_SIGMA_EVENT -->"
    cursor = raw.find(marker)
    events: list[dict[str, Any]] = []
    while cursor >= 0:
        line_end = raw.find(b" -->\n", cursor)
        if line_end < 0:
            cursor = raw.find(marker, cursor + len(marker))
            continue
        size_text = raw[cursor + len(marker) : line_end]
        start = line_end + 5
        try:
            size = int(size_text)
        except ValueError:
            cursor = raw.find(marker, cursor + len(marker))
            continue
        legacy_end = start + size
        legacy = raw[legacy_end : legacy_end + len(terminator)] == terminator
        if legacy:
            end = legacy_end
            terminator_start = legacy_end
        else:
            next_frame = raw.find(marker, cursor + len(marker))
            json_marker = raw.find(b"<!-- SIGMA_JSON ", start)
            if json_marker < 0 or (next_frame >= 0 and json_marker > next_frame):
                cursor = raw.find(marker, cursor + len(marker))
                continue
            json_line_end = raw.find(b" -->\n", json_marker)
            if json_line_end < 0 or not raw[json_line_end + 5 :].startswith(b"```json\n"):
                cursor = raw.find(marker, cursor + len(marker))
                continue
            start = json_line_end + 5 + len(b"```json\n")
            end = start + size
            closing = b"\n```\n</details>"
            if raw[end : end + len(closing)] != closing:
                cursor = raw.find(marker, cursor + len(marker))
                continue
            terminator_start = end + len(closing)
        if (
            terminator_start + len(terminator) > len(raw)
            or raw[terminator_start : terminator_start + len(terminator)] != terminator
        ):
            cursor = raw.find(marker, cursor + len(marker))
            continue
        try:
            item = json.loads(raw[start:end])
        except (ValueError, UnicodeDecodeError):
            cursor = raw.find(marker, cursor + len(marker))
            continue
        if isinstance(item, dict):
            events.append(item)
        cursor = raw.find(marker, terminator_start + len(terminator))
    return events


def _event_role_label(event: dict[str, Any]) -> str:
    role = str(event.get("role") or "Session")
    return role.capitalize() if role.casefold() in {"investigator", "skeptic", "session"} else role


def _response_text(value: Any) -> str:
    """Extract provider-authored text from a captured Responses or Chat payload."""
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return value
        return (_response_text(decoded) or value) if isinstance(decoded, (dict, list)) else value
    if isinstance(value, list):
        return "\n\n".join(text for item in value if (text := _response_text(item)))
    if not isinstance(value, dict):
        return ""
    output: list[str] = []
    for item in value.get("output", []) if isinstance(value.get("output"), list) else []:
        if not isinstance(item, dict):
            continue
        for content in item.get("content", []) if isinstance(item.get("content"), list) else []:
            if isinstance(content, dict) and isinstance(content.get("text"), str):
                output.append(content["text"])
    if output:
        return "\n\n".join(output)
    if isinstance(value.get("output_text"), str):
        return str(value["output_text"])
    choices = value.get("choices")
    if isinstance(choices, list):
        for choice in choices:
            if isinstance(choice, dict):
                message = choice.get("message") or choice.get("delta") or {}
                if isinstance(message, dict) and isinstance(message.get("content"), str):
                    output.append(message["content"])
    if output:
        return "\n\n".join(output)
    if isinstance(value.get("content"), str):
        return str(value["content"])
    return ""


def _readable_response(value: Any) -> str:
    raw = _response_text(value)
    try:
        decoded = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return raw
    if not isinstance(decoded, dict):
        return raw
    parts: list[str] = []
    for key, item in decoded.items():
        label = key.replace("_", " ").capitalize()
        if isinstance(item, str):
            body = item.strip()
        elif isinstance(item, list):
            body = "\n".join(f"- {entry}" for entry in item if isinstance(entry, (str, int, float)))
            if not body:
                body = "```json\n" + json.dumps(item, ensure_ascii=False, indent=2) + "\n```"
        elif isinstance(item, dict):
            body = "```json\n" + json.dumps(item, ensure_ascii=False, indent=2) + "\n```"
        else:
            body = str(item)
        parts.append(f"#### {label}\n\n{body}")
    return "\n\n".join(parts)


def _request_text(value: Any) -> str:
    if not isinstance(value, dict):
        return str(value) if isinstance(value, str) else ""
    parts: list[str] = []
    instructions = value.get("instructions")
    if isinstance(instructions, str) and instructions.strip():
        parts.append(instructions)
    input_value = value.get("input")
    if isinstance(input_value, str):
        parts.append(input_value)
    elif isinstance(input_value, list):
        for item in input_value:
            if isinstance(item, dict):
                content = item.get("content", item.get("text", ""))
                if isinstance(content, str):
                    parts.append(content)
                elif isinstance(content, list):
                    parts.extend(
                        str(part.get("text", "")) for part in content if isinstance(part, dict)
                    )
    return "\n\n".join(part for part in parts if part.strip())


def _markdown_payload(text: str, label: str) -> str:
    if not text:
        return f"_{label} text was not present in the captured provider payload._"
    # Preserve provider-authored Markdown and equations. Normalize only complete
    # legacy TeX delimiter pairs, leaving unmatched delimiter characters literal.
    text = re.sub(
        r"(?<!\\)\\\[([\s\S]*?)(?<!\\)\\\]",
        lambda match: "$$\n" + match.group(1).strip() + "\n$$",
        text,
    )
    text = re.sub(
        r"(?<!\\)\\\(([^\n]*?)(?<!\\)\\\)", lambda match: "$" + match.group(1) + "$", text
    )
    # A block opener on its own line is unambiguous. Close it at the paragraph
    # boundary, before another opener, or at end-of-input for old malformed notes.
    text = re.sub(
        r"(?m)(?<!\\)\\\[[ \t]*\n([\s\S]*?)(?=\n[ \t]*\n|\n[ \t]*\\\[|\Z)",
        lambda match: "$$\n" + match.group(1).strip() + "\n$$",
        text,
    )
    # Unmatched legacy display delimiters are source text, not the start of
    # math. Escape the bracket so Markdown/KaTeX previews cannot consume them.
    text = re.sub(r"(?<!\\)\\(?=[\[\]])", lambda match: "\\" + match.group(0), text)
    text = _escape_unmatched_dollars(text)
    return text


def _escape_unmatched_dollars(text: str) -> str:
    """Escape unmatched math/currency markers outside Markdown code spans."""
    escape_positions: set[int] = set()
    fence: str | None = None
    display_open: int | None = None
    offset = 0
    for line in text.splitlines(keepends=True):
        fence_match = re.match(r"^[ \t]*(`{3,}|~{3,})", line)
        if fence_match:
            marker = fence_match.group(1)[0]
            if fence is None:
                fence = marker
            elif marker == fence:
                fence = None
            offset += len(line)
            continue
        if fence is not None:
            offset += len(line)
            continue
        code_ranges = [match.span() for match in re.finditer(r"(`+)[^`\n]*?\1", line)]
        inline_positions: list[int] = []
        position = 0
        while position < len(line):
            if any(start <= position < end for start, end in code_ranges):
                active = next(end for start, end in code_ranges if start <= position < end)
                position = active
                continue
            if line[position] != "$":
                position += 1
                continue
            prior_slashes = 0
            prior = position - 1
            while prior >= 0 and line[prior] == "\\":
                prior_slashes += 1
                prior -= 1
            if prior_slashes % 2:
                position += 1
                continue
            width = 2 if line[position : position + 2] == "$$" else 1
            if width == 1 and line[position + 1 : position + 2].isdigit():
                escape_positions.add(offset + position)
            elif width == 2:
                if display_open is None:
                    display_open = offset + position
                else:
                    display_open = None
            else:
                inline_positions.append(position)
            position += width
        for index in range(0, len(inline_positions), 2):
            if index + 1 >= len(inline_positions):
                escape_positions.add(offset + inline_positions[index])
        offset += len(line)
    if display_open is not None:
        escape_positions.add(display_open)
    if not escape_positions:
        return text
    return "".join(
        ("\\" if index in escape_positions else "") + char for index, char in enumerate(text)
    )


def _event_markdown(event: dict[str, Any], prior_events: list[dict[str, Any]]) -> str:
    event_type = str(event.get("type", "event"))
    role = _event_role_label(event)
    round_label = str(event.get("round", "—"))
    turn = str(event.get("turn", event.get("step_id", event.get("request_id", event.get("seq")))))
    stamp = str(event.get("timestamp", ""))
    if event_type == "provider_request":
        return (
            f"### Provider request dispatched · {role} · Round {round_label} · Turn {turn}\n\n"
            f"`{stamp}` · Request `{event.get('request_id', 'unknown')}` · {event.get('provider', 'provider')} / {event.get('model', 'unknown')} · Awaiting response."
        )
    if event_type in {"provider_response", "provider_failure"}:
        request = next(
            (
                row
                for row in reversed(prior_events)
                if row.get("type") == "provider_request"
                and row.get("request_id") == event.get("request_id")
            ),
            None,
        )
        request = request or {}
        role = _event_role_label(request or event)
        request_text = _request_text(request.get("request"))
        response_text = (
            _readable_response(event.get("response"))
            if event_type == "provider_response"
            else str(event.get("provider_error", event.get("message", "Provider call failed.")))
        )
        result_heading = (
            "Provider response" if event_type == "provider_response" else "Provider failure"
        )
        request_section = _markdown_payload(request_text, "Request")
        response_section = _markdown_payload(response_text, result_heading)
        usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
        cost = event.get("estimated_cost_usd", "unavailable")
        metadata = (
            f"**{role} · Round {request.get('round', event.get('round', '—'))} · Turn {request.get('turn', request.get('step_id', event.get('seq')))}**  \n"
            f"Request `{event.get('request_id', 'unknown')}` · {request.get('provider', 'provider')} / {request.get('model', event.get('model', 'unknown'))} · "
            f"{event.get('duration_seconds', '—')} s · Usage `{json.dumps(usage, ensure_ascii=False, sort_keys=True)}` · Estimated cost `${cost}`"
        )
        return (
            f"<details>\n<summary>{role} · Round {request.get('round', event.get('round', '—'))} · Turn {request.get('turn', request.get('step_id', event.get('seq')))} · Request + response</summary>\n\n"
            f"{metadata}\n\n#### Actual request\n\n{request_section}\n\n#### {result_heading}\n\n{response_section}\n\n</details>"
        )
    if event_type == "session_event":
        detail = str(event.get("message", event.get("event_kind", "Session event")))
        return f"### {role} · Round {round_label} · {event.get('event_kind', 'Session event')}\n\n`{stamp}` · {detail}"
    detail = str(event.get("message", event.get("status", event_type)))
    return f"### {event_type.replace('_', ' ').capitalize()} · Round {round_label} · {role}\n\n`{stamp}` · {detail}"


def export_filename(saved_short_name: str | None, project_title: str, session_number: int) -> str:
    """Portable, readable filename; the exported body deliberately remains Markdown."""
    label = unicodedata.normalize("NFKC", (saved_short_name or "").strip() or project_title)
    stem = "".join(char if char.isalnum() or char in "-_." else "_" for char in label)
    stem = re.sub(r"_+", "_", stem).strip("._-")[:80].rstrip("._-") or "project"
    if stem.upper() in {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *{f"COM{i}" for i in range(1, 10)},
        *{f"LPT{i}" for i in range(1, 10)},
    }:
        stem += "_project"
    return f"{stem}.session_{session_number}.md"


def reference_preparation_summary(session: dict[str, Any]) -> dict[str, Any]:
    """Only saved, read-only reference diagnostics; no retrieval or model requests."""
    frozen = session.get("research_method_sources")
    selection = frozen if isinstance(frozen, dict) else {}
    raw_sources = selection.get("sources")
    sources = raw_sources if isinstance(raw_sources, list) else []
    selected_count = len(sources) if isinstance(raw_sources, list) else None
    references = []
    verified = 0
    for source in sources:
        if not isinstance(source, dict):
            continue
        retrieval = source.get("retrieval")
        info = retrieval if isinstance(retrieval, dict) else {}
        status = str(info.get("status") or "unknown/not recorded")
        excerpt = info.get("excerpt")
        digest = info.get("excerpt_sha256")
        excerpt_present = isinstance(excerpt, str) and bool(excerpt)
        integrity = (
            hashlib.sha256(str(excerpt).encode("utf-8")).hexdigest() == digest
            if excerpt_present and isinstance(digest, str)
            else None
            if not excerpt_present and not isinstance(digest, str)
            else False
        )
        if status == "retrieved" and integrity is True:
            verified += 1
        reason = str(info.get("reason") or "")
        match = re.fullmatch(r"http_(\d{3})", reason.lower())
        references.append(
            {
                "title": str(source.get("title") or "Untitled reference"),
                "url": str(source.get("url") or ""),
                "retrieval_status": status,
                "reason": reason or None,
                "http_status": (
                    info["http_status"]
                    if type(info.get("http_status")) is int
                    else int(match.group(1))
                    if match
                    else None
                ),
                "excerpt_present": excerpt_present,
                "excerpt_integrity": integrity,
                "content_hash_recorded": isinstance(info.get("content_sha256"), str),
            }
        )
    raw_compilation = session.get("reference_compilation")
    compiler = raw_compilation if isinstance(raw_compilation, dict) else {}
    raw_attempts = compiler.get("attempts")
    attempts = (
        [
            {
                "number": entry.get("number"),
                "status": entry.get("status"),
                "failure_type": entry.get("failure_type"),
                "http_status": entry.get("provider_http_status"),
                "error_code": entry.get("provider_error_code"),
                "validation_failure": entry.get("validation_failure"),
                "usage_status": entry.get("usage_status"),
                "token_usage": entry.get("token_usage"),
                "retry_decision": entry.get("retry_decision"),
                "reason": str(entry.get("reason") or "")[:320] or None,
            }
            for entry in raw_attempts
            if isinstance(entry, dict)
        ]
        if isinstance(raw_attempts, list)
        else []
    )
    status = str(compiler.get("status") or "unknown/not recorded")
    source_hash_match = (
        compiler["source_sha256"] == selection["sha256"]
        if isinstance(compiler.get("source_sha256"), str)
        and isinstance(selection.get("sha256"), str)
        else None
    )
    dispatched_attempts = sum(entry["status"] not in {"not_dispatched"} for entry in attempts)
    calls_used = session.get("calls_used")
    if status == "completed" and source_hash_match is not False:
        disposition = "Compiled guidance available; agent delivery unknown/not recorded"
    elif status in {"fallback", "skipped", "disabled"}:
        disposition = (
            "Original-reference fallback (degraded)"
            if type(calls_used) is int and calls_used > 0
            else "Original references retained; agent delivery unknown/not recorded"
        )
    elif status in {"interrupted", "failed"}:
        disposition = "Compilation failed/interrupted; agent guidance delivery unknown/not recorded"
    else:
        disposition = "Guidance delivery pending or unknown/not recorded"
    return {
        "selected_count": selected_count,
        "references": references,
        "verified_count": verified,
        "compiler": {
            "status": status,
            "attempt_count": dispatched_attempts,
            "attempts": attempts,
            "reason": str(compiler.get("reason") or "")[:400] or None,
            "source_hash_match": source_hash_match,
            # The v2 template uses verified snippets, but the actual supplied
            # excerpt identities/hashes are not separately audited per attempt.
            "retrieved_excerpts_used": "unknown/not recorded",
        },
        "guidance_disposition": disposition,
        "strategy_count": len(session.get("strategy_ids", []))
        if isinstance(session.get("strategy_ids"), list)
        else None,
    }


def _reference_markdown(summary: dict[str, Any]) -> list[str]:
    """Readable audit summary derived from saved records, not URL accessibility."""
    compiler = summary["compiler"]
    rows = [
        "## Research-reference preparation",
        "",
        (
            f"{summary['selected_count'] if summary['selected_count'] is not None else 'unknown/not recorded'} selected · "
            f"{summary['verified_count']} retrieved with verified excerpts · "
            f"Compilation {compiler['status']} "
            f"({compiler['attempt_count']}/3 dispatched attempts)."
        ),
        "",
        f"**Guidance disposition:** {summary['guidance_disposition']}",
        "",
        f"**Compiler received retrieved excerpts:** {compiler['retrieved_excerpts_used']}",
        "",
    ]
    if compiler.get("source_hash_match") is False:
        rows.extend(["**WARNING: compiled source snapshot hash mismatch.**", ""])
    if compiler.get("reason") and compiler["status"] != "completed":
        rows.extend([f"**Compilation degraded:** {compiler['reason']}", ""])
    for index, ref in enumerate(summary["references"], start=1):
        verified = (
            "verified"
            if ref["excerpt_integrity"] is True
            else "invalid/missing hash"
            if ref["excerpt_integrity"] is False
            else "unknown/not recorded"
        )
        rows.extend(
            [
                f"{index}. {ref['title']} — {ref['url']}",
                (
                    f"   Retrieval: {ref['retrieval_status']}; "
                    f"HTTP: {ref['http_status'] if ref['http_status'] is not None else 'unknown/not recorded'}; "
                    f"reason: {ref['reason'] or 'none recorded'}; "
                    f"excerpt: {'present' if ref['excerpt_present'] else 'absent'}; "
                    f"excerpt integrity: {verified}."
                ),
            ]
        )
    rows.append("")
    for attempt in compiler["attempts"]:
        rows.extend(
            [
                (
                    f"- Compiler attempt {attempt['number']}: {attempt['status']} · "
                    f"HTTP {attempt['http_status'] if attempt['http_status'] is not None else 'unknown/not recorded'} · "
                    f"code {attempt['error_code'] or 'unknown/not recorded'} · "
                    f"failure {attempt['failure_type'] or 'none'} · "
                    f"validation {attempt['validation_failure'] or 'none'} · "
                    f"usage {attempt['usage_status'] or 'unknown/not recorded'} · "
                    f"retry {attempt['retry_decision'] or 'unknown/not recorded'}."
                ),
            ]
        )
    rows.extend(["", "---", ""])
    return rows


def _gemini_token_evidence(session: dict[str, Any]) -> list[str]:
    """Summarize saved original Vertex receipts without dispatch or billing claims.

    The session's current cap can change on Resume. It is not proof of the
    historical wire cap; unknown usage and missing reasoning remain unknown.
    """
    rows: list[str] = []
    steps = session.get("steps")
    if not isinstance(steps, list):
        return rows

    def count(value: Any) -> str:
        return f"{value:,}" if type(value) is int and 0 <= value <= 2**53 - 1 else "unknown"

    for step in steps:
        if not isinstance(step, dict):
            continue
        observation = step.get("inference_observation")
        if not isinstance(observation, dict) or observation.get("provider") != "vertex":
            continue
        model = observation.get("model")
        model_label = (
            model
            if isinstance(model, str) and re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", model)
            else "unknown"
        )
        usage = observation.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        incoming = usage.get("input_tokens")
        outgoing = usage.get("output_tokens")
        reasoning = usage.get("reasoning_output_tokens")
        visible = (
            outgoing - reasoning
            if type(outgoing) is int
            and type(reasoning) is int
            and 0 <= reasoning <= outgoing <= 2**53 - 1
            else None
        )
        role = step.get("role")
        role_label = role if role in {"investigator", "skeptic"} else "other"
        status = step.get("status")
        status_label = (
            status if status in {"completed", "incomplete", "interrupted", "failed"} else "unknown"
        )
        receipt = observation.get("receipt_state")
        receipt_label = receipt if receipt in {"terminal", "unknown"} else "unknown"
        terminal = observation.get("terminal_reason")
        terminal_label = terminal if terminal in {"STOP", "MAX_TOKENS"} else "other/unknown"
        cycle = step.get("cycle")
        cycle_label = str(cycle) if type(cycle) is int and 0 < cycle <= 100000 else "unknown"
        validity = "invalid" if usage.get("invalid") is True else "unverified"
        rows.append(
            f"| {cycle_label} / {role_label} | {model_label} | {status_label} | "
            f"{receipt_label} / {terminal_label} | {count(incoming)} | {count(outgoing)} | "
            f"{count(reasoning)} | {count(visible)} | {validity} |"
        )
    if not rows:
        return []
    cap = session.get("output_token_limit")
    return [
        "## Gemini token evidence (saved attempts)",
        "",
        (
            "These counts come from saved provider observations; they are not a Google Cloud "
            "quota report or proof of billing settlement. Output includes thinking tokens; "
            "visible output excludes known thinking tokens only. Missing counts remain unknown."
        ),
        "",
        "Session output-token setting at export: "
        + count(cap)
        + ". It may have changed on Resume; **the historical per-attempt wire cap is not established**.",
        "",
        "| Turn / role | Model | Saved status | Receipt / finish | Input | Output incl. thinking | Thinking | Visible output | Usage validity |",
        "|---|---|---|---|---:|---:|---:|---:|---|",
        *rows,
        "",
    ]


def markdown_export(
    events: list[dict[str, Any]],
    session: dict[str, Any],
    short_name: str,
    reference_preparation: dict[str, Any] | None = None,
) -> str:
    """Render old or new canonical frames as a readable, disposable Markdown download."""
    output = [
        f"# {short_name}, Session {session.get('number', '—')}",
        "",
        "Provider requests, responses, and metadata are paired below. The persistent append-only log keeps complete structured events and raw response wire for retained events; this download summarizes duplicate raw-wire strings to keep Markdown previews readable.",
        "",
    ]
    # Projected from the same saved lifecycle state shown in the research UI.
    # This is a sanitized human-readable summary, not a substitute for raw wire.
    if session.get("status") in {"paused", "stopped", "failed", "ended", "completed"}:
        output.extend(
            [
                "## Final saved session status",
                "",
                f"Status: {_redact(str(session.get('status') or 'unknown'))}",
                f"Stage: {_redact(str(session.get('current_action') or 'not recorded'))}",
                f"Reason code: {_redact(str(session.get('termination_reason_code') or 'not recorded'))}",
                f"Reason: {_redact(str(session.get('reason') or session.get('message') or 'not recorded'))}",
                "",
            ]
        )
    if reference_preparation is not None:
        output.extend(_reference_markdown(reference_preparation))
    output.extend(_gemini_token_evidence(session))
    completed: set[str] = set()
    by_request: dict[str, dict[str, Any]] = {
        str(event["request_id"]): event
        for event in events
        if event.get("type") == "provider_request" and event.get("request_id")
    }
    for event in events:
        if event.get("type") in {"provider_response", "provider_failure"}:
            request_id = str(event.get("request_id", ""))
            if request_id in completed:
                continue
            output.extend(
                [
                    _event_markdown(
                        event, [by_request[request_id]] if request_id in by_request else []
                    ),
                    "",
                ]
            )
            completed.add(request_id)
            continue
        if event.get("type") == "provider_request" and any(
            row.get("request_id") == event.get("request_id")
            and row.get("type") in {"provider_response", "provider_failure"}
            for row in events
        ):
            continue
        output.extend(
            [
                _event_markdown(
                    event, [row for row in events if row.get("type") == "provider_request"]
                ),
                "",
            ]
        )
    output.append("## Canonical event records\n")
    for event in events:
        display_event = dict(event)
        wire = display_event.get("response_wire")
        if isinstance(wire, str) and len(wire) > 4096:
            display_event["response_wire"] = (
                f"[{len(wire)} characters retained in the persistent append-only session log]"
            )
        output.extend(
            [
                f"<details><summary>Event {event.get('seq', '—')} · {event.get('type', 'event')} · canonical JSON</summary>",
                "",
                "```json",
                json.dumps(display_event, ensure_ascii=False, indent=2),
                "```",
                "</details>",
                "",
            ]
        )
    return "\n".join(output).rstrip() + "\n"


def _saved_supervisor_text(assessment: dict[str, Any]) -> str:
    """Render only the saved assessment, without inventing raw provider history."""
    labels = {
        "objective_alignment": "Objective alignment",
        "originality": "Originality",
        "substantive_advancement": "Substantive advancement",
        "evidence_validation": "Evidence & validation",
        "research_health": "Research health",
    }
    scores = assessment.get("dimensions")
    dimension_text = ""
    if isinstance(scores, dict):
        dimension_text = "\n".join(
            f"{label}: {float(scores[key]):.1f}/10.0"
            for key, label in labels.items()
            if type(scores.get(key)) in {int, float}
        )
    recipient_labels = {
        "ai_1": "AI #1",
        "ai_2": "AI #2",
        "both": "both investigators",
    }
    if assessment.get("action") == "continue":
        intervention = "No intervention."
    else:
        recipient = recipient_labels.get(str(assessment.get("recipient")), "both investigators")
        intervention = f"Intervention to {recipient}: {assessment.get('guidance', '')}"
    candidate = (
        " Unverified breakthrough candidate: "
        + str(assessment.get("breakthrough_detail", ""))[:1200]
        if assessment.get("breakthrough_candidate")
        else ""
    )
    return (
        str(assessment.get("assessment", ""))[:1000]
        + "\n\n"
        + intervention
        + ("\n\n" + dimension_text if dimension_text else "")
        + candidate
    )


def _transcript_json_display(value: Any, depth: int = 0) -> str:
    """Pretty-print decoded JSON without converting exact decimals to floats."""
    if isinstance(value, dict):
        opening, closing = "{", "}"
        items = [
            json.dumps(key, ensure_ascii=False) + ": " + _transcript_json_display(item, depth + 1)
            for key, item in value.items()
        ]
    elif isinstance(value, list):
        opening, closing = "[", "]"
        items = [_transcript_json_display(item, depth + 1) for item in value]
    elif isinstance(value, Decimal):
        return str(value)
    else:
        return json.dumps(value, ensure_ascii=False)
    if not items:
        return opening + closing
    prefix = "  " * (depth + 1)
    return opening + "\n" + prefix + (",\n" + prefix).join(items) + "\n" + "  " * depth + closing


def _transcript_readable_response(decoded: Any, raw: str) -> str:
    """Retain provider field order and all nested values in display text."""
    if not isinstance(decoded, dict):
        return raw
    parts: list[str] = []
    for key, item in decoded.items():
        label = key.replace("_", " ")
        label = label[:1].upper() + label[1:]
        if isinstance(item, str):
            body = item
        elif isinstance(item, list) and all(type(entry) in {str, int, Decimal} for entry in item):
            body = "\n".join(f"- {entry}" for entry in item)
        else:
            body = _transcript_json_display(item)
        parts.append(f"#### {label}\n\n{body}")
    return "\n\n".join(parts)


def _transcript_unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key in transcript response")
        result[key] = value
    return result


def _transcript_reject_constant(value: str) -> Any:
    raise ValueError(f"Nonfinite JSON number: {value}")


def _transcript_canonical_content(value: Any) -> str:
    """Type-preserving, ordered object encoding; never round through JS Number."""
    if isinstance(value, dict):
        return (
            "{"
            + ",".join(
                json.dumps(key, ensure_ascii=True) + ":" + _transcript_canonical_content(value[key])
                for key in sorted(value)
            )
            + "}"
        )
    if isinstance(value, list):
        return "[" + ",".join(_transcript_canonical_content(item) for item in value) + "]"
    if isinstance(value, Decimal):
        # A decimal token cannot collide with an integer or quoted JSON string.
        # Retain exact decimal precision; conservatively distinguish scales.
        return "d" + str(value)
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))


def _transcript_response_evidence(value: Any) -> dict[str, Any]:
    """Derive display text and content identity from the same retained reply.

    Evidence is disposable and separate from the raw event; malformed, duplicate
    or redacted content must never prove exact acceptance.
    """
    try:
        raw = _response_text(value)
    except (ValueError, RecursionError):
        return {"text": "", "content_digest": None}
    safe_raw = _redact(raw)
    evidence: dict[str, Any] = {"text": safe_raw, "content_digest": None}
    if not raw:
        return evidence
    try:
        decoded = json.loads(
            raw,
            object_pairs_hook=_transcript_unique_object,
            parse_float=Decimal,
            parse_constant=_transcript_reject_constant,
        )
    except (ValueError, RecursionError, DecimalException):
        if raw.lstrip().startswith(("{", "[")):
            return {
                "text": "Malformed structured response; original retained content is unverified.",
                "content_digest": None,
            }
        decoded = None
    try:
        if isinstance(decoded, (dict, list)):
            safe_decoded = _redact(decoded)
            if safe_decoded != decoded:
                evidence["text"] = _transcript_readable_response(
                    safe_decoded, _transcript_json_display(safe_decoded)
                )
                return evidence
            canonical = "json:" + _transcript_canonical_content(decoded)
        else:
            canonical = "text:" + json.dumps(raw, ensure_ascii=True)
        evidence["text"] = _redact(_transcript_readable_response(decoded, raw))
        if safe_raw == raw and "[REDACTED]" not in raw:
            evidence["content_digest"] = hashlib.sha256(canonical.encode("ascii")).hexdigest()
    except (ValueError, RecursionError):
        # Never let unusable historical content establish acceptance.
        return {"text": safe_raw, "content_digest": None}
    return evidence


def transcript_accepted_response_digest(response: Any, accepted_text: str) -> str | None:
    """Commit only the exact validated reply, not a different extracted block."""
    try:
        if _response_text(response) != accepted_text:
            return None
        return _transcript_response_evidence(response)["content_digest"]
    except (ValueError, RecursionError, DecimalException):
        # Transcript diagnostics must not change the research outcome.
        return None


def _transcript_conversion_digest(text: str) -> str | None:
    if (
        not 40 <= len(text) <= 20000
        or not text.strip()
        or "[REDACTED]" in text
        or _redact(text) != text
    ):
        return None
    try:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    except UnicodeError:
        return None


def _transcript_event_evidence(event: dict[str, Any]) -> dict[str, Any]:
    if event.get("type") == "provider_response":
        evidence = _transcript_response_evidence(event.get("response"))
        evidence["conversion_digest"] = (
            _transcript_conversion_digest(evidence["text"]) if evidence["content_digest"] else None
        )
        return evidence
    message = str(event.get("message") or "")
    return {
        "text": _redact(message),
        "content_digest": None,
        "conversion_digest": _transcript_conversion_digest(message),
    }


def _saved_pmt_label(step: dict[str, Any]) -> str | None:
    """Format recorded PMT only; never reconstruct from current preferences."""
    pmt = step.get("pmt")
    if not isinstance(pmt, dict):
        return None
    provider, model, thinking = (pmt.get(key) for key in ("provider", "model", "thinking"))
    if not isinstance(provider, str) or not isinstance(model, str) or not isinstance(thinking, str):
        return None
    from sigma.provider_pmt import PMT, format_pmt

    return format_pmt(PMT(provider, model, thinking, pmt.get("sponsored") is True))


def _transcript_step_label(step: dict[str, Any]) -> str:
    role = _event_role_label(step)
    if step.get("brainstorm_message_version") == 1 and role in {"Investigator", "Skeptic"}:
        role = "AI #1" if role == "Investigator" else "AI #2"
    pmt = step.get("pmt_label")
    if isinstance(pmt, str) and pmt:
        return f"{role} · {pmt}" + (" · Sponsored" if step.get("sponsored") is True else "")
    return role


def transcript_saved_steps(session: dict[str, Any]) -> list[dict[str, Any]]:
    """Read-only, redacted saved state; never append reconstructed raw events."""
    rows: list[dict[str, Any]] = []
    for key in ("steps", "supervisor_reviews"):
        items = session.get(key)
        if not isinstance(items, list):
            continue
        for step in items:
            if not isinstance(step, dict) or not isinstance(step.get("id"), str) or not step["id"]:
                continue
            role = "supervisor" if key == "supervisor_reviews" else step.get("role")
            if role not in ("investigator", "skeptic", "supervisor"):
                continue
            status = step.get("status")
            if not isinstance(status, str):
                continue
            row: dict[str, Any] = {"step_id": step["id"], "role": role, "status": status}
            for field in (
                "strategy_id",
                "request_id",
                "started_at",
                "finished_at",
                "attempt_status",
                "failure_kind",
                "interruption_reason",
                "incomplete_reason",
                "reason",
            ):
                value = step.get(field)
                if isinstance(value, str) and value:
                    row[field] = value
            # Historical single-strategy sessions stored the strategy on the
            # session instead of the step. Do not infer it for a portfolio.
            if (
                "strategy_id" not in row
                and key == "steps"
                and not session.get("strategy_runs")
                and isinstance(session.get("strategy_id"), str)
            ):
                row["strategy_id"] = session["strategy_id"]
            if type(step.get("cycle")) is int and step["cycle"] > 0:
                row["round"] = step["cycle"]
            if type(step.get("brainstorm_mode")) is bool:
                row["brainstorm_mode"] = step["brainstorm_mode"]
            if status == "completed":
                pmt_label = _saved_pmt_label(step)
                if pmt_label is not None:
                    row["pmt_label"] = pmt_label
                    saved_pmt = step.get("pmt")
                    if isinstance(saved_pmt, dict) and type(saved_pmt.get("sponsored")) is bool:
                        row["sponsored"] = saved_pmt["sponsored"]
                if role in {"investigator", "skeptic"} and (
                    "transcript_accepted_response_digest" in step
                ):
                    digest = step["transcript_accepted_response_digest"]
                    row["accepted_response_digest"] = (
                        digest
                        if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)
                        else None
                    )
                output = step.get("output")
                if role == "supervisor" and isinstance(step.get("assessment"), dict):
                    row["text"] = _saved_supervisor_text(_redact(step["assessment"]))
                elif isinstance(output, (dict, list)):
                    row.update(
                        _transcript_response_evidence(
                            {"output_text": json.dumps(_redact(output), ensure_ascii=False)}
                        )
                    )
                elif isinstance(output, str):
                    # Preserve duplicate keys and exact numeric tokens until
                    # the strict evidence parser has validated/redacted them.
                    row.update(_transcript_response_evidence({"output_text": output}))
                if (
                    role in {"investigator", "skeptic"}
                    and type(step.get("brainstorm_message_version")) is int
                    and step["brainstorm_message_version"] == 1
                    and isinstance(output, dict)
                    and set(output) == {"message"}
                    and isinstance(output["message"], str)
                    and output["message"].strip()
                ):
                    # Keep canonical evidence/digests from the entire saved object.
                    row["text"] = _redact(output["message"])
                    row["brainstorm_message_version"] = 1
                    row["brainstorm_mode"] = True
            if isinstance(step.get("partial_output"), str):
                row["partial_text"] = step["partial_output"]
            rows.append(_redact(row))
    return rows


def _transcript_saved_by_id(
    saved_steps: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    counts: dict[str, int] = {}
    by_id: dict[str, dict[str, Any]] = {}
    for step in saved_steps:
        identifier = step.get("step_id")
        if isinstance(identifier, str):
            counts[identifier] = counts.get(identifier, 0) + 1
            by_id[identifier] = step
    return {identifier: step for identifier, step in by_id.items() if counts[identifier] == 1}


def _transcript_consistent_attribution(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return all(
        left.get(field) is None or right.get(field) is None or left[field] == right[field]
        for field in ("step_id", "role", "strategy_id", "round")
    )


def _transcript_correlated_step(
    event: dict[str, Any],
    request: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
    by_request: dict[str, dict[str, Any]],
    ambiguous_saved_requests: set[str],
) -> dict[str, Any] | None:
    if not _transcript_consistent_attribution(event, request):
        return None
    identifiers = {
        value for row in (event, request) if isinstance(value := row.get("step_id"), str) and value
    }
    if len(identifiers) > 1:
        return None
    request_id = event.get("request_id")
    if identifiers:
        step = by_id.get(next(iter(identifiers)))
    elif isinstance(request_id, str):
        step = by_request.get(request_id)
    else:
        step = None
    if step is None:
        return None
    known_request = step.get("request_id")
    if isinstance(request_id, str) and (
        request_id in ambiguous_saved_requests
        or (request_id in by_request and by_request[request_id] is not step)
    ):
        return None
    if known_request and (
        known_request in ambiguous_saved_requests or (request_id and request_id != known_request)
    ):
        return None
    for field in ("role", "strategy_id", "round"):
        known = step.get(field)
        if known is not None and any(
            row.get(field) is not None and row[field] != known for row in (event, request)
        ):
            return None
    return step


def _transcript_claimed_attribution(event: dict[str, Any], request: dict[str, Any]) -> str:
    def describe(row: dict[str, Any]) -> str:
        return ", ".join(
            f"{label} {row[field]}"
            for label, field in (
                ("strategy", "strategy_id"),
                ("turn", "round"),
                ("step", "step_id"),
                ("request", "request_id"),
            )
            if row.get(field) is not None
        )

    own, paired = describe(event), describe(request)
    request_claim = f"request claims {paired}" if paired and paired != own else ""
    return "; ".join(part for part in (own, request_claim) if part)


def _transcript_raw_group(
    strategy: Any, turn: Any, sequence: int, uncertain: bool, claimed: str
) -> tuple[str, str]:
    if uncertain:
        label = "Uncertain attribution" + (f" · Claimed {claimed}" if claimed else "")
        return f"event:{sequence}", label
    if type(turn) is not int or turn < 1:
        return f"event:{sequence}", "Session activity"
    return (
        f"{strategy or 'session'}:{turn}",
        f"Turn {turn}" + (f" · Strategy {strategy}" if strategy else ""),
    )


def _transcript_review_key(strategy: Any, turn: Any, message: str) -> tuple[str, str, str]:
    return str(strategy), str(turn), message


def _transcript_saved_message(step: dict[str, Any]) -> str:
    status = str(step.get("status") or "unknown")
    if status == "completed":
        return str(step.get("text") or "Saved completion has no retained response text.")
    details = [
        str(step[field])
        for field in (
            "attempt_status",
            "failure_kind",
            "interruption_reason",
            "incomplete_reason",
            "reason",
        )
        if step.get(field)
    ]
    message = f"Saved step status: {status}."
    if details:
        message += " " + "; ".join(details) + "."
    if step.get("partial_text"):
        message += "\n\nSaved partial output (not accepted):\n\n" + str(step["partial_text"])
    return message


def _transcript_content_matches(
    step: dict[str, Any], evidence: dict[str, Any], message: str
) -> bool:
    if "accepted_response_digest" in step or "content_digest" in step:
        expected = step.get("accepted_response_digest", step.get("content_digest"))
        return bool(evidence.get("content_digest")) and evidence["content_digest"] == expected
    return step.get("text") == message


def transcript_markdown_export(
    events: list[dict[str, Any]],
    interventions: list[dict[str, Any]],
    session: dict[str, Any],
    title: str,
    saved_steps: list[dict[str, Any]] | None = None,
    *,
    conversion_sources: dict[int, str] | None = None,
) -> str:
    """Project durable provider and human records into a complete readable transcript.

    This is an export view, never a competing authoritative research record.
    Preserve retention notices and show newest turns first; preserve author
    order inside each paired turn.
    """
    requests: dict[str, dict[str, Any]] = {}
    ambiguous_requests: set[str] = set()
    failed_requests: set[str] = set()
    raw_response_counts: dict[str, int] = {}
    terminal_counts: dict[str, int] = {}
    sequence_counts: dict[int, int] = {}
    for event in events:
        if type(sequence := event.get("seq")) is int:
            sequence_counts[sequence] = sequence_counts.get(sequence, 0) + 1
        request_id = str(event.get("request_id") or "")
        if not request_id:
            continue
        if event.get("type") == "provider_request":
            if request_id in requests:
                ambiguous_requests.add(request_id)
            requests[request_id] = event
        elif event.get("type") == "provider_failure":
            failed_requests.add(request_id)
            terminal_counts[request_id] = terminal_counts.get(request_id, 0) + 1
        elif event.get("type") == "provider_response":
            raw_response_counts[request_id] = raw_response_counts.get(request_id, 0) + 1
            terminal_counts[request_id] = terminal_counts.get(request_id, 0) + 1
    for request_id in ambiguous_requests:
        requests.pop(request_id)
    responded: set[str] = set()
    contradictory_requests: set[str] = set()
    for event in events:
        request_id = str(event.get("request_id") or "")
        request = requests.get(request_id)
        if event.get("type") in {"provider_response", "provider_failure"} and request is not None:
            if (
                _transcript_consistent_attribution(event, request)
                and type(request.get("seq")) is int
                and type(event.get("seq")) is int
                and request["seq"] < event["seq"]
            ):
                responded.add(request_id)
            else:
                contradictory_requests.add(request_id)
    responded.difference_update(contradictory_requests)

    by_id = _transcript_saved_by_id(saved_steps or [])
    by_request: dict[str, dict[str, Any]] = {}
    ambiguous_saved_requests: set[str] = set()
    saved_reviews: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for step in saved_steps or []:
        request_id = step.get("request_id")
        if isinstance(request_id, str) and request_id:
            if request_id in by_request:
                ambiguous_saved_requests.add(request_id)
            by_request[request_id] = step
        if (
            step.get("role") == "supervisor"
            and step.get("status") == "completed"
            and step.get("text")
        ):
            key = _transcript_review_key(
                step.get("strategy_id"), step.get("round"), str(step["text"])
            )
            saved_reviews.setdefault(key, []).append(step)
    for request_id in ambiguous_saved_requests:
        by_request.pop(request_id)
    by_request = {
        request_id: step for request_id, step in by_request.items() if step.get("step_id") in by_id
    }

    def correlate(event: dict[str, Any]) -> dict[str, Any] | None:
        request_id = str(event.get("request_id") or "")
        if request_id in ambiguous_requests or request_id in contradictory_requests:
            return None
        return _transcript_correlated_step(
            event, requests.get(request_id, {}), by_id, by_request, ambiguous_saved_requests
        )

    # A persisted running step is the admission identity, not proof of the
    # request ID generated later inside the provider call. Count compatible
    # unresolved requests without inventing a durable request binding.
    active = session.get("status") in {"running", "queued"}
    possible_attempts: dict[str, int] = {}
    if active:
        for event in events:
            request_id = str(event.get("request_id") or "")
            if (
                event.get("type") != "provider_request"
                or not request_id
                or request_id in responded
                or request_id in failed_requests
                or request_id in raw_response_counts
            ):
                continue
            step = correlate(event)
            if (
                step is not None
                and step["status"] == "running"
                and not step.get("request_id")
                and event.get("step_id") == step["step_id"]
            ):
                identifier = step["step_id"]
                possible_attempts[identifier] = possible_attempts.get(identifier, 0) + 1

    reviews_by_event: dict[int, dict[str, Any]] = {}
    review_counts: dict[str, int] = {}
    for index, event in enumerate(events):
        if event.get("type") != "session_event" or event.get("event_kind") != "supervisor.review":
            continue
        if event.get("role") != "supervisor":
            continue
        message = str(event.get("message") or "")
        review = correlate(event)
        if review is None and not event.get("step_id") and not event.get("request_id"):
            key = _transcript_review_key(event.get("strategy_id"), event.get("round"), message)
            matches = saved_reviews.get(key, [])
            if len(matches) == 1 and matches[0].get("step_id") in by_id:
                review = matches[0]
        if (
            review is not None
            and review.get("role") == "supervisor"
            and review.get("status") == "completed"
            and (not event.get("request_id") or review.get("request_id") == event["request_id"])
            and message
            and review.get("text") == message
        ):
            reviews_by_event[index] = review
            identifier = review["step_id"]
            review_counts[identifier] = review_counts.get(identifier, 0) + 1

    represented: set[str] = set()
    rows: list[tuple[str, int, str | None, str, str]] = []
    # Intervention target metadata is used solely for grouping, never to alter
    # the retained Human content.
    human_targets: dict[int, str] = {}
    for index, event in enumerate(events):
        kind = event.get("type")
        stamp = str(event.get("timestamp") or "")
        sequence = int(event.get("seq") or 0)
        request_id = str(event.get("request_id") or "")
        step = correlate(event)
        bound = step is not None and bool(request_id) and step.get("request_id") == request_id
        if kind in {"provider_response", "provider_failure"}:
            request = requests.get(request_id, {})
            role = _event_role_label(
                {"role": event.get("role") or request.get("role") or (step or {}).get("role")}
            )
            turn = event.get("round") or request.get("round") or (step or {}).get("round", "—")
            strategy = (
                event.get("strategy_id")
                or request.get("strategy_id")
                or (step or {}).get("strategy_id")
            )
            evidence = (
                _transcript_response_evidence(event.get("response"))
                if kind == "provider_response"
                else {}
            )
            message = (
                str(evidence["text"])
                if kind == "provider_response"
                else str(
                    event.get("provider_error") or event.get("message") or "Provider call failed."
                )
            )
            label = role
            accepted_response = False
            if kind == "provider_failure":
                label += " · Provider failure"
            elif saved_steps is not None:
                if (
                    step is not None
                    and bound
                    and step["status"] == "completed"
                    and request_id not in failed_requests
                    and raw_response_counts.get(request_id) == 1
                    and bool(message)
                    and _transcript_content_matches(step, evidence, message)
                ):
                    label += " · Accepted response"
                    accepted_response = True
                    represented.add(step["step_id"])
                elif request_id in failed_requests:
                    label += " · Provider response with recorded failure"
                elif (
                    request_id in ambiguous_requests
                    or request_id in contradictory_requests
                    or raw_response_counts.get(request_id, 0) > 1
                ):
                    label += " · Provider response with ambiguous correlation"
                else:
                    label += " · Raw response (acceptance unverified)"
            if conversion_sources is not None:
                if (
                    accepted_response
                    and step is not None
                    and step.get("role") in {"investigator", "skeptic"}
                    and role in {"Investigator", "Skeptic"}
                    and step.get("brainstorm_message_version") != 1
                    and bool(evidence.get("content_digest"))
                    and evidence.get("content_digest") == step.get("content_digest")
                    and sequence_counts.get(sequence) == 1
                    and _transcript_conversion_digest(message)
                ):
                    conversion_sources[sequence] = message
                continue
            lightweight = (
                accepted_response
                and step is not None
                and step.get("brainstorm_message_version") == 1
            )
            if accepted_response and step is not None:
                label = _transcript_step_label(step) + " · Accepted response"
            if lightweight and step is not None:
                label = _transcript_step_label(step)
                message = _transcript_saved_message(step)
            if (
                not lightweight
                and accepted_response
                and step is not None
                and "accepted_response_digest" in step
                and evidence["content_digest"] != step.get("content_digest")
            ):
                label += " (saved output differs)"
                message += (
                    "\n\n---\n\n#### Saved result (after local processing)\n\n"
                    + _transcript_saved_message(step)
                )
            uncertain = saved_steps is not None and not bound
            group_key, group_label = _transcript_raw_group(
                strategy, turn, sequence, uncertain, _transcript_claimed_attribution(event, request)
            )
            provenance = f"Raw event #{sequence}."
            if request and request_id not in contradictory_requests:
                provenance += f" Request event #{request.get('seq', '—')}"
                if request.get("timestamp"):
                    provenance += f" at {request['timestamp']}"
                provenance += "."
            stamp_line = f"*{stamp}*\n\n" if stamp else "Time unavailable.\n\n"
            rows.append(
                (
                    stamp,
                    sequence,
                    group_key,
                    group_label,
                    f"### {label}\n\n"
                    + stamp_line
                    + ("" if lightweight else provenance + "\n\n")
                    + _markdown_payload(message or "Historical reply text unavailable.", role),
                )
            )
        elif kind == "provider_request":
            if conversion_sources is not None:
                continue
            if request_id in responded and request_id not in ambiguous_requests:
                continue
            terminal_evidence = request_id in terminal_counts
            pending = not terminal_evidence and (
                saved_steps is None
                or (
                    step is not None
                    and bound
                    and step["status"] == "running"
                    and session.get("status") in {"running", "queued"}
                )
            )
            if step is not None and pending:
                represented.add(step["step_id"])
            possible = (
                possible_attempts.get(step["step_id"], 0)
                if step is not None
                and request_id
                and request_id not in failed_requests
                and request_id not in raw_response_counts
                and event.get("step_id") == step["step_id"]
                else 0
            )
            if pending:
                title_suffix, body = "Request pending", "Awaiting response."
            elif terminal_evidence:
                title_suffix = "Provider request (contradictory terminal evidence)"
                body = "Terminal evidence exists; request identity or chronology is unverified."
            elif possible:
                title_suffix = (
                    "Provider request (possibly active; attempt unconfirmed)"
                    if possible == 1
                    else "Provider request (active step; attempt ambiguous)"
                )
                body = (
                    "Saved step is running; this raw request may be in flight. "
                    "Its attempt identity and outcome are unconfirmed."
                    if possible == 1
                    else "Saved step is running; multiple unresolved raw requests match. "
                    "Which attempt is active and their outcomes are unconfirmed."
                )
            else:
                title_suffix = "Response not retained"
                body = "Raw response unavailable; outcome unverified."
            turn = event.get("round") or (step or {}).get("round", "—")
            strategy = event.get("strategy_id") or (step or {}).get("strategy_id")
            group_key, group_label = _transcript_raw_group(
                strategy,
                turn,
                sequence,
                saved_steps is not None and (not bound or terminal_evidence),
                _transcript_claimed_attribution(event, {}),
            )
            stamp_line = f"*{stamp}*\n\n" if stamp else "Time unavailable.\n\n"
            rows.append(
                (
                    stamp,
                    sequence,
                    group_key,
                    group_label,
                    f"### {_event_role_label(event)} · {title_suffix}\n\n"
                    + stamp_line
                    + f"Raw request event #{sequence}.\n\n{body}",
                )
            )
        elif kind == "session_event" and event.get("event_kind") == "supervisor.review":
            review = reviews_by_event.get(index)
            accepted = review is not None and review_counts.get(review["step_id"]) == 1
            if review is not None and accepted:
                represented.add(review["step_id"])
            if conversion_sources is not None:
                message = str(event.get("message") or "")
                if (
                    accepted
                    and sequence_counts.get(sequence) == 1
                    and _transcript_conversion_digest(message)
                ):
                    conversion_sources[sequence] = message
                continue
            strategy = event.get("strategy_id") or (review or {}).get("strategy_id")
            turn = event.get("round") or (review or {}).get("round", "—")
            uncertain = saved_steps is not None and not accepted
            group_key, group_label = _transcript_raw_group(
                strategy, turn, sequence, uncertain, _transcript_claimed_attribution(event, {})
            )
            label = "Supervisor · Raw review (acceptance unverified)" if uncertain else "Supervisor"
            if review is not None and accepted:
                label = _transcript_step_label(review)
            stamp_line = f"*{stamp}*\n\n" if stamp else "Time unavailable.\n\n"
            rows.append(
                (
                    stamp,
                    sequence,
                    group_key,
                    group_label,
                    f"### {label}\n\n"
                    + stamp_line
                    + _markdown_payload(str(event.get("message") or ""), "Supervisor"),
                )
            )
        elif conversion_sources is not None:
            continue
        elif kind == "session_event" and event.get("event_kind") == "intervention.accepted":
            # The full Human text is projected from the Session below.
            continue
        else:
            label = str(event.get("event_kind") or kind or "Session event").replace("_", " ")
            message = str(event.get("message") or event.get("reason") or event.get("status") or "")
            stamp_line = f"*{stamp}*\n\n" if stamp else "Time unavailable.\n\n"
            rows.append(
                (
                    stamp,
                    sequence,
                    None,
                    "Session activity",
                    f"### {label}\n\n" + stamp_line + _markdown_payload(message, label),
                )
            )
    if conversion_sources is not None:
        return ""
    for index, step in enumerate(saved_steps or []):
        if step["step_id"] in represented:
            continue
        strategy, turn = step.get("strategy_id"), step.get("round", "—")
        stamp = str(
            (step.get("started_at") if step["status"] == "running" else step.get("finished_at"))
            or ""
        )
        duplicate = step["step_id"] not in by_id
        label = _event_role_label(step) if duplicate else _transcript_step_label(step)
        if duplicate:
            group_key = f"event:saved:{index}"
            group_label = "Uncertain attribution · Duplicate saved step identity"
        elif type(turn) is not int or turn < 1:
            group_key = f"event:saved:{index}"
            group_label = "Session activity"
        else:
            group_key = f"{strategy or 'session'}:{turn}"
            group_label = f"Turn {turn}" + (f" · Strategy {strategy}" if strategy else "")
        stamp_line = f"*{stamp}*\n\n" if stamp else "Time unavailable.\n\n"
        rows.append(
            (
                stamp,
                0,
                group_key,
                group_label,
                f"### {label} · Reconstructed from saved state\n\n"
                + stamp_line
                + _markdown_payload(_transcript_saved_message(step), label),
            )
        )
    for index, intervention in enumerate(interventions):
        if not isinstance(intervention, dict) or not intervention.get("submitted_at"):
            continue
        stamp = str(intervention["submitted_at"])
        label = str(intervention.get("kind") or "intervention")
        message = str(intervention.get("text") or "")
        human_sequence = len(events) + index + 1
        targets = intervention.get("target_strategy_ids")
        if isinstance(targets, list) and len(targets) == 1 and isinstance(targets[0], str):
            human_targets[human_sequence] = targets[0]
        rows.append(
            (
                stamp,
                human_sequence,
                None,
                "Human",
                f"### Human · {label}\n\n*{stamp}*\n\n" + _markdown_payload(message, "Human"),
            )
        )
    # A Human message between two agent pairs belongs with the preceding
    # exchange. Other system events remain independently attributed.
    groups: dict[str, dict[str, Any]] = {}
    latest_turn_by_strategy: dict[str, str] = {}
    for stamp, sequence, group_key, label, message in sorted(
        rows, key=lambda item: (not item[0], item[0], item[1])
    ):
        if group_key is not None and not group_key.startswith("event:"):
            strategy_id = group_key.rsplit(":", 1)[0]
            if strategy_id != "session":
                latest_turn_by_strategy[strategy_id] = group_key
        elif label == "Human":
            target = human_targets.get(sequence)
            group_key = latest_turn_by_strategy.get(target) if target else None
        if group_key is None:
            group_key = f"event:{sequence}"
        group = groups.setdefault(group_key, {"label": label, "entries": [], "latest": stamp})
        group["entries"].append((stamp, sequence, message))
        group["latest"] = max(group["latest"], stamp)
    output = [
        f"# {title}, Session {session.get('number', '—')} — Transcript",
        "",
        "Newest turns first; entries with known times are chronological within each turn.",
        "Unknown times are listed separately at the end of their group.",
        "Raw history is not fabricated; entries marked reconstructed come from saved state.",
        "",
    ]
    for group in sorted(groups.values(), key=lambda item: item["latest"], reverse=True):
        output.append(f"## {group['label']}")
        output.append("")
        for _stamp, _sequence, message in sorted(
            group["entries"], key=lambda item: (not item[0], item[0], item[1])
        ):
            output.append(message)
            output.append("")
    if not groups:
        output.append("No transcript entries are recorded.")
    return "\n".join(output).rstrip() + "\n"


def transcript_conversion_source(snapshot: dict[str, Any], sequence: int) -> str | None:
    """Reuse the export's acceptance decisions, without rendering the report."""
    saved = snapshot.get("transcript_state")
    if not isinstance(saved, list):
        return None
    sources: dict[int, str] = {}
    transcript_markdown_export(
        snapshot["events"], [], snapshot["session"], "", saved, conversion_sources=sources
    )
    return sources.get(sequence)


def _next_sequence(path: Path) -> int:
    events, _ = _frames(path)
    return (events[-1].get("seq", len(events)) if events else 0) + 1


def _has_limit_marker(path: Path) -> bool:
    events, _ = _frames(path)
    return any(row.get("type") == "retention_limit" for row in events)


def _transcript_checkpoint(project_file: Path, session_id: str) -> tuple[int, ...] | None:
    """Identity of the atomic persisted session checkpoint, not an in-memory cache."""
    target = (
        project_file
        if project_file.suffix == ".json"
        else project_file / "research-sessions" / f"{session_id}.json"
    )
    try:
        info = target.stat(follow_symlinks=False)
    except OSError:
        return None
    if not S_ISREG(info.st_mode):
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _transcript_state_version(
    project_file: Path, project_id: str, session_id: str, checkpoint: tuple[int, ...]
) -> str:
    # Scope the opaque version to the authorized canonical path and both IDs;
    # an import, atomic replacement or in-place write changes file identity.
    identity = ("transcript-v5", str(project_file), project_id, session_id, checkpoint)
    return hashlib.sha256(repr(identity).encode("utf-8")).hexdigest()


def original_interrupted_attempt_diagnostic(path_value: str, session_id: str) -> dict[str, Any]:
    """Inspect one original registered Vertex unknown receipt, never authorize replay.

    The saved role is descriptive session metadata. The ledger authenticates
    the physical claim, not an independent historical role/semantic commitment.
    A recorded per-attempt hold is not proof of the entire historical budget.
    """
    import sqlite3
    from contextlib import closing
    from dataclasses import asdict

    from sigma import cloud_auth, cloud_research, project_collaboration, research_sessions
    from sigma.inference_adapter import InferenceBinding
    from sigma.projects import ProjectError, project_read_lock
    from sigma.provider_accounting import maximum_liability
    from sigma.provider_admission import (
        _binding_json,
        _digest,
        _read_tariff,
        _receipt_digest,
        _receipt_from_row,
        _units,
    )
    from sigma.provider_pmt import pmt_for_binding
    from sigma.provider_settlement_proof import _read_original_run
    from sigma.provider_vertex_models import VERTEX_MODELS
    from sigma.research_role_ingress import VERSION

    def deny() -> ProjectError:
        return ProjectError("Original interrupted attempt unavailable or access denied.")

    try:
        if str(UUID(session_id)) != session_id:
            raise deny()
        principal = cloud_auth.current_principal()
        workspace = cloud_workspaces.current()
        if (
            principal is None
            or workspace is None
            or workspace.guest
            or principal.subject != workspace.verified_subject
            or principal.email.casefold() != (workspace.email or "").casefold()
        ):
            raise deny()
        with project_read_lock(path_value) as resolved:
            path = str(resolved)
            project_id = inspect_project(path).project.id
            project_collaboration.require_execution_operator(
                path, "session", session_id, "Research session"
            )
            record = research_sessions._read(path, session_id)
            if (
                record.get("id") != session_id
                or record.get("project_id") != project_id
                or record.get("status") not in ("paused", "stopped")
                or record.get("inference_admission_version") != VERSION
            ):
                raise deny()
            candidates = [step for step in record["steps"] if step.get("status") == "interrupted"]
            if len(candidates) != 1:
                raise deny()
            step = candidates[0]
            observation = step["inference_observation"]
            attempt_id, claim_id, wire = (
                step["attempt_id"],
                observation["claim_id"],
                observation["request_sha256"],
            )
            role = step["role"]
            model, effort = observation["model"], observation["reasoning_effort"]
            checkpoint = step["semantic_checkpoint"]
            if (
                role not in ("investigator", "skeptic")
                or str(UUID(attempt_id)) != attempt_id
                or step["id"] != attempt_id
                or sum(item.get("id") == attempt_id for item in record["steps"]) != 1
                or not re.fullmatch(r"[0-9a-f]{32}", claim_id)
                or not re.fullmatch(r"[0-9a-f]{64}", wire)
                or type(step["cycle"]) is not int
                or step["cycle"] < 1
                or sum(
                    branch.get("strategy_id") == step["strategy_id"]
                    for branch in record["strategy_runs"]
                )
                != 1
                or checkpoint.get("version") != VERSION
                or checkpoint.get("role") != role
                or not re.fullmatch(r"[0-9a-f]{64}", checkpoint["sha256"])
                or step.get("inference_admission_version") != VERSION
                or step.get("failure_kind") != "admitted_attempt_not_accepted"
                or observation["attempt_id"] != attempt_id
                or observation["provider"] != "vertex"
                or observation["funding"] != "google_project"
                or observation["receipt_state"] != "unknown"
                or model not in VERTEX_MODELS
                or effort not in VERTEX_MODELS[model].efforts
                or (step["model"], step["reasoning_effort"]) != (model, effort)
            ):
                raise deny()
            locator = cloud_research._project_relpath({"project_path": path}, workspace.path)
            key = record.get("idempotency_key")
            if not locator or not isinstance(key, str) or not key:
                raise deny()
            uri = cloud_research._database().resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")
                job = db.execute(
                    "SELECT owner,workspace_id,project_id,project_relpath,idempotency_key "
                    "FROM admitted_research_jobs_v1 WHERE session_id=?",
                    (session_id,),
                ).fetchone()
                if job is None or tuple(job) != (
                    principal.subject,
                    workspace.workspace_id,
                    project_id,
                    locator,
                    key,
                ):
                    raise deny()
                original = _read_original_run(
                    db,
                    project_id=project_id,
                    session_id=session_id,
                    idempotency_key=key,
                    required_workspace_id=workspace.workspace_id,
                )
                if (
                    original is None
                    or not original.input_policy_present
                    or original.job_status not in ("paused", "terminal", "interrupted")
                    or not any(
                        item.attempt_id == attempt_id and item.state in ("unknown", "unverified")
                        for item in original.attempts
                    )
                ):
                    raise deny()
                for table in (
                    "native_session_attempts_v1",
                    "admitted_research_auxiliary_intents_v1",
                ):
                    if (
                        db.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                        ).fetchone()
                        and db.execute(
                            f"SELECT 1 FROM {table} WHERE attempt_id=?", (attempt_id,)
                        ).fetchone()
                    ):
                        raise deny()
                row = db.execute(
                    "SELECT * FROM provider_attempts_v1 WHERE attempt_id=?", (attempt_id,)
                ).fetchone()
                snapshot = db.execute(
                    "SELECT binding_json,session_generation FROM provider_binding_evidence_v1 "
                    "WHERE attempt_id=?",
                    (attempt_id,),
                ).fetchone()
                if (
                    row is None
                    or snapshot is None
                    or not snapshot["session_generation"]
                    or (
                        row["workspace_id"],
                        row["job_id"],
                        row["operation_id"],
                        row["claim_id"],
                        row["wire_sha"],
                        row["family"],
                        row["kind"],
                        row["funding"],
                        row["model"],
                        row["effort"],
                    )
                    != (
                        workspace.workspace_id,
                        session_id,
                        session_id,
                        claim_id,
                        wire,
                        "vertex",
                        "gemini",
                        "google_project",
                        model,
                        effort,
                    )
                    or row["wire_bytes"] != observation["request_bytes"]
                    or row["state"] != "unknown"
                    or row["conflict"] not in (0, 1)
                ):
                    raise deny()
                binding = InferenceBinding(**json.loads(snapshot["binding_json"]))
                if (
                    _binding_json(binding) != snapshot["binding_json"]
                    or _digest(binding) != row["binding_digest"]
                    or (
                        binding.owner,
                        binding.project,
                        binding.operation_id,
                        binding.attempt_id,
                        binding.family,
                        binding.kind,
                        binding.model,
                        binding.effort,
                        binding.funding,
                        binding.connection_id,
                        binding.location,
                        binding.reasoning_mode,
                    )
                    != (
                        principal.subject,
                        project_id,
                        session_id,
                        attempt_id,
                        "vertex",
                        "gemini",
                        model,
                        effort,
                        "google_project",
                        observation["connection_id"],
                        "global",
                        "standard",
                    )
                    or step["pmt"] != asdict(pmt_for_binding(binding))
                ):
                    raise deny()
                cap = db.execute(
                    "SELECT cost_scope,cost_limit_units,call_limit,token_limit "
                    "FROM provider_job_caps_v1 WHERE workspace_id=? AND job_id=?",
                    (workspace.workspace_id, session_id),
                ).fetchone()
                count, reserved = db.execute(
                    "SELECT COUNT(*),COALESCE(SUM(token_reservation),0) FROM calls "
                    "WHERE workspace_id=? AND session_id=?",
                    (workspace.workspace_id, session_id),
                ).fetchone()
                if cap is None or count > cap["call_limit"] or reserved > cap["token_limit"]:
                    raise deny()
                # Match the mixed-history admission rule without granting new authority.
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='native_session_attempts_v1'"
                ).fetchone():
                    native = db.execute(
                        "SELECT n.state,c.status FROM native_session_attempts_v1 n "
                        "LEFT JOIN calls c ON c.call_id=n.attempt_id "
                        "AND c.workspace_id=n.workspace_id AND c.session_id=n.job_id "
                        "WHERE n.workspace_id=? AND n.job_id=?",
                        (workspace.workspace_id, session_id),
                    ).fetchall()
                    if native and (
                        cap["cost_scope"] != "metered"
                        or original.cumulative_input_limit is not None
                        or any(tuple(item) != ("settled", "usage_estimated") for item in native)
                    ):
                        raise deny()
                call = db.execute(
                    "SELECT workspace_id,session_id,status,token_reservation,input_tokens,"
                    "output_tokens,amount_usd,maximum_liability_usd FROM calls WHERE call_id=?",
                    (attempt_id,),
                ).fetchone()
                held, tokens = row["held_units"], row["token_hold"]
                incoming, outgoing = row["input_bound"], row["output_bound"]
                if (
                    type(held) is not int
                    or type(cap["cost_limit_units"]) is not int
                    or not 0 < held <= cap["cost_limit_units"]
                    or type(tokens) is not int
                    or not 0 < tokens <= cap["token_limit"]
                    or type(incoming) is not int
                    or type(outgoing) is not int
                    or not 0 < incoming <= cap["token_limit"]
                    or not 0 < outgoing <= cap["token_limit"]
                    or type(row["wire_bytes"]) is not int
                    or not 0 < row["wire_bytes"] <= incoming
                    or (
                        original.cumulative_input_limit is not None
                        and incoming > original.cumulative_input_limit
                    )
                    or tokens != incoming + outgoing
                    or held
                    != _units(maximum_liability(_read_tariff(row["tariff"]), incoming, outgoing))
                    or any(
                        row[field] is not None
                        for field in (
                            "charged_units",
                            "observed_input",
                            "observed_output",
                            "receipt_digest",
                        )
                    )
                    or call is None
                    or tuple(call)
                    != (workspace.workspace_id, session_id, "unknown", tokens, None, None, 0, 0)
                ):
                    raise deny()
                receipts = db.execute(
                    "SELECT * FROM provider_receipt_evidence_v1 WHERE attempt_id=? LIMIT 17",
                    (attempt_id,),
                ).fetchall()
                conflict = bool(row["conflict"]) or len(receipts) > 1
                status = None
                if len(receipts) == 1 and not conflict:
                    receipt = _receipt_from_row(receipts[0])
                    if (
                        _receipt_digest(receipt) != receipts[0]["digest"]
                        or receipt.state != "unknown"
                        or receipt.observed_effective_mode is not None
                        or asdict(receipt.usage) != observation["usage"]
                    ):
                        conflict = True
                    elif type(receipt.http_status) is int and 100 <= receipt.http_status <= 599:
                        status = receipt.http_status
                return {
                    "saved_role": role,
                    "semantic_role_ledger_verified": False,
                    "physical_binding_matched": True,
                    "provider": "vertex",
                    "model": model,
                    "reasoning_effort": effort,
                    "funding": "google_project",
                    "region": "global",
                    "http_status": status,
                    "receipt_state": "unknown",
                    "ledger_state": "unknown",
                    "per_attempt_hold_recorded": True,
                    "usage_known": False,
                    "conflict": conflict,
                }
    except (
        sqlite3.Error,
        cloud_research.CloudResearchUnavailable,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        DecimalException,
    ) as exc:
        raise deny() from exc


def original_compiler_attempt_diagnostic(path_value: str, session_id: str) -> dict[str, Any]:
    """Owner-only, read-only diagnostic for the original closed Vertex 404.

    No provider refresh, session recovery, ledger migration or dispatch.
    Missing or contradictory provenance is denied, not reconstructed from
    today's provider selection.
    """
    import sqlite3
    from contextlib import closing
    from dataclasses import asdict

    from sigma import cloud_auth, cloud_research, project_collaboration, research_sessions
    from sigma.inference_adapter import InferenceBinding
    from sigma.projects import ProjectError, project_read_lock
    from sigma.provider_admission import _binding_json, _digest, _receipt_digest, _receipt_from_row
    from sigma.provider_research_auxiliary import ResearchAuxiliaryIntent
    from sigma.provider_settlement_proof import _read_original_run
    from sigma.provider_vertex_models import VERTEX_MODELS
    from sigma.research_admitted_compiler import _checkpoint, _semantic

    def deny() -> ProjectError:
        return ProjectError("Original compiler diagnostic unavailable or access denied.")

    try:
        if str(UUID(session_id)) != session_id:
            raise deny()
        principal = cloud_auth.current_principal()
        workspace = cloud_workspaces.current()
        if (
            principal is None
            or workspace is None
            or workspace.guest
            or principal.subject != workspace.verified_subject
            or principal.email.casefold() != (workspace.email or "").casefold()
        ):
            raise deny()
        with project_read_lock(path_value) as resolved:
            path = str(resolved)
            project_id = inspect_project(path).project.id
            project_collaboration.require_execution_operator(
                path, "session", session_id, "Research session"
            )
            record = research_sessions._read(path, session_id)
            stage = record.get("reference_compilation")
            if (
                record.get("project_id") != project_id
                or record.get("status") not in ("paused", "stopped")
                or not isinstance(stage, dict)
                or stage.get("status") != "interrupted"
                or not isinstance(stage.get("attempts"), list)
                or len(stage["attempts"]) != 1
            ):
                raise deny()
            entry = stage["attempts"][0]
            observation = entry["inference_observation"]
            attempt_id, claim_id, wire = (
                entry["attempt_id"],
                observation["claim_id"],
                observation["wire_sha256"],
            )
            model, effort = observation["model"], observation["reasoning_effort"]
            if (
                not all(
                    isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value)
                    for value in (attempt_id, claim_id)
                )
                or not isinstance(wire, str)
                or not re.fullmatch(r"[0-9a-f]{64}", wire)
                or model not in VERTEX_MODELS
                or effort not in VERTEX_MODELS[model].efforts
                or observation["attempt_id"] != attempt_id
                or observation["provider"] != "vertex"
                or observation["funding"] != "google_project"
                or entry["status"] != "interrupted"
                or entry["failure_type"] != "provider_rejected"
                or entry["provider_http_status"] != 404
                or entry["usage_status"] != "unknown"
                or observation["receipt_state"] != "unknown"
            ):
                raise deny()
            intent = ResearchAuxiliaryIntent(
                path,
                project_id,
                session_id,
                stage["admitted_task_id"],
                attempt_id,
                "reference_compiler",
                _semantic(record)[1],
            )
            if not _checkpoint(record, intent):
                raise deny()
            locator = cloud_research._project_relpath({"project_path": path}, workspace.path)
            key = record.get("idempotency_key")
            if not locator or not isinstance(key, str) or not key:
                raise deny()
            uri = cloud_research._database().resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")
                job = db.execute(
                    "SELECT owner,workspace_id,project_id,project_relpath,idempotency_key "
                    "FROM admitted_research_jobs_v1 WHERE session_id=?",
                    (session_id,),
                ).fetchone()
                if job is None or tuple(job) != (
                    principal.subject,
                    workspace.workspace_id,
                    project_id,
                    locator,
                    key,
                ):
                    raise deny()
                original = _read_original_run(
                    db,
                    project_id=project_id,
                    session_id=session_id,
                    idempotency_key=key,
                    required_workspace_id=workspace.workspace_id,
                )
                if (
                    original is None
                    or len(original.attempts) != 1
                    or original.attempts[0].attempt_id != attempt_id
                    or original.attempts[0].state not in ("unknown", "unverified")
                ):
                    raise deny()
                row = db.execute(
                    "SELECT * FROM provider_attempts_v1 WHERE attempt_id=?", (attempt_id,)
                ).fetchone()
                slot = db.execute(
                    "SELECT session_id,owner,workspace_id,project_id,locator,task_id,"
                    "purpose,context_sha256,closed FROM admitted_research_auxiliary_intents_v1 "
                    "WHERE attempt_id=?",
                    (attempt_id,),
                ).fetchone()
                snapshot = db.execute(
                    "SELECT binding_json,session_generation FROM provider_binding_evidence_v1 "
                    "WHERE attempt_id=?",
                    (attempt_id,),
                ).fetchone()
                if (
                    row is None
                    or slot is None
                    or tuple(slot)
                    != (
                        session_id,
                        principal.subject,
                        workspace.workspace_id,
                        project_id,
                        locator,
                        intent.task_id,
                        intent.purpose,
                        intent.context_sha256,
                        1,
                    )
                    or snapshot is None
                    or not snapshot["session_generation"]
                    or (
                        row["workspace_id"],
                        row["job_id"],
                        row["operation_id"],
                        row["claim_id"],
                        row["wire_sha"],
                        row["family"],
                        row["model"],
                        row["effort"],
                        row["funding"],
                        row["kind"],
                    )
                    != (
                        workspace.workspace_id,
                        session_id,
                        session_id,
                        claim_id,
                        wire,
                        "vertex",
                        model,
                        effort,
                        "google_project",
                        "gemini",
                    )
                    or row["wire_bytes"] != observation["request_bytes"]
                    or row["state"] != "unknown"
                    or row["conflict"] not in (0, 1)
                ):
                    raise deny()
                binding = InferenceBinding(**json.loads(snapshot["binding_json"]))
                if (
                    _binding_json(binding) != snapshot["binding_json"]
                    or _digest(binding) != row["binding_digest"]
                    or (
                        binding.owner,
                        binding.project,
                        binding.operation_id,
                        binding.attempt_id,
                        binding.family,
                        binding.model,
                        binding.effort,
                        binding.funding,
                        binding.connection_id,
                        binding.location,
                        binding.reasoning_mode,
                    )
                    != (
                        principal.subject,
                        project_id,
                        session_id,
                        attempt_id,
                        "vertex",
                        model,
                        effort,
                        "google_project",
                        observation["connection_id"],
                        "global",
                        "standard",
                    )
                ):
                    raise deny()
                receipts = db.execute(
                    "SELECT * FROM provider_receipt_evidence_v1 WHERE attempt_id=?",
                    (attempt_id,),
                ).fetchall()
                if len(receipts) != 1:
                    raise deny()
                receipt = _receipt_from_row(receipts[0])
                if (
                    _receipt_digest(receipt) != receipts[0]["digest"]
                    or receipt.state != "unknown"
                    or receipt.http_status != 404
                    or receipt.observed_effective_mode is not None
                    or asdict(receipt.usage) != observation["usage"]
                ):
                    raise deny()
                cap = db.execute(
                    "SELECT cost_limit_units,token_limit FROM provider_job_caps_v1 "
                    "WHERE workspace_id=? AND job_id=?",
                    (workspace.workspace_id, session_id),
                ).fetchone()
                call = db.execute(
                    "SELECT workspace_id,session_id,status,token_reservation "
                    "FROM calls WHERE call_id=?",
                    (attempt_id,),
                ).fetchone()
                held = row["held_units"]
                tokens = row["token_hold"]
                incoming, outgoing = row["input_bound"], row["output_bound"]
                if (
                    cap is None
                    or type(held) is not int
                    or type(cap["cost_limit_units"]) is not int
                    or not 0 < held <= cap["cost_limit_units"]
                    or type(tokens) is not int
                    or not 0 < tokens <= cap["token_limit"]
                    or type(incoming) is not int
                    or type(outgoing) is not int
                    or not 0 < incoming <= cap["token_limit"]
                    or not 0 < outgoing <= cap["token_limit"]
                    or type(row["wire_bytes"]) is not int
                    or not 0 < row["wire_bytes"] <= incoming
                    or (
                        original.cumulative_input_limit is not None
                        and incoming > original.cumulative_input_limit
                    )
                    or tokens != incoming + outgoing
                    or row["charged_units"] is not None
                    or call is None
                    or tuple(call) != (workspace.workspace_id, session_id, "unknown", tokens)
                ):
                    raise deny()
                return {
                    "attempt_id": attempt_id,
                    "claim_id": claim_id,
                    "wire_sha256": wire,
                    "model": model,
                    "reasoning_effort": effort,
                    "reasoning_mode": "standard",
                    "location": "global",
                    "funding": "google_project",
                    "http_status": 404,
                    "error_category": "provider_rejected",
                    "receipt_state": "unknown",
                    "ledger_state": "unknown",
                    "original_allowance_retained": True,
                    "held_token_bound": tokens,
                    "conflict": bool(row["conflict"]),
                    "original_binding_matched": True,
                    "api_version": None,
                    "quota_project_match": None,
                    "provider_request_id": None,
                    "provider_error_reason": None,
                }
    except (
        sqlite3.Error,
        cloud_research.CloudResearchUnavailable,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        DecimalException,
    ) as exc:
        raise deny() from exc


def read(
    path_value: str, session_id: str, after: int = 0, state_version: str | None = None
) -> dict[str, Any]:
    UUID(session_id)
    view = inspect_project(path_value)
    project_file = project_path(path_value).resolve(strict=True)
    # Project bundles keep session records internally; use the established authorized reader.
    from sigma.research_sessions import get_session

    before_checkpoint = _transcript_checkpoint(project_file, session_id)
    session = get_session(path_value, session_id)
    after_checkpoint = _transcript_checkpoint(project_file, session_id)
    target = _path(project_file, view.project.id, session_id)
    project_dir = target.parent
    with _lock(project_dir / ".project-read-guard"):
        with _queues_guard:
            if str(project_dir) in _closing_projects:
                raise OSError("Project session logs are being deleted")
        short_name = _short_name(
            project_file, view.project.id, title=view.project.title, problem=view.project.problem
        )
        saved_name_file = target.parent / ".short-name"
        has_saved_short_name = (
            saved_name_file.is_file()
            and not saved_name_file.is_symlink()
            and bool(saved_name_file.read_text(encoding="utf-8").strip())
        )
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with _lock(target):
            lockfile_fd = os.open(target.with_suffix(".lock"), os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(lockfile_fd, fcntl.LOCK_EX)
                if not target.exists():
                    _ensure(
                        target, view.project.id, session_id, int(session.get("session_number", 1))
                    )
                events, cursor = _frames(target, start_offset=max(0, after))
            finally:
                fcntl.flock(lockfile_fd, fcntl.LOCK_UN)
                os.close(lockfile_fd)
    # The authorized session read still occurs on every request. Stable
    # persisted checkpoint identity skips all response redaction/formatting
    # and hashing on unchanged polls, without retaining private text in a cache.
    version = None
    if (
        before_checkpoint is not None
        and before_checkpoint == after_checkpoint
        and not session.get("simulated")
    ):
        version = _transcript_state_version(
            project_file, view.project.id, session_id, before_checkpoint
        )
    state: dict[str, Any] = {}
    if version is None or version != state_version:
        saved_steps = transcript_saved_steps(session)
        if version is None:
            version = hashlib.sha256(
                json.dumps(saved_steps, ensure_ascii=False, sort_keys=True).encode("utf-8")
            ).hexdigest()
        if version != state_version:
            state["transcript_state"] = saved_steps
    return {
        "events": events,
        "transcript_responses": {
            str(event["seq"]): _transcript_event_evidence(event)
            for event in events
            if event.get("type") == "provider_response"
            or (
                event.get("type") == "session_event"
                and event.get("event_kind") == "supervisor.review"
            )
        },
        "cursor": cursor,
        "transcript_state_version": version,
        **state,
        "short_name": short_name,
        "saved_short_name": short_name if has_saved_short_name else None,
        "reference_preparation": reference_preparation_summary(session),
        # Human inputs are already part of the authorized saved Session record.
        # Project them alongside the append-only provider log without a second store.
        "interventions": [
            {
                "id": item.get("id", ""),
                "text": _redact(item.get("text", "")),
                "kind": _redact(item.get("kind", "")),
                "submitted_at": item.get("submitted_at", ""),
                "target_strategy_ids": _redact(item.get("target_strategy_ids", [])),
                "target_roles": _redact(item.get("target_roles", [])),
            }
            for item in session.get("interventions", [])
            if isinstance(item, dict)
        ],
        "project_title": view.project.title,
        "project_id": view.project.id,
        "session": {
            "id": session_id,
            "number": session.get("session_number"),
            "status": session.get("status"),
            "session_settings": {
                "name": (session.get("session_settings") or {}).get("name", ""),
                "brainstorm_mode": (session.get("session_settings") or {}).get(
                    "brainstorm_mode", False
                ),
            },
            "current_action": _redact(str(session.get("current_action") or "")[:300]),
            "termination_reason_code": _redact(
                str(session.get("termination_reason_code") or "")[:120]
            ),
            "reason": _redact(str(session.get("reason") or "")[:1200]),
            "message": _redact(str(session.get("message") or "")[:1200]),
        },
    }


def flush() -> None:
    """Wait for queued writes; intended for controlled shutdown and verification."""
    while True:
        with _queues_guard:
            pending = tuple(_queues.values())
        if not pending:
            return
        for work in pending:
            work.join()


atexit.register(flush)


def delete_project(project_id: str, project_file: str | Path) -> None:
    UUID(project_id)
    file_path = Path(project_file)
    root_hint = _root(file_path)
    project_dir = root_hint / project_id
    with _queues_guard:
        _closing_projects.add(str(project_dir))
    try:
        while True:
            with _queues_guard:
                pending = tuple(
                    work
                    for key, work in _queues.items()
                    if key == str(project_dir / ".short-name") or Path(key).parent == project_dir
                )
            if not pending:
                break
            for work in pending:
                work.join()
        with _lock(project_dir / ".project-read-guard"):
            _delete_project_sync(project_id, file_path, root_hint)
    finally:
        with _queues_guard:
            _closing_projects.discard(str(project_dir))


def _delete_project_sync(project_id: str, project_file: str | Path, root_hint: Path) -> None:
    UUID(project_id)
    root = root_hint / project_id
    if root.is_symlink():
        raise OSError("Session log project directory is a symbolic link")
    if root.exists():
        for child in root.iterdir():
            if child.is_symlink() or not (
                child.suffix in {".md", ".lock"}
                or child.name == "project-diagnostics.jsonl"
                and child.is_file()
                or child.name == ".short-name"
                or child.name.startswith(".short-name-")
                and child.suffix == ".tmp"
                or child.name.startswith(".session-header-")
                and child.suffix == ".tmp"
            ):
                raise OSError("Unexpected session log entry")
            child.unlink()
        root.rmdir()


def delete_session(path_value: str, project_id: str, session_id: str) -> None:
    _enqueue("delete_session", path_value, project_id, session_id, _root(Path(path_value)))


def _delete_session_sync(
    path_value: str, project_id: str, session_id: str, root_hint: Path
) -> None:
    target = _path(Path(path_value).resolve(strict=True), project_id, session_id, root_hint)
    lockfile = target.with_suffix(".lock")
    if target.is_symlink() or lockfile.is_symlink():
        raise OSError("Session log path is a symbolic link")
    with _lock(target):
        lockfile_fd = os.open(lockfile, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lockfile_fd, fcntl.LOCK_EX)
            target.unlink(missing_ok=True)
        finally:
            fcntl.flock(lockfile_fd, fcntl.LOCK_UN)
            os.close(lockfile_fd)
    for temporary in target.parent.glob(f".session-header-{session_id}-*.tmp"):
        if temporary.is_symlink() or not temporary.is_file():
            raise OSError("Session log temporary path is unsafe")
        temporary.unlink()


def log_path(path_value: str, project_id: str, session_id: str) -> Path:
    return _path(project_path(path_value).resolve(strict=True), project_id, session_id)
