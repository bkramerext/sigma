"""Offline wire-level acquisition controls; no external network or provider calls."""

import socket
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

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


def _response(
    status: int,
    payload: bytes = b"",
    *,
    retry_after: str | None = None,
    media: str = "text/plain",
    **headers: str,
) -> MagicMock:
    response = MagicMock()
    response.status = status
    values = {
        "Content-Type": media,
        "Content-Length": str(len(payload)),
        **headers,
    }
    if retry_after is not None:
        values["Retry-After"] = retry_after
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
        (_response(302), "robots_redirect_invalid"),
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
        # Scope reset: the same URL as an ordinary/agent request remains strict.
        strict, requests = _wire(
            [_response(503)], lambda: research_supplied_evidence.read_link(url)
        )
        assert strict["reason"] == "robots_policy_unavailable"
        assert len(requests) == 1
        for response, reason in [
            (_response(200, b"Service temporarily unavailable"), "robots_policy_unavailable"),
            (_response(200, b"User-agent: *\\nDisallow: /"), "robots_policy_unavailable"),
            (_response(200, b"short", **{"Content-Length": "100"}), "robots_policy_unavailable"),
            (_response(401), "robots_http_401"),
            (_response(403), "robots_http_403"),
            (_response(429), "robots_policy_unavailable"),
            (_response(503, retry_after="60"), "robots_policy_unavailable"),
            (_response(200, b"User-agent: *\nDisallow: /\n"), "robots_disallowed"),
        ]:
            result, requests = _wire(
                [response], lambda: research_supplied_evidence.compile_entry(path, entry)
            )
            assert result["reason"] == reason, result
            assert len(requests) == 1
        mismatched, requests = _wire(
            [_response(503)],
            lambda: research_supplied_evidence.compile_entry(path, {**entry, "url": target}),
        )
        assert mismatched["reason"] == "robots_policy_unavailable"
        assert len(requests) == 1
        project_evidence.set_enabled(path, link["id"], False)
        for unavailable in (
            entry,
            {**entry, "acquisition_intent": "user_directed", "robots_policy": "allowed"},
        ):
            result, requests = _wire(
                [_response(503)],
                lambda unavailable=unavailable: research_supplied_evidence.compile_entry(
                    path, unavailable
                ),
            )
            assert result["reason"] == "robots_policy_unavailable"
            assert "acquisition_intent" not in result
            assert len(requests) == 1
        project_evidence.set_enabled(path, link["id"], True)
        revoked = _response(503)
        revoked.begin.side_effect = lambda: project_evidence.set_enabled(path, link["id"], False)
        result, requests = _wire(
            [revoked], lambda: research_supplied_evidence.compile_entry(path, entry)
        )
        assert result["reason"] == "external_authority_revoked"
        assert len(requests) == 1
        project_evidence.set_enabled(path, link["id"], True)
        for policy in (b"", b"# no rules for this origin"):
            permitted, requests = _wire(
                [_response(200, policy), _response(200, b"Permitted public document text.")],
                lambda: research_supplied_evidence.compile_entry(path, entry),
            )
            assert permitted["status"] == "retrieved"
            assert permitted["robots_policy"] == "allowed"
            assert len(requests) == 2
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


