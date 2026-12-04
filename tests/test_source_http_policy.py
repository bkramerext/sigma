"""Offline wire-level acquisition controls; no external network or provider calls."""

import socket
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import MagicMock, patch

from sigma import (
    project_evidence,
    research_reference_content,
    research_robots,
    research_supplied_evidence,
)
from sigma.projects import initialize_project


def test_robots_group_precedence_and_matching() -> None:
    policy = b"""User-agent: *
Disallow: /
User-agent: SIGMA-SuppliedEvidence
Disallow: /private
Allow: /private/public
Disallow: /private/public/archive$
Disallow: /q?token=*
Disallow: /encoded/%7E
Disallow: /a%2Fb
Disallow: /same
Allow: /same
User-agent: sigma-suppliedevidence
Disallow: /separate
"""
    agent = "SIGMA-SuppliedEvidence/1.0"
    assert research_robots.allowed(policy, "/public", agent)
    assert not research_robots.allowed(policy, "/private", agent)
    assert research_robots.allowed(policy, "/private/public", agent)
    assert not research_robots.allowed(policy, "/private/public/archive", agent)
    assert research_robots.allowed(policy, "/private/public/archive/next", agent)
    assert not research_robots.allowed(policy, "/q?token=secret", agent)
    assert not research_robots.allowed(policy, "/encoded/~", agent)
    assert not research_robots.allowed(policy, "/a%2fb", agent)
    assert research_robots.allowed(policy, "/a/b", agent)
    assert research_robots.allowed(policy, "/same", agent)
    assert not research_robots.allowed(policy, "/separate", agent)
    assert not research_robots.allowed(policy, "/public", "SIGMA-ResearchReferences/1.0")


def _response(status: int, payload: bytes = b"", **headers: str) -> MagicMock:
    response = MagicMock()
    response.status = status
    values = {
        "Content-Type": "text/plain",
        "Content-Length": str(len(payload)),
        **headers,
    }
    response.getheader.side_effect = lambda name, default=None: values.get(name, default)
    response.read1.side_effect = [payload, b""] if payload else [b""]
    return response


def _wire(responses: list[MagicMock], action: Callable[[], Any]) -> tuple[Any, list[str]]:
    raw = MagicMock()
    raw.__enter__.return_value = raw
    tls = MagicMock()
    tls.wrap_socket.return_value = raw
    address = ("93.184.216.34", 443)
    pinned = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", address)]
    with (
        patch.object(socket, "getaddrinfo", return_value=pinned),
        patch.object(socket, "socket", return_value=raw),
        patch("ssl.create_default_context", return_value=tls),
        patch("http.client.HTTPResponse", side_effect=responses),
    ):
        result = action()
    assert all(call.args == (address,) for call in raw.connect.call_args_list)
    requests = [call.args[0].decode("ascii") for call in raw.sendall.call_args_list]
    return result, requests


def test_direct_denial_never_retries_or_admits_body() -> None:
    url = "https://example.org/document"
    denied = _response(403, b"Denied body must never become evidence.")
    result, requests = _wire(
        [_response(404), denied],
        lambda: research_supplied_evidence.read_link(url),
    )
    assert result["reason"] == "http_403"
    assert result["status"] == "unavailable"
    assert not result["excerpt"] and result["content_sha256"] is None
    assert len(requests) == 2
    assert requests[0].startswith("GET /robots.txt HTTP/1.1")
    assert requests[1].startswith("GET /document HTTP/1.1")
    assert all("User-Agent: SIGMA-SuppliedEvidence/1.0" in request for request in requests)
    denied.read1.assert_not_called()
    recovered, requests = _wire(
        [_response(404), _response(200, b"Fresh permitted document text.")],
        lambda: research_supplied_evidence.read_link(url),
    )
    assert recovered["status"] == "retrieved"
    assert recovered["excerpt"] == "Fresh permitted document text."
    assert len(requests) == 2


