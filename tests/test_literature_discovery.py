"""Offline discovery regression; candidates never become read evidence."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
from provider_replay import synthetic_transport
from research_sessions_part1 import investigation, provider_response, setup, skeptic, wait_for

from sigma import research_literature as literature
from sigma import research_sessions as sessions
from sigma.context_optimization.wire_context import decode_context
from sigma.projects import project_path
from sigma.research_context_budget import compact_dispatch_context
from sigma.rq_architecture_profiles import profiles

QUERY = "finite recurrence boundary estimates"
DOI = "10.4321/opaque-unknown"
TITLE = "Unanticipated local estimate"
DISTRACTOR = "Unrelated boundary terminology"


def _response(*items: dict[str, Any]) -> bytes:
    return json.dumps({"status": "ok", "message": {"items": items}}).encode()


def _item(doi: str, title: str) -> dict[str, Any]:
    return {"DOI": doi, "title": [title], "URL": "http://127.0.0.1/private"}


def test_metadata_projection() -> None:
    raw = _response(_item(DOI, TITLE), _item("10.4321/distractor", DISTRACTOR))
    values = literature.candidates(raw)
    assert [value["title"] for value in values] == [TITLE, DISTRACTOR]
    assert values[0]["url"] == "https://doi.org/" + DOI
    assert all(value["status"] == "metadata_only_not_read" for value in values)
    assert literature.candidates(_response()) == []
    assert literature.candidates(_response(_item("https://private.invalid", TITLE))) == []
    row = {
        "status": "finished",
        "candidates": values,
        "unusable_count": 0,
        "result_sha256": literature._digest([values, 0]),
        "response_sha256": hashlib.sha256(raw).hexdigest(),
    }
    assert literature._result(row)["status"] == "literature_metadata_only"
    values[0]["evidence_id"] = "forged-evidence"
    row["result_sha256"] = literature._digest([values, 0])
    assert literature._result(row)["reason"] == "invalid_saved_metadata"
    unusable, count = literature._parse_candidates(_response(_item("invalid", TITLE)))
    row.update(
        candidates=unusable,
        unusable_count=count,
        result_sha256=literature._digest([unusable, count]),
    )
    assert literature._result(row)["status"] == "literature_unusable_metadata"
    exact = {
        "authority": "test",
        "adapter": literature.ADAPTER,
        "query": "bound for H",
        "query_key": literature._digest(["test", "bound for H"]),
    }
    assert literature._valid_attempt(exact, "test", "bound for H")
    assert not literature._valid_attempt(exact, "test", "bound for h")
    for malformed in (
        b'{"status":"ok","status":"ok","message":{"items":[]}}',
        b"x" * (literature.MAX_BYTES + 1),
    ):
        try:
            literature.candidates(malformed)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid discovery response accepted")


def test_metadata_compaction() -> None:
    context: dict[str, Any] = {
        "context_manifest": {},
        "context_retrieval_results": [
            {
                "kind": "literature_search",
                "request_id": "request",
                "candidate_metadata": [{"abstract": "x" * 2000}],
                "status": "literature_metadata_only",
            }
        ],
        "retrieved_source_passages": [{"id": "real", "text": "required passage"}],
    }
    assert compact_dispatch_context(context, limit=512)
    assert context["retrieved_source_passages"] == [{"id": "real", "text": "required passage"}]
    result = context["context_retrieval_results"][0]
    assert result["status"] == "literature_metadata_omitted_dispatch_budget"
    assert "candidate_metadata" not in result


def test_metadata_http_request() -> None:
    payload = _response()
    endpoint = (
        "api.crossref.org",
        "api.crossref.org",
        443,
        "/works?query.bibliographic=finite",
        (2, 1, 6, "", ("192.0.2.1", 443)),
    )
    raw = MagicMock()
    secure = MagicMock()
    response = MagicMock()
    response.status = 200
    response.getheader.side_effect = lambda key, default=None: {
        "Content-Type": "application/json",
        "Content-Length": str(len(payload)),
    }.get(key, default)
    response.read1.side_effect = [payload, b""]
    tls = MagicMock()
    tls.wrap_socket.return_value.__enter__.return_value = secure
    with (
        patch.object(
            literature.research_reference_content, "_public_endpoint", return_value=endpoint
        ),
        patch.object(literature.research_robots, "require_allowed"),
        patch.object(literature.socket, "socket", return_value=raw),
        patch.object(literature.ssl, "create_default_context", return_value=tls),
        patch.object(literature.http.client, "HTTPResponse", return_value=response),
    ):
        raw.__enter__.return_value = raw
        assert literature._fetch_metadata("finite", lambda: True) == payload
        secure.sendall.assert_called_once_with(
            b"GET /works?query.bibliographic=finite HTTP/1.1\r\n"
            b"Host: api.crossref.org\r\n"
            b"Accept: application/json\r\n"
            b"Accept-Encoding: identity\r\n"
            b"User-Agent: SIGMA-LiteratureDiscovery/1.0\r\n"
            b"Connection: close\r\n\r\n"
        )
        tls.wrap_socket.assert_called_once_with(raw, server_hostname="api.crossref.org")


async def _native(path: Path, *, enabled: bool, matches: bool) -> None:
    view, first, credential, config = await setup(path)
    sessions.save_limits(
        str(path),
        {
            **sessions.NEW_DEFAULT_LIMITS,
            "research_rounds": 1,
            "turns_per_round": 1,
            "model_calls": 2,
            "maximum_input_tokens_per_session": 600_000,
            "maximum_estimated_cost_usd": 10.0,
        },
    )
    fetched: list[str] = []
    contexts: dict[str, dict[str, Any]] = {}
    original_role = sessions._portfolio_role_call_with_recovery

    async def role_boundary(
        identifier: str,
        project: str,
        strategy_id: str,
        role: str,
        cycle: int,
        semaphore: asyncio.Semaphore,
        lock: asyncio.Lock,
    ) -> bool:
        if enabled:
            os.environ[literature.AUTHORITY_ENV] = json.dumps(
                {
                    "project_id": view.project.id,
                    "session_id": identifier,
                    "project_path": str(project_path(project)),
                    "endpoint": literature.ENDPOINT,
                    "attempt_limit": 1,
                    "allow_query_disclosure": True,
                }
            )
        return await original_role(identifier, project, strategy_id, role, cycle, semaphore, lock)

    def fetch(query: str) -> bytes:
        fetched.append(query)
        return (
            _response(_item(DOI, TITLE), _item("10.4321/distractor", DISTRACTOR))
            if matches
            else _response()
        )

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        value = body["input"]
        if isinstance(value, list):
            value = value[0]["content"]
        context = decode_context(value)
        role = body["text"]["format"]["name"].removeprefix("research_")
        assert role not in contexts
        contexts[role] = context
        if role == "investigator":
            assert DOI not in json.dumps(context) and TITLE not in json.dumps(context)
            assert bool(context.get("literature_search_available")) is enabled
            output = investigation(1)
            # Intentionally attempt the hidden kind even when authority is absent.
            output["context_requests"] = [{"kind": "literature_search", "target": QUERY}]
        else:
            assert role == "skeptic"
            output = skeptic(1)
            output["context_requests"] = []
            output["next_opportunities"] = []
            output["prior_opportunity_outcome"] = None
        return httpx.Response(200, json=provider_response(output))

    profile = profiles()["combined_deterministic"]
    with (
        patch.dict(
            os.environ,
            {**profile.environment(), "SIGMA_REFERENCE_COMPILATION_ENABLED": "false"},
        ),
        synthetic_transport(credential, config, handler),
        literature.test_transport(fetch),
        patch.object(sessions, "_portfolio_role_call_with_recovery", new=role_boundary),
    ):
        os.environ.pop(literature.AUTHORITY_ENV, None)
        started = await sessions.start_session(
            str(path), first.id, str(uuid4()), view.project.id, credential["identity"]
        )
        result = await wait_for(path, started["id"], timeout_seconds=30)
        saved = sessions._read(str(path), started["id"])
        assert result["status"] != "failed", result
        assert result["calls_used"] == 2
        assert set(contexts) == {"investigator", "skeptic"}
        assert fetched == ([QUERY] if enabled else [])
        rows = [
            row
            for row in contexts["skeptic"].get("context_retrieval_results", [])
            if row["kind"] == "literature_search"
        ]
        if enabled:
            assert len(rows) == 1
            assert rows[0]["status"] == (
                "literature_metadata_only" if matches else "literature_no_match"
            )
            assert len(saved["literature_search_attempts"]) == 1
            assert saved["literature_search_attempts"][0]["status"] == "finished"
            if matches:
                assert rows[0]["candidate_metadata"][0]["doi"] == DOI
                assert rows[0]["candidate_metadata"][1]["title"] == DISTRACTOR
                for field in ("evidence_catalog", "retrieved_source_passages"):
                    assert DOI not in json.dumps(contexts["skeptic"].get(field, []))
        else:
            assert not saved.get("literature_search_attempts")
            assert all(row["status"] == "literature_search_unavailable" for row in rows)
            assert all("candidate_metadata" not in row for row in rows)


def test_native_discovery() -> None:
    with TemporaryDirectory(prefix="sigma-literature-discovery-") as directory:
        root = Path(directory)
        asyncio.run(_native(root / "matches.sigma", enabled=True, matches=True))
        asyncio.run(_native(root / "empty.sigma", enabled=True, matches=False))
        asyncio.run(_native(root / "denied.sigma", enabled=False, matches=True))


if __name__ == "__main__":
    test_metadata_projection()
    test_metadata_http_request()
    test_metadata_compaction()
    test_native_discovery()
