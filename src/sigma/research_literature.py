"""Bounded, separately authorized scholarly discovery; metadata is never evidence."""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import json
import os
import re
import socket
import ssl
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import urlencode

from sigma import research_reference_content, research_robots, research_supplied_evidence
from sigma.projects import ProjectError, inspect_project, project_path, project_write_lock

ENDPOINT = "https://api.crossref.org/works"
ADAPTER = "crossref-metadata-v1"
AUTHORITY_ENV = "SIGMA_LITERATURE_SEARCH_AUTHORITY"
MAX_ATTEMPTS = 4
MAX_REQUESTS = 32
MAX_CANDIDATES = 3
MAX_BYTES = 256_000
MAX_SECONDS = 10
_USER_AGENT = "SIGMA-LiteratureDiscovery/1.0"
_TEST_TRANSPORT: ContextVar[Callable[[str], bytes] | None] = ContextVar(
    "offline_literature_test_transport", default=None
)


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_field")
        result[key] = value
    return result


@contextmanager
def test_transport(transport: Callable[[str], bytes]) -> Iterator[None]:
    """Only an offline test harness can install a metadata transport."""
    if not research_supplied_evidence._OFFLINE_ACQUISITION.get() or not callable(transport):
        raise ValueError("offline_literature_transport_requires_offline_scope")
    token = _TEST_TRANSPORT.set(transport)
    try:
        yield
    finally:
        _TEST_TRANSPORT.reset(token)


def authority(path: str, session_id: str, record: dict[str, Any]) -> tuple[str, int] | None:
    """Explicit server scope for query disclosure, independent of read authority."""
    if "matched_arm_admission" in record or record.get("research_context_version") != 3:
        return None
    if research_supplied_evidence._OFFLINE_ACQUISITION.get() and _TEST_TRANSPORT.get() is None:
        return None
    raw = os.environ.get(AUTHORITY_ENV, "")
    if not raw or len(raw) > 4096:
        return None
    try:
        policy = json.loads(raw, object_pairs_hook=_unique_fields)
        if (
            not isinstance(policy, dict)
            or set(policy)
            != {
                "project_id",
                "session_id",
                "project_path",
                "endpoint",
                "attempt_limit",
                "allow_query_disclosure",
            }
            or policy["endpoint"] != ENDPOINT
            or policy["allow_query_disclosure"] is not True
            or type(policy["attempt_limit"]) is not int
            or not 1 <= policy["attempt_limit"] <= MAX_ATTEMPTS
            or policy["session_id"] != session_id
            or record.get("id") != session_id
            or policy["project_id"] != record.get("project_id")
            or policy["project_path"] != record.get("project_path")
            or policy["project_path"] != str(project_path(path))
            or inspect_project(path).project.id != policy["project_id"]
        ):
            return None
    except (ValueError, OSError, ProjectError, TypeError):
        return None
    return _digest([ADAPTER, policy]), policy["attempt_limit"]


def _query(value: Any) -> str | None:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 256
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
        or not value.strip()
        or len(value.encode("utf-8", errors="replace")) > 1024
        or any(0xD800 <= ord(char) <= 0xDFFF for char in value)
    ):
        return None
    return " ".join(value.split())