def test_selected_source_provenance_round_trip() -> None:
    from sigma.api import EvidenceLinkRequest, project_evidence_add_link

    sm = research_supplied_evidence
    url = "https://example.org/selected.txt"
    imported_url = "https://example.org/imported.txt"
    with TemporaryDirectory() as temporary:
        path = str(Path(temporary) / "receipts.sigma")
        initialize_project(Path(path), "Receipts", "Preserve source acquisition history.")
        with patch("sigma.reference_titles.domain_status", return_value="valid"):
            link = project_evidence.add_link(path, url)
        entry = {"id": "uploaded-link:" + link["id"], "url": url}
        session = str(uuid4())
        first, requests = _wire(
            [_response(503), _response(200, b"Selected public document text.")],
            lambda: sm.compile_entry(path, entry, session),
        )
        assert first["status"] == "retrieved"
        assert first["robots_policy"] == "unavailable_server_error"
        assert first["retrieved_at"]
        assert len(requests) == 2
        with patch.object(sm, "_fetch_url") as fetch:
            assert sm.compile_entry(path, entry, session) == first
            fetch.assert_not_called()
        descriptor = sm.source_descriptor(path, entry)
        key = sm.source_version_key(descriptor)
        versioned, requests = _wire(
            [_response(503), _response(200, b"Versioned public document text.")],
            lambda: sm.compile_entry(path, descriptor, session, version_key=key),
        )
        assert versioned["status"] == "retrieved"
        assert versioned["acquisition_intent"] == "user_directed"
        assert versioned["robots_policy"] == "unavailable_server_error"
        assert versioned["retrieved_at"]
        assert sm.verify_compiled_source(path, session, descriptor, versioned)
        assert len(requests) == 2
        with patch.object(sm, "_fetch_url") as fetch:
            assert sm.compile_entry(path, descriptor, session, version_key=key) == versioned
            fetch.assert_not_called()
        principal = SimpleNamespace(email="member@example.org", role="member")
        with (
            patch("sigma.cloud_auth.current_principal", return_value=principal),
            patch("sigma.reference_titles.domain_status", return_value="valid"),
        ):
            imported, requests = _wire(
                [_response(503), _response(200, b"Imported public document text.")],
                lambda: project_evidence_add_link(
                    EvidenceLinkRequest(path=path, url=imported_url, validate_content=True)
                ),
            )
        assert imported["status"] == "imported"
        assert len(requests) == 2
        imported_entry = {
            "id": "uploaded-link:" + imported["entry"]["id"],
            "url": imported_url,
        }
        with patch.object(sm, "_fetch_url") as fetch:
            restored = sm.compile_entry(path, imported_entry, str(uuid4()))
            fetch.assert_not_called()
        assert restored["status"] == "retrieved"
        assert restored["acquisition_intent"] == "user_directed"
        assert restored["robots_policy"] == "unavailable_server_error"
        assert restored["retrieved_at"]


def test_policy_redirects_keep_original_document_scope() -> None:
    url = "https://www.fmprc.gov.cn/nanhai/eng/fyrbt_1/202407/t20240730_11463281.htm"
    destination = "https://www.mfa.gov.cn/web/system/index_17321.shtml"
    with TemporaryDirectory() as temporary:
        path = str(Path(temporary) / "redirect.sigma")
        initialize_project(Path(path), "Redirect policy", "Inspect selected public source.")
        with patch("sigma.reference_titles.domain_status", return_value="valid"):
            link = project_evidence.add_link(path, url)
        entry = {"id": "uploaded-link:" + link["id"], "url": url}

        def selected() -> dict:
            return research_supplied_evidence.compile_entry(path, entry)

        # Reproduce the actual observed 302 status and Location. The final
        # HTML response here is a synthetic negative control, not a live claim.
        def redirect() -> MagicMock:
            return _response(302, media="text/html", Location=destination)

        for action in (selected, lambda: research_supplied_evidence.read_link(url)):
            nonpolicy = _response(200, b"<html>Not policy</html>", media="text/html")
            result, requests = _wire([redirect(), nonpolicy], action)
            assert result["reason"] == "robots_redirect_nonpolicy"
            assert len(requests) == 2
            assert requests[0].startswith("GET /robots.txt HTTP/1.1")
            assert requests[1].startswith("GET /web/system/index_17321.shtml HTTP/1.1")
            assert "Host: www.mfa.gov.cn" in requests[1]
            nonpolicy.read1.assert_not_called()
            assert not result.get("excerpt")
            result, requests = _wire(
                [redirect(), _response(200, b"User-agent: *\nDisallow: /nanhai/\n")],
                action,
            )
            assert result["reason"] == "robots_disallowed"
            assert len(requests) == 2
            result, requests = _wire([redirect(), _response(403)], action)
            assert result["reason"] == "robots_http_403"
            assert len(requests) == 2
            result, requests = _wire([redirect(), _response(503)], action)
            assert result["reason"] == "robots_redirect_http_503"
            assert len(requests) == 2
            result, requests = _wire(
                [
                    redirect(),
                    _response(200, b"User-agent: *\nDisallow: /web/system/\n"),
                    _response(200, b"Public source permitted by the original path policy."),
                ],
                action,
            )
            assert result["status"] == "retrieved"
            assert len(requests) == 3
            assert "Host: www.fmprc.gov.cn" in requests[-1]
            assert requests[-1].startswith("GET /nanhai/")
            assert all("User-Agent: SIGMA-SuppliedEvidence/1.0" in req for req in requests)


