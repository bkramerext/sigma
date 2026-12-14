"""Registered standalone HTTP generation orchestration.

Only the server supplies the budget and native route. Browser models,
connection expectation and operation UUID identify intent, never funding.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager, nullcontext
from typing import Any, cast

import httpx
import httpx2
from fastapi import HTTPException, Request
from pydantic_ai.exceptions import ModelHTTPError, ModelTimeoutError

from sigma import chat, cloud_research
from sigma.projects import ProjectError
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_router import SelectedProvider
from sigma.provider_workspace_operations import (
    WorkspaceKind,
    WorkspaceOperation,
    complete_workspace,
    finish_workspace,
    replay_workspace,
    semantic_digest,
    start_workspace,
    verified_workspace,
)


async def configuration(
    registration: ProviderRegistration, browser: BrowserAuthority, *, managed_chat: bool = False
) -> dict[str, Any]:
    try:
        selected = (
            await registration.managed_launch_selection(browser)
            if managed_chat
            else await registration.workspace_selection(browser)
        )
        if selected.transport_mode is None:
            raise ProjectError("Selected provider transport is not verified.")
    except ProjectError as exc:
        return {
            "registered": True,
            "available": False,
            "message": str(exc),
            "models": [],
            "binding": "",
            "model": "",
            "reasoning_effort": "",
            "max_messages": chat.MAX_MESSAGES,
            "mode": "",
            "status": "unavailable",
        }
    native_chat_only = managed_chat and registration.managed_launch_route(selected) != "registered"
    return {
        "registered": True,
        "available": True,
        "native_chat_only": native_chat_only,
        "mode": selected.transport_mode,
        "status": "connected",
        "message": (
            "Native chat turns only; other native inference domains await reviewed admission."
            if native_chat_only
            else "Selected provider is eligible; execution requires a server funding grant."
        ),
        "binding": selected.connection_id,
        "model": selected.model,
        "models": [
            {
                "id": selected.model,
                "label": selected.model,
                "efforts": [selected.effort],
                "relative_cost": None,
            }
        ],
        "reasoning_effort": selected.effort,
        "max_messages": chat.MAX_MESSAGES,
    }


async def selection(
    registration: ProviderRegistration,
    browser: BrowserAuthority,
    expected_binding: str | None,
    operation_id: str | None,
    model: str,
    effort: str,
) -> SelectedProvider:
    if operation_id is None or expected_binding is None:
        raise ProjectError(
            "Registered workspace generation requires operation and connection identity."
        )
    selected = await registration.workspace_selection(browser)
    if (selected.connection_id, selected.model, selected.effort) != (
        expected_binding,
        model,
        effort,
    ):
        raise ProjectError("Workspace provider selection changed.")
    return selected


def operation_intent(
    browser: BrowserAuthority,
    *,
    kind: WorkspaceKind,
    operation_id: str,
    resource_id: str,
    semantic_input: dict[str, Any],
) -> WorkspaceOperation:
    """Recognize the same authored operation across provider selections."""
    workspace = verified_workspace(browser)
    removed = {"model", "reasoning_effort", "expected_binding"}
    request_input = semantic_input["request"] if kind == "lean_analysis" else semantic_input
    authored = {key: value for key, value in request_input.items() if key not in removed}
    if kind == "lean_analysis":
        authored = {**semantic_input, "request": authored}
    return WorkspaceOperation(
        workspace.workspace_id,
        kind,
        operation_id,
        resource_id,
        semantic_digest(semantic_input),
        semantic_digest(authored),
    )


async def execute(
    request: Request,
    registration: ProviderRegistration,
    browser: BrowserAuthority,
    selected: SelectedProvider,
    *,
    kind: WorkspaceKind,
    operation_id: str,
    resource_id: str,
    semantic_input: dict[str, Any],
    speaker: chat.Speaker,
    messages: list[dict[str, Any]],
    research_objective: str = "",
    repeated_text: str = "",
    supervisor_latched: bool = False,
    instructions_override: str | None = None,
    before_publish: Callable[[], Awaitable[None]] | None = None,
    resource_fence: Callable[[], AbstractContextManager[None]] = nullcontext,
    replay_resource_fence: Callable[[], AbstractContextManager[None]] | None = None,
    publish: Callable[[str], dict[str, Any]],
) -> dict[str, Any]:
    operation = operation_intent(
        browser,
        kind=kind,
        operation_id=operation_id,
        resource_id=resource_id,
        semantic_input=semantic_input,
    )
    if replay_resource_fence is None:
        previous = replay_workspace(browser, operation, resource_fence=resource_fence)
    else:
        previous = await asyncio.to_thread(
            replay_workspace, browser, operation, resource_fence=replay_resource_fence
        )
    if previous is not None:
        return previous
    policy = getattr(request.app.state, "registered_workspace_budget_policy", None)
    if not callable(policy):
        raise HTTPException(503, "Registered workspace funding is unavailable.")
    trusted = cast(
        "Callable[[BrowserAuthority, WorkspaceOperation], Awaitable[ExecutionBudget]]", policy
    )
    try:
        budget = await trusted(browser, operation)
    except cloud_research.CloudResearchUnavailable as exc:
        # Preserve the typed cause for the shared API error projection.
        raise ProjectError(str(exc)) from exc
    if not isinstance(budget, ExecutionBudget):
        raise HTTPException(503, "Registered workspace funding is unavailable.")
    if await registration.workspace_selection(browser) != selected:
        raise ProjectError("Workspace provider selection changed before admission.")
    if before_publish is not None:
        await before_publish()
    if replay_resource_fence is None:
        reserved = start_workspace(
            browser, operation, selected, budget, resource_fence=resource_fence
        )
    else:
        # Keep source I/O and its fence in the same synchronous transaction
        # as the late replay check; no network or await while locks are held.
        reservation = asyncio.create_task(
            asyncio.to_thread(
                start_workspace,
                browser,
                operation,
                selected,
                budget,
                resource_fence=resource_fence,
                replay_resource_fence=replay_resource_fence,
            )
        )
        try:
            reserved = await asyncio.shield(reservation)
        except asyncio.CancelledError as cancelled:
            # A thread may commit even after any number of request cancels.
            # Keep ownership of its task, shielding every drain await.
            while not reservation.done():
                try:
                    await asyncio.shield(reservation)
                except asyncio.CancelledError:
                    continue
                except Exception:  # noqa: BLE001 -- inspect the exact outcome below
                    break
            try:
                abandoned = reservation.result()
                if not isinstance(abandoned, dict):
                    finish_workspace(abandoned)
            except Exception as exc:
                logging.getLogger("sigma.lifecycle").error(
                    "workspace.cancelled_reservation_cleanup_failed error_type=%s",
                    type(exc).__name__,
                )
                raise cancelled from exc
            raise
    if isinstance(reserved, dict):
        return reserved
    try:
        route = await registration.workspace_route(browser, reserved, budget)
        try:
            result = await chat.respond_workspace(
                route,
                operation.operation_id,
                speaker=speaker,
                messages=messages,
                research_objective=research_objective,
                repeated_text=repeated_text,
                supervisor_latched=supervisor_latched,
                instructions_override=instructions_override,
            )
        except cloud_research.CloudResearchUnavailable as exc:
            raise ProjectError(str(exc)) from exc
        except (
            ModelHTTPError,
            ModelTimeoutError,
            httpx.TransportError,
            httpx2.TransportError,
            TimeoutError,
        ):
            # The native adapter settles in its finally block. Never expose
            # provider exception bodies, retry, or switch funding here.
            raise ProjectError("Workspace provider response did not complete.") from None
        if before_publish is not None:
            await before_publish()
        if replay_resource_fence is None:
            return complete_workspace(
                browser, reserved, lambda: publish(result.text), result.observation
            )
        # Source I/O and publication share the stronger authored resource
        # fence in one thread. Never retire the job while publication may
        # still commit, even after repeated client cancellation.
        publication = asyncio.create_task(
            asyncio.to_thread(
                complete_workspace,
                browser,
                reserved,
                lambda: publish(result.text),
                result.observation,
                publication_resource_fence=replay_resource_fence,
            )
        )
        try:
            return await asyncio.shield(publication)
        except asyncio.CancelledError as cancelled:
            while not publication.done():
                try:
                    await asyncio.shield(publication)
                except asyncio.CancelledError:
                    continue
                except Exception:  # noqa: BLE001 -- inspect the exact outcome below
                    break
            try:
                publication.result()
            except Exception as exc:
                logging.getLogger("sigma.lifecycle").error(
                    "workspace.cancelled_publication_failed error_type=%s",
                    type(exc).__name__,
                )
                raise cancelled from exc
            raise
    finally:
        finish_workspace(reserved)