def _fetch_metadata(query: str, allowed: Callable[[], bool]) -> bytes:
    """Fixed HTTPS endpoint, DNS-pinned TLS, robots, no redirect or compression."""
    url = (
        ENDPOINT
        + "?"
        + urlencode(
            {
                "query.bibliographic": query,
                "rows": MAX_CANDIDATES,
                "select": "DOI,title,author,issued,container-title,abstract",
            }
        )
    )
    deadline = time.monotonic() + MAX_SECONDS
    if not allowed():
        raise ValueError("search_authority_revoked")
    endpoint = research_reference_content._public_endpoint(url)
    host, host_header, _, path, address_info = endpoint
    family, socktype, proto, _, address = address_info
    research_robots.require_allowed(
        endpoint,
        use_tls=True,
        deadline=deadline,
        user_agent=_USER_AGENT,
        authority_check=allowed,
    )
    request = (
        f"GET {path} HTTP/1.1\r\nHost: {host_header}\r\n"
        f"Accept: application/json\r\nAccept-Encoding: identity\r\nUser-Agent: {_USER_AGENT}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")

    def timeout(connection: socket.socket) -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("search_deadline")
        connection.settimeout(remaining)

    if not allowed():
        raise ValueError("search_authority_revoked")
    with socket.socket(family, socktype, proto) as raw:
        timeout(raw)
        raw.connect(address)
        timeout(raw)
        with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as secure:
            timeout(secure)
            if not allowed():
                raise ValueError("search_authority_revoked")
            secure.sendall(request)
            response = http.client.HTTPResponse(secure)
            response.begin()
            if response.status != 200:
                raise ValueError("search_http_failure")
            if (
                response.getheader("Content-Encoding", "identity").lower() != "identity"
                or (response.getheader("Content-Type") or "").split(";")[0].strip().lower()
                != "application/json"
            ):
                raise ValueError("search_invalid_media")
            declared = response.getheader("Content-Length")
            if declared is not None and not 0 <= int(declared) <= MAX_BYTES:
                raise ValueError("search_response_too_large")
            payload = bytearray()
            while len(payload) <= MAX_BYTES:
                timeout(secure)
                chunk = response.read1(min(16384, MAX_BYTES + 1 - len(payload)))
                if not chunk:
                    break
                payload.extend(chunk)
            if len(payload) > MAX_BYTES or (declared is not None and len(payload) != int(declared)):
                raise ValueError("search_invalid_length")
            return bytes(payload)


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.encode("utf-8", errors="replace").decode().split())[:limit]


def _first_text(value: Any, limit: int) -> str:
    return _text(value[0], limit) if isinstance(value, list) and value else ""