def test_policy_redirect_bounds_and_unsafe_destinations() -> None:
    url = "https://example.org/document"

    def fetch() -> dict:
        return research_supplied_evidence.read_link(url)

    result, requests = _wire([_response(302, Location="/robots.txt")], fetch)
    assert result["reason"] == "robots_redirect_loop"
    assert len(requests) == 1
    result, requests = _wire(
        [_response(302, Location=f"/policy-{index}") for index in range(6)],
        fetch,
    )
    assert result["reason"] == "robots_redirect_limit"
    assert len(requests) == 6
    result, requests = _wire(
        [
            *[_response(302, Location=f"/policy-{index}") for index in range(5)],
            _response(200, b"User-agent: *\nAllow: /\n"),
            _response(200, b"Public document after five policy redirects."),
        ],
        fetch,
    )
    assert result["status"] == "retrieved"
    assert len(requests) == 7
    for target in ("http://example.org/policy", "https://user@example.org/policy"):
        result, requests = _wire([_response(302, Location=target)], fetch)
        assert result["reason"] == "robots_redirect_unsafe"
        assert len(requests) == 1
    result, requests = _wire([_response(302, retry_after="30", Location="/policy")], fetch)
    assert result["reason"] == "robots_redirect_retry_after"
    assert len(requests) == 1

    # A fresh DNS lookup for the redirect must reject private or mixed results.
    original = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
    raw = MagicMock()
    raw.__enter__.return_value = raw
    tls = MagicMock()
    tls.wrap_socket.return_value = raw
    with (
        patch.object(socket, "getaddrinfo", side_effect=[original, private]),
        patch.object(socket, "socket", return_value=raw),
        patch("ssl.create_default_context", return_value=tls),
        patch(
            "http.client.HTTPResponse",
            return_value=_response(302, Location="https://other.example.org/policy"),
        ),
    ):
        result = fetch()
    assert result["reason"] == "robots_redirect_unsafe"
    assert raw.connect.call_count == 1
    assert raw.sendall.call_count == 1

    # The original deadline, not a new budget per policy hop, is enforced.
    with patch.object(research_robots.time, "monotonic", return_value=10.0):
        endpoint = ("example.org", "example.org", 443, "/document", original[0])
        try:
            research_robots.require_allowed(
                endpoint,
                use_tls=True,
                deadline=9.0,
                user_agent="SIGMA-SuppliedEvidence/1.0",
            )
        except ValueError as exc:
            assert str(exc) == "robots_policy_deadline"
        else:
            raise AssertionError("Expired robots deadline permitted a request")


def run() -> None:
    test_robots_group_precedence_and_matching()
    test_direct_denial_never_retries_or_admits_body()
    test_policy_denial_and_unavailable_are_not_document_denial()
    test_redirect_target_policy_and_authority_are_checked_before_request()
    test_user_directed_requires_real_roster_and_preserves_denials()
    test_selected_source_provenance_round_trip()
    test_policy_redirects_keep_original_document_scope()
    test_policy_redirect_bounds_and_unsafe_destinations()
    print("Offline source HTTP and robots policy tests passed.")


if __name__ == "__main__":
    run()