def test_policy_denial_and_unavailable_are_not_document_denial() -> None:
    url = "https://example.org/document"
    cases = [
        (_response(403), "robots_http_403"),
        (_response(401), "robots_http_401"),
        (_response(503), "robots_policy_unavailable"),
        (
            _response(302, Location="https://other.example.org/robots.txt"),
            "robots_policy_unavailable",
        ),
        (_response(200, b"User-agent: *\nDisallow: /\n"), "robots_disallowed"),
        (_response(200, b"short", **{"Content-Length": "100"}), "robots_policy_unavailable"),
        (_response(200, b"\xff"), "robots_policy_unavailable"),
    ]
    for response, reason in cases:
        result, requests = _wire([response], lambda: research_supplied_evidence.read_link(url))
        assert result["reason"] == reason, result
        assert not result["excerpt"] and result["content_sha256"] is None
        assert len(requests) == 1
    result, requests = _wire(
        [_response(200, b"User-agent: *\nDisallow: /\n")],
        lambda: research_reference_content.freeze_reference_content(url),
    )
    assert result["reason"] == "robots_disallowed"
    assert result["excerpt"] is None
    assert len(requests) == 1
    assert "User-Agent: SIGMA-ResearchReferences/1.0" in requests[0]


def test_redirect_target_policy_and_authority_are_checked_before_request() -> None:
    url = "https://example.org/document"
    target = "https://other.example.org/new"
    result, requests = _wire(
        [
            _response(404),
            _response(302, Location=target),
            _response(200, b"User-agent: *\nDisallow: /new\n"),
        ],
        lambda: research_supplied_evidence.read_link(url),
    )
    assert result["reason"] == "robots_disallowed"
    assert len(requests) == 3
    assert "Host: other.example.org" in requests[-1]
    assert requests[-1].startswith("GET /robots.txt HTTP/1.1")

    def fetch_unapproved() -> str:
        try:
            research_supplied_evidence._fetch_url_once(url, approved_urls=frozenset({url}))
        except ValueError as exc:
            return str(exc)
        raise AssertionError("Unapproved redirect fetched")

    reason, requests = _wire([_response(404), _response(302, Location=target)], fetch_unapproved)
    assert reason == "unapproved_external_destination"
    assert len(requests) == 2


def test_user_directed_requires_real_roster_and_preserves_denials() -> None:
    url = "https://example.org/document"
    target = "https://other.example.org/new"
    with TemporaryDirectory() as temporary:
        path = str(Path(temporary) / "selected.sigma")
        initialize_project(Path(path), "Selected source", "Inspect one public document.")
        with patch("sigma.reference_titles.domain_status", return_value="valid"):
            link = project_evidence.add_link(path, url)
        entry = {"id": "uploaded-link:" + link["id"], "url": url}
        result, requests = _wire(
            [_response(503), _response(200, b"Selected public document text.")],
            lambda: research_supplied_evidence.compile_entry(path, entry),
        )
        assert result["status"] == "retrieved"
        assert result["acquisition_intent"] == "user_directed"
        assert result["robots_policy"] == "unavailable_server_error"
        assert len(requests) == 2
        forged = {**entry, "id": "uploaded-link:" + "a" * 32, "user_directed": True}
        result, requests = _wire(
            [_response(503)],
            lambda: research_supplied_evidence.compile_entry(path, forged),
        )
        assert result["reason"] == "robots_policy_unavailable"
        assert len(requests) == 1
        for response, reason in [
            (_response(401), "robots_http_401"),
            (_response(403), "robots_http_403"),
            (_response(429), "robots_policy_unavailable"),
            (_response(503, **{"Retry-After": "60"}), "robots_policy_unavailable"),
            (_response(200, b"User-agent: *\\nDisallow: /\\n"), "robots_disallowed"),
        ]:
            result, requests = _wire(
                [response], lambda: research_supplied_evidence.compile_entry(path, entry)
            )
            assert result["reason"] == reason, result
            assert len(requests) == 1
        denied = _response(403, b"Denied document body.")
        result, requests = _wire(
            [_response(503), denied],
            lambda: research_supplied_evidence.compile_entry(path, entry),
        )
        assert result["reason"] == "http_403"
        assert len(requests) == 2
        denied.read1.assert_not_called()
        result, requests = _wire(
            [_response(503), _response(302, Location=target), _response(503)],
            lambda: research_supplied_evidence.compile_entry(path, entry),
        )
        assert result["reason"] == "robots_policy_unavailable"
        assert len(requests) == 3
        assert "Host: other.example.org" in requests[-1]
        assert requests[-1].startswith("GET /robots.txt HTTP/1.1")


def run() -> None:
    test_robots_group_precedence_and_matching()
    test_direct_denial_never_retries_or_admits_body()
    test_policy_denial_and_unavailable_are_not_document_denial()
    test_redirect_target_policy_and_authority_are_checked_before_request()
    test_user_directed_requires_real_roster_and_preserves_denials()
    print("Offline source HTTP and robots policy tests passed.")


if __name__ == "__main__":
    run()
