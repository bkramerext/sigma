"""Short project/execution fence for provider intent (not a production mount).

Lock order: provider vault/store -> project file -> collaboration DB -> auth
DB -> provider ledger. No network or await inside the project lock. Existing
domain checkpoint paths already use file -> collaboration DB. The caller
must not enter admission from a held project write transaction.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

from sigma import (
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    paper_inference,
    papers,
    project_collaboration,
    projects,
)
from sigma.provider_lifecycle import BrowserAuthority


@dataclass(frozen=True)
class ExecutionIdentity:
    kind: Literal[
        "session",
        "paper",
        "proposal",
        "score",
        "eli5",
        "preview",
        "agentic",
        "research_qa",
        "text_conversion",
    ]
    run_id: str
    published_score: paper_inference.PaperAutomaticScoreIdentity | None = None


@dataclass(frozen=True)
class ProjectAdmission:
    owner: str
    workspace_id: str
    project_id: str
    path: str
    locator: str
    execution: ExecutionIdentity
    task: tuple[int, int | None]


_PROJECT_ADMISSION: ContextVar[ProjectAdmission | None] = ContextVar(
    "provider_project_admission", default=None
)


def current_project_admission() -> ProjectAdmission | None:
    """Only the task holding the real project/ACL writer may use this proof."""
    admission = _PROJECT_ADMISSION.get()
    held = projects._PROJECT_FILE_LOCK.get()
    if (
        admission is None
        or admission.task != projects._file_lock_owner()
        or held is None
        or not held.active
        or held.path != admission.path
        or held.owner != admission.task
    ):
        return None
    return admission


def _workspace(browser: BrowserAuthority) -> cloud_workspaces.Workspace:
    workspace = cloud_workspaces.current()
    principal = cloud_auth.current_principal()
    if (
        workspace is None
        or workspace.guest
        or workspace.verified_subject != browser.owner
        or principal is None
        or principal.subject != browser.owner
        or principal.email.casefold() != (workspace.email or "").casefold()
    ):
        raise projects.ProjectError("Project execution identity changed.")
    return workspace


def execution_locator(browser: BrowserAuthority, path: str) -> str:
    workspace = _workspace(browser)
    resolved = projects.project_path(path)
    locator = cloud_research._project_relpath({"project_path": str(resolved)}, workspace.path)
    if not locator:
        raise projects.ProjectError("Verified project locator unavailable.")
    return locator


@contextmanager
def project_admission_fence(
    browser: BrowserAuthority,
    project_id: str,
    project_path: str,
    execution: ExecutionIdentity,
    expected_locator: str,
) -> Iterator[None]:
    """Hold current membership, exact run ownership, and deletion/lease fence.

    The project is registered by normal domain admission, never synthesized
    here. A missing reservation or legacy unidentified run fails closed.
    No old model or provider fields constrain the new attempt.
    """
    workspace = _workspace(browser)
    if (
        execution.kind
        not in (
            "session",
            "paper",
            "proposal",
            "score",
            "eli5",
            "preview",
            "agentic",
            "research_qa",
            "text_conversion",
        )
        or not execution.run_id
        or not expected_locator
        or project_collaboration._current_write_transaction() is not None
    ):
        raise projects.ProjectError("Provider admission requires a fresh execution fence.")
    # project_path checks symlinks and current ACL; file lock protects actual
    # project identity. Recheck membership after acquiring the DB writer.
    with projects.project_read_lock(project_path) as path:
        if projects.inspect_project(path).project.id != project_id:
            raise projects.ProjectError("Project identity changed.")
        if execution_locator(browser, str(path)) != expected_locator:
            raise projects.ProjectError("Project locator changed.")
        with project_collaboration._db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row, actor = project_collaboration._membership(db, str(path))
                if row["project_id"] != project_id:
                    raise projects.ProjectError("Project registration changed.")
                if execution.kind in ("session", "paper"):
                    reservation = db.execute(
                        "SELECT creator_hash,runner_hash,status,artifact_id "
                        "FROM shared_run_reservations WHERE path=? AND kind=? AND run_id=?",
                        (str(path), execution.kind, execution.run_id),
                    ).fetchone()
                    if (
                        reservation is None
                        or (reservation["runner_hash"] or reservation["creator_hash"])
                        != workspace.subject_hash
                        or (
                            execution.published_score is None
                            and (
                                reservation["status"] != "reserved"
                                or (
                                    reservation["artifact_id"] is not None
                                    and (
                                        execution.kind != "session"
                                        or reservation["artifact_id"] != execution.run_id
                                    )
                                )
                            )
                        )
                        or (
                            execution.published_score is not None
                            and (
                                execution.kind != "paper"
                                or reservation["status"] != "complete"
                                or reservation["artifact_id"] != execution.published_score.paper_id
                            )
                        )
                    ):
                        raise projects.ProjectError("Project execution reservation is unavailable.")
                published = execution.published_score
                if published is not None:
                    if (
                        execution.kind != "paper"
                        or paper_inference.current_automatic_score() != published
                        or (published.project_id, published.path, published.run_id)
                        != (project_id, project_path, execution.run_id)
                    ):
                        raise projects.ProjectError("Published scoring execution changed.")
                    artifact = papers._read_one(str(path), published.paper_id)
                    if (
                        artifact.get("project_id") != project_id
                        or artifact.get("pdf_sha256") != published.pdf_sha256
                        or artifact.get("score") is not None
                        or not papers._valid_pdf_file(str(path), artifact)
                    ):
                        raise projects.ProjectError("Published scoring artifact changed.")
                    papers.reject_skipped_automatic_score(str(path))
                lease = db.execute(
                    "SELECT token,email,activity,expires_at FROM shared_leases WHERE path=?",
                    (str(path),),
                ).fetchone()
                bound = project_collaboration._LEASE_CONTEXT.get()
                token = bound[1] if bound is not None and bound[0] == str(path) else None
                # A worker may not adopt another actor's lease merely by
                # knowing the run ID; use only the existing task-bound token.
                if lease is not None and lease["expires_at"] > time.time():
                    if execution.kind in (
                        "proposal",
                        "score",
                        "eli5",
                        "preview",
                        "agentic",
                        "research_qa",
                        "text_conversion",
                    ):
                        raise projects.ProjectError("Project execution lease is occupied.")
                    if (
                        lease["activity"] == "Project deletion"
                        or lease["email"] != actor
                        or token is None
                        or lease["token"] != token
                    ):
                        raise projects.ProjectError("Project execution lease changed.")
                    if execution.kind == "session" and lease["activity"] != "Research session":
                        raise projects.ProjectError("Project execution activity changed.")
                    if execution.kind == "paper" and lease["activity"] != "Paper generation":
                        raise projects.ProjectError("Project execution activity changed.")
                elif token is not None:
                    raise projects.ProjectError("Project execution lease expired.")
                shared = db.execute(
                    "SELECT 1 FROM shared_collaborators WHERE path=? LIMIT 1", (str(path),)
                ).fetchone()
                # Research still uses the project-scoped lease for shared
                # projects; Paper can use its per-run reservation with no
                # project-wide lease. Respect the existing live lease if any.
                if execution.kind == "session" and shared is not None and token is None:
                    raise projects.ProjectError("Shared research execution lease required.")
                token = _PROJECT_ADMISSION.set(
                    ProjectAdmission(
                        browser.owner,
                        workspace.workspace_id,
                        project_id,
                        str(path),
                        expected_locator,
                        execution,
                        projects._file_lock_owner(),
                    )
                )
                try:
                    yield
                finally:
                    _PROJECT_ADMISSION.reset(token)
                db.commit()
            except BaseException:
                db.rollback()
                raise
