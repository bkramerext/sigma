"""Deny-only external-work acceptance fixture for real registered bounded arms.

Install inside synthetic_transport so a forbidden route is observed rather
than hidden by the ordinary offline source/runtime fixtures. Admission and
Resume are supplied by the real bounded-arm integration driver.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

from sigma import python_sandbox, research_reference_content, research_sessions as sessions
from sigma import research_supplied_evidence

SOURCE = "https://example.invalid/bounded-arm-forbidden-source"
CODE = "print('bounded arm must not execute')"


@dataclass
class ExternalGuardProbe:
    read: Callable[[], dict[str, Any]]
    validate: Callable[[dict[str, Any]], Mapping[str, Any]]
    forbidden_routes: list[str] = field(default_factory=list)
    crash_image: dict[str, Any] | None = None
    crash_enabled: bool = True

    def assert_wire(self, context: dict[str, Any]) -> None:
        tools = context["execution_tools"]
        assert {tool["request_field"] for tool in tools} == {"python_code", "sage_code"}
        assert all(tool["available"] is False for tool in tools)
        assert context["external_evidence_acquisition"]["status"] == "unavailable"

    def request_external_work(self, output: dict[str, Any]) -> None:
        # The model may ignore the explicit unavailable status. Neither a
        # request nor proposed code is a grant of external-work permission.
        output["context_requests"] = [{"kind": "external_evidence", "target": SOURCE}]
        output["python_code"] = CODE

    def _deny(self, route: str) -> Callable[..., Any]:
        def denied(*_args: Any, **_kwargs: Any) -> Any:
            self.forbidden_routes.append(route)
            raise AssertionError("Bounded arm attempted forbidden external work: " + route)

        return denied

    def _save_and_crash(
        self, original: Callable[..., Any], path: str, record: dict[str, Any]
    ) -> None:
        original(path, record)
        if not self.crash_enabled or self.crash_image is not None:
            return
        if record.get("status") != "running" or "matched_arm_admission" not in record:
            return
        if any(step.get("status") == "running" for step in record["steps"]):
            return
        if not any(
            step.get("role") == "investigator"
            and step.get("status") == "completed"
            and isinstance(step.get("output"), dict)
            and step["output"].get("python_code") == CODE
            for step in record["steps"]
        ):
            return
        self.validate(record)
        self.crash_image = deepcopy(record)
        raise asyncio.CancelledError

    @contextmanager
    def install(self) -> Iterator[None]:
        # Patching the actual callable entrypoints gives sticky evidence of
        # attempted I/O even if a caller catches the raised exception.
        targets = (
            (research_reference_content, "_read_remote"),
            (research_supplied_evidence, "_fetch_url_once"),
            (research_supplied_evidence, "acquire_external_evidence"),
            (sessions, "_service_optional_role_evidence"),
            (sessions, "execution_capabilities"),
            (sessions, "execute_research_code"),
            (python_sandbox, "execute"),
            (sessions, "_ensure_supplied_evidence_compilation"),
            (sessions, "_ensure_reference_compilation"),
        )
        original = sessions._save
        with ExitStack() as stack:
            for module, name in targets:
                stack.enter_context(patch.object(module, name, side_effect=self._deny(name)))
            stack.enter_context(
                patch.object(
                    sessions,
                    "_save",
                    side_effect=lambda path, record: self._save_and_crash(original, path, record),
                )
            )
            yield
        assert not self.forbidden_routes, self.forbidden_routes

    @contextmanager
    def authorized_source(self) -> Iterator[None]:
        # Deliberately make ordinary acquisition authority sufficient, to
        # distinguish a bounded-arm denial from a missing authorization.
        import json

        record = self.read()
        self.validate(record)
        authority = {
            "project_id": record["project_id"],
            "project_path": record["project_path"],
            "session_id": record["id"],
            "approved_urls": [SOURCE],
            "attempt_limit": 2,
            "allow_live": True,
        }
        with patch.dict(os.environ, {"SIGMA_OPTIONAL_EVIDENCE_AUTHORITY": json.dumps(authority)}):
            yield

    def assert_recovered(self) -> None:
        assert self.crash_image is not None, "Expected actual persisted Investigator crash"
        current = self.read()
        self.validate(current)
        before = self.crash_image
        accepted = [
            step
            for step in before["steps"]
            if step.get("role") == "investigator" and step.get("status") == "completed"
        ]
        assert accepted
        for step in accepted:
            matches = [item for item in current["steps"] if item["id"] == step["id"]]
            assert len(matches) == 1
            saved = matches[0]
            assert saved["output"] == step["output"]
            assert saved["provider_input_audit"] == step["provider_input_audit"]
            assert saved["output"].get("python_execution") is None
            assert saved["output"].get("sage_execution") is None
            assert "bounded_arm_execution_unavailable" in saved
        assert any(
            step.get("role") == "skeptic" and step.get("status") == "completed"
            for step in current["steps"]
        ), "Require actual post-Resume role progress"
        assert not current.get("optional_external_evidence_requests")
        assert not current.get("uploaded_project_evidence")
        assert current["reference_compilation"]["attempts"] == []
        assert not self.forbidden_routes
