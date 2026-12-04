"""Bounded robots policy for the same DNS-pinned origin as a document request."""

from __future__ import annotations

import http.client
import re
import socket
import ssl
import time
from collections.abc import Callable
from urllib.parse import quote

_MAX_POLICY_BYTES = 512_000
_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_PERCENT = re.compile(r"%([0-9a-fA-F]{2})")


def _normalize(value: str) -> str:
    def escape(match: re.Match[str]) -> str:
        char = chr(int(match.group(1), 16))
        return char if char in _UNRESERVED else "%" + match.group(1).upper()

    return _PERCENT.sub(escape, quote(value, safe="/%:@!$&'()*+,;=-._~?[]"))


def _matches(pattern: str, path: str) -> bool:
    """Prefix glob with '*' and optional terminal '$', without regex backtracking."""
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    parts = pattern.split("*")
    if len(parts) == 1:
        return path == pattern if anchored else path.startswith(pattern)
    if not path.startswith(parts[0]):
        return False
    cursor = len(parts[0])
    end = len(path)
    if anchored and parts[-1]:
        if not path.endswith(parts[-1]):
            return False
        end -= len(parts[-1])
        parts = parts[:-1]
    if cursor > end:
        return False
    for part in parts[1:]:
        position = path.find(part, cursor, end)
        if position < 0:
            return False
        cursor = position + len(part)
    return True


def allowed(document: bytes, path: str, user_agent: str) -> bool:
    """Combine exact product-token groups; longest matching rule wins, Allow ties."""
    groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
    agents: list[str] = []
    rules: list[tuple[bool, str]] = []
    saw_rule = False
    for line in document.decode("utf-8-sig").splitlines():
        field, separator, value = line.split("#", 1)[0].partition(":")
        if not separator:
            continue
        field, value = field.strip().casefold(), value.strip()
        if field == "user-agent":
            if saw_rule:
                groups.append((agents, rules))
                agents, rules, saw_rule = [], [], False
            agents.append(value.casefold())
        elif field in {"allow", "disallow"} and agents:
            saw_rule = True
            if value and value.startswith("/"):
                rules.append((field == "allow", _normalize(value)))
    if agents:
        groups.append((agents, rules))
    token = user_agent.split("/", 1)[0].casefold()
    exact = [rules for agents, rules in groups if token in agents]
    selected = exact or [rules for agents, rules in groups if "*" in agents]
    target = _normalize(path)
    best = (-1, True)
    for rules in selected:
        for permit, pattern in rules:
            if _matches(pattern, target):
                # Percent-encoded octets count once; exclude metacharacters.
                literal = pattern.removesuffix("$").replace("*", "")
                length = len(_PERCENT.sub("x", literal))
                best = max(best, (length, permit))
    return best[1]


def _recognizable_policy(document: bytes) -> bool:
    """Reject obvious non-policy bodies, not valid empty or comments-only files."""
    recognized = False
    nonempty = False
    for line in document.decode("utf-8-sig").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        nonempty = True
        field, separator, value = line.partition(":")
        field, value = field.strip().casefold(), value.strip()
        if field == "user-agent":
            if not separator or not re.fullmatch(r"[A-Za-z_-]+|\*", value):
                return False
            recognized = True
        elif field in {"allow", "disallow"}:
            if not separator or (value and not value.startswith("/")):
                return False
        elif field == "sitemap" and separator and value.startswith(("https://", "http://")):
            recognized = True
    return recognized or not nonempty


def _remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("robots_policy_deadline")
    return seconds