def _parse_candidates(raw: bytes) -> tuple[list[dict[str, Any]], int]:
    """Normalize only bounded bibliographic metadata; never follow returned URLs."""
    if not isinstance(raw, bytes) or len(raw) > MAX_BYTES:
        raise ValueError("search_response_too_large")
    try:
        body = json.loads(raw, object_pairs_hook=_unique_fields)
        items = body["message"]["items"]
        if body.get("status") != "ok" or not isinstance(items, list) or len(items) > MAX_CANDIDATES:
            raise ValueError("invalid_search_response")
    except (KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise ValueError("invalid_search_response") from exc
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise TypeError("invalid_search_item")
        doi = item.get("DOI")
        title = _first_text(item.get("title"), 240)
        # Canonical DOI URL constructed by the server; arbitrary returned
        # publisher links, redirects and private URLs are never accepted here.
        if (
            not isinstance(doi, str)
            or not re.fullmatch(r"10\.\d{4,9}/[A-Za-z0-9._;()/+-]{1,160}", doi)
            or not title
            or doi.casefold() in seen
        ):
            continue
        doi = doi.casefold()
        seen.add(doi)
        authors = item.get("author")
        names = []
        if isinstance(authors, list):
            for author in authors[:6]:
                if isinstance(author, dict):
                    name = _text(
                        _text(author.get("given"), 50) + " " + _text(author.get("family"), 80),
                        100,
                    )
                    if name:
                        names.append(name)
        issued = item.get("issued")
        dates = issued.get("date-parts") if isinstance(issued, dict) else None
        year = None
        if isinstance(dates, list) and dates and isinstance(dates[0], list) and dates[0]:
            value = dates[0][0]
            if type(value) is int and 1000 <= value <= 2100:
                year = value
        result.append(
            {
                "candidate_id": "literature:" + _digest([ADAPTER, doi]),
                "origin": ADAPTER,
                "status": "metadata_only_not_read",
                "title": title,
                "authors": names,
                "year": year,
                "venue": _first_text(item.get("container-title"), 160),
                "doi": doi,
                "url": "https://doi.org/" + doi,
                "abstract": _text(item.get("abstract"), 400),
            }
        )
    return result, len(items) - len(result)


def candidates(raw: bytes) -> list[dict[str, Any]]:
    return _parse_candidates(raw)[0]


def _valid_attempt(row: Any, binding: str, query: str) -> bool:
    normalized = _query(row.get("query")) if isinstance(row, dict) else None
    return (
        isinstance(row, dict)
        and row.get("authority") == binding
        and row.get("adapter") == ADAPTER
        and row.get("query_key") == _digest([binding, query])
        and normalized is not None
        and normalized == query
    )


def _valid_candidate(value: Any) -> bool:
    if not isinstance(value, dict) or set(value) != {
        "candidate_id",
        "origin",
        "status",
        "title",
        "authors",
        "year",
        "venue",
        "doi",
        "url",
        "abstract",
    }:
        return False
    doi = value["doi"]
    authors = value["authors"]
    year = value["year"]
    return (
        value["status"] == "metadata_only_not_read"
        and value["origin"] == ADAPTER
        and isinstance(doi, str)
        and re.fullmatch(r"10\.\d{4,9}/[a-z0-9._;()/+-]{1,160}", doi) is not None
        and value["url"] == "https://doi.org/" + doi
        and value["candidate_id"] == "literature:" + _digest([ADAPTER, doi])
        and isinstance(value["title"], str)
        and bool(value["title"])
        and len(value["title"]) <= 240
        and isinstance(authors, list)
        and len(authors) <= 6
        and all(isinstance(name, str) and 0 < len(name) <= 100 for name in authors)
        and (year is None or (type(year) is int and 1000 <= year <= 2100))
        and isinstance(value["venue"], str)
        and len(value["venue"]) <= 160
        and isinstance(value["abstract"], str)
        and len(value["abstract"]) <= 400
    )


def _result(row: dict[str, Any]) -> dict[str, Any]:
    status = row.get("status")
    if status == "reserved":
        return {"status": "literature_search_uncertain"}
    if status != "finished":
        return {"status": "literature_search_unavailable", "reason": status}
    values = row.get("candidates")
    omitted = row.get("unusable_count")
    if (
        not isinstance(values, list)
        or len(values) > MAX_CANDIDATES
        or not all(_valid_candidate(value) for value in values)
        or len({value["doi"] for value in values}) != len(values)
        or type(omitted) is not int
        or not 0 <= omitted <= MAX_CANDIDATES - len(values)
        or row.get("result_sha256") != _digest([values, omitted])
        or len(json.dumps(values, ensure_ascii=True).encode()) > 12_000
        or not isinstance(row.get("response_sha256"), str)
        or re.fullmatch(r"[0-9a-f]{64}", row["response_sha256"]) is None
    ):
        return {"status": "literature_search_unavailable", "reason": "invalid_saved_metadata"}
    if omitted:
        status = "literature_partial_metadata" if values else "literature_unusable_metadata"
    else:
        status = "literature_metadata_only" if values else "literature_no_match"
    return {
        "status": status,
        "candidate_metadata": values,
        "unusable_count": omitted,
        "metadata_sha256": row["result_sha256"],
    }


def delivery(record: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    """Return only a metadata packet bound to a durable accepted request."""
    scope = authority(record.get("project_path", ""), record.get("id", ""), record)
    if scope is None:
        return {"status": "literature_search_unavailable", "reason": "search_authority_unavailable"}
    query = _query(request.get("target"))
    if query is None:
        return {"status": "literature_search_unavailable", "reason": "invalid_query"}
    binding, _ = scope
    saved = next(
        (
            row
            for row in record.get("literature_search_requests", [])
            if isinstance(row, dict)
            and row.get("request_id") == request.get("request_id")
            and row.get("strategy_id") == record.get("strategy_id")
            and row.get("destination_role") == request.get("destination_role")
            and row.get("destination_cycle") == request.get("destination_cycle")
            and row.get("authority") == binding
            and row.get("target") == request.get("target")
        ),
        None,
    )
    if saved is None:
        return {"status": "literature_search_unavailable", "reason": "no_saved_request"}
    if saved.get("reason"):
        return {"status": "literature_search_unavailable", "reason": saved["reason"]}
    matching = [
        row
        for row in record.get("literature_search_attempts", [])
        if _valid_attempt(row, binding, query)
    ]
    if not matching:
        return {"status": "literature_search_unavailable", "reason": "no_saved_attempt"}
    if len(matching) != 1 or saved.get("query_key") != matching[0]["query_key"]:
        return {"status": "literature_search_unavailable", "reason": "ambiguous_saved_attempt"}
    return _result(matching[0])


async def service(
    path: str,
    session_id: str,
    strategy_id: str,
    role: str,
    cycle: int,
    state_lock: asyncio.Lock,
    *,
    port: research_supplied_evidence.EvidenceIOPort,
) -> None:
    """Reserve before I/O; no state or project lock across transport."""
    resolve = port.resolve_requests
    if resolve is None:
        return

    def slot(record: dict[str, Any]) -> dict[str, Any] | None:
        return research_supplied_evidence._optional_role_slot(record, strategy_id, role, cycle)

    async with state_lock:
        initial = port.read(path, session_id)
        branch = slot(initial)
        if branch is None:
            return
        requests = resolve(branch, role, cycle)[:4]
    for request in requests:
        if request.get("kind") != "literature_search":
            continue
        query = _query(request.get("target"))
        if query is None:
            continue
        attempt: dict[str, Any] | None = None
        async with state_lock:
            with project_write_lock(path):
                current = port.read(path, session_id)
                branch = slot(current)
                if branch is None or request not in resolve(branch, role, cycle)[:4]:
                    return
                scope = authority(path, session_id, current)
                binding = scope[0] if scope else None
                receipts = current.setdefault("literature_search_requests", [])
                attempts = current.setdefault("literature_search_attempts", [])
                if not isinstance(receipts, list) or not isinstance(attempts, list):
                    return
                receipt = {**request, "strategy_id": strategy_id, "authority": binding}
                if any(
                    isinstance(saved, dict)
                    and all(saved.get(key) == value for key, value in receipt.items())
                    for saved in receipts
                ):
                    continue
                if len(receipts) >= MAX_REQUESTS:
                    continue
                matches = [
                    row
                    for row in attempts
                    if binding is not None and _valid_attempt(row, binding, query)
                ]
                previous = matches[0] if matches else None
                receipt["query_key"] = _digest([binding, query])
                if scope is None:
                    receipt["reason"] = "search_authority_unavailable"
                elif len(matches) > 1:
                    receipt["reason"] = "ambiguous_saved_attempt"
                elif previous is None and len(attempts) >= scope[1]:
                    receipt["reason"] = "search_budget_exhausted"
                receipts.append(receipt)
                reserved = scope is not None and previous is None and "reason" not in receipt
                if reserved:
                    attempt = {
                        "adapter": ADAPTER,
                        "authority": binding,
                        "query": query,
                        "query_key": _digest([binding, query]),
                        "request_id": request["request_id"],
                        "strategy_id": strategy_id,
                        "destination_role": role,
                        "destination_cycle": cycle,
                        "status": "reserved",
                    }
                    attempts.append(attempt)
                port.save(path, current)
        if attempt is None:
            continue

        def still_authorized(
            expected_scope: tuple[str, int] | None = scope,
            expected_request: dict[str, Any] = request,
        ) -> bool:
            try:
                latest = port.read(path, session_id)
                branch = slot(latest)
                return (
                    branch is not None
                    and authority(path, session_id, latest) == expected_scope
                    and expected_request in resolve(branch, role, cycle)[:4]
                )
            except (ValueError, OSError, ProjectError):
                return False

        outcome: dict[str, Any]
        try:
            if not still_authorized():
                raise ValueError("search_authority_revoked")
            offline = research_supplied_evidence._OFFLINE_ACQUISITION.get()
            transport = _TEST_TRANSPORT.get()
            if offline:
                if transport is None:
                    raise ValueError("offline_search_unavailable")
                raw = await asyncio.to_thread(transport, query)
            else:
                raw = await asyncio.to_thread(_fetch_metadata, query, still_authorized)
            values, omitted = _parse_candidates(raw)
            outcome = {
                "status": "finished",
                "candidates": values,
                "unusable_count": omitted,
                "result_sha256": _digest([values, omitted]),
                "response_sha256": hashlib.sha256(raw).hexdigest(),
            }
        except (ValueError, TypeError, OSError, http.client.HTTPException, RecursionError):
            outcome = {"status": "search_failed"}
        # Cancellation leaves the durable reservation uncertain, never replayed.
        async with state_lock:
            with project_write_lock(path):
                current = port.read(path, session_id)
                rows = current.get("literature_search_attempts", [])
                saved = next((row for row in rows if row == attempt), None)
                if saved is None:
                    continue
                if not still_authorized():
                    outcome = {"status": "search_authority_revoked"}
                saved.update(outcome)
                port.save(path, current)
