"""Bounded robots policy for a DNS-pinned document origin and policy redirects."""

from __future__ import annotations

import http.client
import re
import socket
import ssl
import time
from collections.abc import Callable
from urllib.parse import quote, urldefrag, urljoin, urlsplit

_MAX_POLICY_BYTES = 512_000
_MAX_POLICY_REDIRECTS = 5
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_PolicyEndpoint = tuple[str, str, int, str, tuple]
_PolicyResolver = Callable[[str], _PolicyEndpoint]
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
    endpoint: _PolicyEndpoint,
    *,
    use_tls: bool,
    deadline: float,
    user_agent: str,
    authority_check: Callable[[], bool] | None = None,
    user_directed: bool = False,
    resolve_redirect: _PolicyResolver | None = None,
) -> str:
    """Read policy metadata, interpreting redirected rules for the original path.

    RFC 9309 §2.3.1.2 allows policy redirects across authorities. Each redirect
    requires a newly validated public endpoint, and shares the original deadline.
    No credentials, proxy, downgrade, document authority or unbounded retry.
    A redirected non-policy body never grants permission to fetch a document.
    """
    host, host_header, _, original_path, address_info = endpoint
    current = f"{'https' if use_tls else 'http'}://{host}/robots.txt"
    request_path = "/robots.txt"
    visited = {current}
    try:
        for hop in range(_MAX_POLICY_REDIRECTS + 1):
            _remaining(deadline)
            location = None
            if authority_check is not None and not authority_check():
                raise ValueError("external_authority_revoked")
            family, socktype, proto, _, address = address_info
            request = (
                f"GET {request_path} HTTP/1.1\r\nHost: {host_header}\r\n"
                "Accept: text/plain\r\nAccept-Encoding: identity\r\n"
                f"User-Agent: {user_agent}\r\nConnection: close\r\n\r\n"
            ).encode("ascii")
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
                    if status in _REDIRECT_STATUSES:
                        location = response.getheader("Location")
                        if not location or resolve_redirect is None:
                            raise ValueError("robots_redirect_invalid")
                        if hop == _MAX_POLICY_REDIRECTS:
                            raise ValueError("robots_redirect_limit")
                        if response.getheader("Retry-After") is not None:
                            raise ValueError("robots_redirect_retry_after")
                    elif status in {401, 403}:
                        raise ValueError(f"robots_http_{status}")
                    elif status in {404, 410} and hop == 0:
                        return "absent"
                    elif (
                        user_directed
                        and hop == 0
                        and status in {500, 502, 503, 504}
                        and response.getheader("Retry-After") is None
                    ):
                        return "unavailable_server_error"
                    elif status != 200:
                        reason = (
                            f"robots_redirect_http_{status}" if hop else "robots_policy_unavailable"
                        )
                        raise ValueError(reason)
                    else:
                        media = (response.getheader("Content-Type") or "").split(";")[0]
                        if (
                            media.strip().lower() != "text/plain"
                            or response.getheader("Content-Encoding", "identity").lower()
                            != "identity"
                        ):
                            raise ValueError(
                                "robots_redirect_nonpolicy" if hop else "robots_policy_unavailable"
                            )
                        declared = response.getheader("Content-Length")
                        if declared is not None and not 0 <= int(declared) <= _MAX_POLICY_BYTES:
                            raise ValueError("robots_policy_unavailable")
                        payload = bytearray()
                        while len(payload) <= _MAX_POLICY_BYTES:
                            secure.settimeout(_remaining(deadline))
                            chunk = response.read1(
                                min(16_384, _MAX_POLICY_BYTES + 1 - len(payload))
                            )
                            if not chunk:
                                break
                            payload.extend(chunk)
                        if len(payload) > _MAX_POLICY_BYTES or (
                            declared is not None and len(payload) != int(declared)
                        ):
                            raise ValueError("robots_policy_unavailable")
                        if not allowed(bytes(payload), original_path, user_agent):
                            raise ValueError("robots_disallowed")
                        if not _recognizable_policy(bytes(payload)):
                            raise ValueError(
                                "robots_redirect_nonpolicy" if hop else "robots_policy_unavailable"
                            )
                        return "allowed"
            # Close the previous socket before resolving or connecting to a new target.
            assert location is not None and resolve_redirect is not None
            if len(location) > 2048 or any(ord(char) < 33 or ord(char) == 127 for char in location):
                raise ValueError("robots_redirect_invalid")
            target = urldefrag(urljoin(current, location)).url
            try:
                parts = urlsplit(target)
                if (
                    parts.scheme not in {"http", "https"}
                    or (use_tls and parts.scheme != "https")
                    or parts.username is not None
                    or parts.password is not None
                ):
                    raise ValueError("invalid_policy_destination")
                if authority_check is not None and not authority_check():
                    raise ValueError("external_authority_revoked")
                _remaining(deadline)
                host, host_header, _, request_path, address_info = resolve_redirect(target)
                _remaining(deadline)
            except TimeoutError:
                raise
            except (OSError, ValueError) as exc:
                if str(exc) == "external_authority_revoked":
                    raise
                raise ValueError("robots_redirect_unsafe") from exc
            use_tls = parts.scheme == "https"
            current = f"{parts.scheme}://{host}{request_path}"
            if current in visited:
                raise ValueError("robots_redirect_loop")
            visited.add(current)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        if str(exc) in {
            "external_authority_revoked",
            "robots_http_401",
            "robots_http_403",
            "robots_disallowed",
            "robots_policy_unavailable",
            "robots_redirect_invalid",
            "robots_redirect_limit",
            "robots_redirect_loop",
            "robots_redirect_nonpolicy",
            "robots_redirect_retry_after",
            "robots_redirect_unsafe",
        } or re.fullmatch(r"robots_redirect_http_[1-5][0-9]{2}", str(exc)):
            raise
        if isinstance(exc, TimeoutError):
            raise ValueError("robots_policy_deadline") from exc
        raise ValueError("robots_policy_unavailable") from exc
    raise AssertionError("unreachable policy redirect state")


def require_allowed(
    endpoint: tuple[str, str, int, str, tuple],
    *,
    use_tls: bool,
    deadline: float,
    user_agent: str,
    authority_check: Callable[[], bool] | None = None,
    resolve_redirect: _PolicyResolver | None = None,
) -> None:
    """Strict crawler policy, including redirects and optional discovery."""
    _check_policy(
        endpoint,
        use_tls=use_tls,
        deadline=deadline,
        user_agent=user_agent,
        authority_check=authority_check,
        resolve_redirect=resolve_redirect,
    )


def check_user_directed(
    endpoint: tuple[str, str, int, str, tuple],
    *,
    use_tls: bool,
    deadline: float,
    user_agent: str,
    authority_check: Callable[[], bool] | None = None,
    resolve_redirect: _PolicyResolver | None = None,
) -> str:
    """Check one trusted user-selected document, not an origin-wide crawl grant.

    Only a definite transient policy HTTP server error without Retry-After
    can fall back to ordinary document retrieval. Explicit denial, obvious
    non-policy bodies and network/TLS failures fail closed. Redirected policy
    must independently establish permission; it inherits no direct exception.
    RFC 9309 section 2.3.1.4 still governs autonomous crawlers.
    """
    return _check_policy(
        endpoint,
        use_tls=use_tls,
        deadline=deadline,
        user_agent=user_agent,
        authority_check=authority_check,
        user_directed=True,
        resolve_redirect=resolve_redirect,
    )