def _check_policy(
    endpoint: tuple[str, str, int, str, tuple],
    *,
    use_tls: bool,
    deadline: float,
    user_agent: str,
    authority_check: Callable[[], bool] | None = None,
    user_directed: bool = False,
) -> str:
    """Read only same-origin policy metadata using the already validated address.

    No proxy, policy redirect, credential, retry or document-body fallback.
    Missing policy (404/410) permits ordinary retrieval. The policy body is
    never source evidence. The user-directed mode is for one trusted URL only.
    """
    host, host_header, _, path, address_info = endpoint
    family, socktype, proto, _, address = address_info
    request = (
        f"GET /robots.txt HTTP/1.1\r\nHost: {host_header}\r\n"
        "Accept: text/plain\r\nAccept-Encoding: identity\r\n"
        f"User-Agent: {user_agent}\r\nConnection: close\r\n\r\n"
    ).encode("ascii")
    try:
        if authority_check is not None and not authority_check():
            raise ValueError("external_authority_revoked")
        with socket.socket(family, socktype, proto) as raw:
            raw.settimeout(_remaining(deadline))
            raw.connect(address)
            raw.settimeout(_remaining(deadline))
            connection = (
                ssl.create_default_context().wrap_socket(raw, server_hostname=host)
                if use_tls
                else raw
            )
            with connection as secure:
                secure.settimeout(_remaining(deadline))
                if authority_check is not None and not authority_check():
                    raise ValueError("external_authority_revoked")
                secure.sendall(request)
                response = http.client.HTTPResponse(secure)
                response.begin()
                status = response.status
                if status in {404, 410}:
                    return "absent"
                if (
                    user_directed
                    and status in {500, 502, 503, 504}
                    and response.getheader("Retry-After") is None
                ):
                    # A single explicitly selected document is not autonomous crawling.
                    # Do not interpret inaccessible metadata as access authorization.
                    return "unavailable_server_error"
                if status in {401, 403}:
                    raise ValueError(f"robots_http_{status}")
                if status != 200:
                    raise ValueError("robots_policy_unavailable")
                media = (response.getheader("Content-Type") or "").split(";")[0].strip().lower()
                if (
                    media != "text/plain"
                    or response.getheader("Content-Encoding", "identity").lower() != "identity"
                ):
                    raise ValueError("robots_policy_unavailable")
                declared = response.getheader("Content-Length")
                if declared is not None and not 0 <= int(declared) <= _MAX_POLICY_BYTES:
                    raise ValueError("robots_policy_unavailable")
                payload = bytearray()
                while len(payload) <= _MAX_POLICY_BYTES:
                    secure.settimeout(_remaining(deadline))
                    chunk = response.read1(min(16_384, _MAX_POLICY_BYTES + 1 - len(payload)))
                    if not chunk:
                        break
                    payload.extend(chunk)
                if len(payload) > _MAX_POLICY_BYTES or (
                    declared is not None and len(payload) != int(declared)
                ):
                    raise ValueError("robots_policy_unavailable")
                if not allowed(bytes(payload), path, user_agent):
                    raise ValueError("robots_disallowed")
                if not _recognizable_policy(bytes(payload)):
                    raise ValueError("robots_policy_unavailable")
                return "allowed"
    except (OSError, ValueError, http.client.HTTPException) as exc:
        if str(exc) in {
            "external_authority_revoked",
            "robots_http_401",
            "robots_http_403",
            "robots_disallowed",
            "robots_policy_unavailable",
        }:
            raise
        raise ValueError("robots_policy_unavailable") from exc


def require_allowed(
    endpoint: tuple[str, str, int, str, tuple],
    *,
    use_tls: bool,
    deadline: float,
    user_agent: str,
    authority_check: Callable[[], bool] | None = None,
) -> None:
    """Strict crawler policy, including redirects and optional discovery."""
    _check_policy(
        endpoint,
        use_tls=use_tls,
        deadline=deadline,
        user_agent=user_agent,
        authority_check=authority_check,
    )


def check_user_directed(
    endpoint: tuple[str, str, int, str, tuple],
    *,
    use_tls: bool,
    deadline: float,
    user_agent: str,
    authority_check: Callable[[], bool] | None = None,
) -> str:
    """Check one trusted user-selected document, not an origin-wide crawl grant.

    Only a definite transient policy HTTP server error without Retry-After
    can fall back to ordinary document retrieval. Explicit denial, obvious
    non-policy bodies, network/TLS failures and policy redirects fail closed.
    RFC 9309 section 2.3.1.4 still governs autonomous crawlers.
    """
    return _check_policy(
        endpoint,
        use_tls=use_tls,
        deadline=deadline,
        user_agent=user_agent,
        authority_check=authority_check,
        user_directed=True,
    )
