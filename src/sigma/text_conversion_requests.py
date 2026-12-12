"""Server-owned registered conversion intent and result journal.

Not a portable project artifact: importing a project cannot introduce a
settled request or authorize replay. All journal mutations occur under the
canonical project writer; physical claims verify the immutable pending row.
"""

import hashlib
import json
import re
from collections.abc import Callable
from typing import Any

from sigma import cloud_research, cloud_workspaces, project_collaboration
from sigma.projects import ProjectError, project_write_lock

MAX_RECORD_BYTES = 2_000_000


def _encode(value: dict[str, Any]) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(raw.encode()) > MAX_RECORD_BYTES:
        raise ProjectError("Conversion request record exceeds its storage bound.")
    return raw


def _schema(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS registered_text_conversion_v1 (
            project_id TEXT NOT NULL,
            operation_id TEXT NOT NULL,
            marker TEXT NOT NULL,
            result TEXT,
            result_sha TEXT,
            paid INTEGER,
            PRIMARY KEY(project_id, operation_id)
        )
    """)


def _marker(value: dict[str, Any]) -> None:
    required = {
        "operation_id", "attempt_id", "status", "creator", "owner", "locator",
        "project_id", "connection_id", "family", "model", "effort", "scope",
        "strategy_id", "session_id", "field_path", "qa_id", "target",
        "source_format", "source_digest", "input_sha256",
    }
    if set(value) != required or value["status"] != "pending":
        raise ProjectError("Invalid conversion request checkpoint.")
    for key in ("operation_id", "attempt_id"):
        if not re.fullmatch(r"[0-9a-f]{32}", str(value[key])):
            raise ProjectError("Invalid conversion request identity.")
    for key in ("source_digest", "input_sha256"):
        if not re.fullmatch(r"[0-9a-f]{64}", str(value[key])):
            raise ProjectError("Invalid conversion source checkpoint.")
    for key in required - {"strategy_id", "session_id", "field_path", "qa_id"}:
        if not isinstance(value[key], str) or not value[key]:
            raise ProjectError("Incomplete conversion checkpoint.")
    for key in ("strategy_id", "session_id", "field_path", "qa_id"):
        if value[key] is not None and not isinstance(value[key], str):
            raise ProjectError("Invalid conversion scope.")
    if value["family"] not in {"openai", "vertex"} or any(
        value[key] not in {"plain", "markdown"} for key in ("target", "source_format")
    ):
        raise ProjectError("Invalid conversion selection or format.")


def _check_owner(path: str, marker: dict[str, Any]) -> None:
    workspace = cloud_workspaces.current()
    tx = project_collaboration._current_write_transaction()
    if workspace is None or workspace.verified_subject != marker["owner"] or tx is None:
        raise ProjectError("Verified conversion creator required.")
    row, actor = project_collaboration._membership(tx[1], tx[0])
    if tx[0] != path or actor != marker["creator"] or row["project_id"] != marker["project_id"]:
        raise ProjectError("Conversion creator or project changed.")


def read(project_id: str, operation_id: str) -> dict[str, Any] | None:
    with cloud_research._connect() as db:
        _schema(db)
        row = db.execute(
            "SELECT marker,result FROM registered_text_conversion_v1 "
            "WHERE project_id=? AND operation_id=?", (project_id, operation_id),
        ).fetchone()
    if row is None or row["result"] is not None:
        return None
    marker = json.loads(row["marker"])
    _marker(marker)
    return marker


def _provenance(marker, result):
    if "body" in result:
        return result.get("provenance")
    target = result.get(marker["target"])
    return target.get("provenance") if isinstance(target, dict) else None


def _validate_result(marker, result, paid):
    from sigma.text_views import valid_conversion_provenance

    if not isinstance(result, dict) or result.get("source_digest") != marker["source_digest"]:
        raise ProjectError("Conversion result source changed.")
    if "body" in result:
        if set(result) != {"body", "warnings", "source_digest", "provenance"}:
            raise ProjectError("Invalid conversion result.")
        body = result["body"]
    else:
        if not {"plain", "markdown", "source_format", "source_digest"} <= set(result):
            raise ProjectError("Invalid conversion representation.")
        if set(result) - {"plain", "markdown", "source_format", "source_digest", "scope", "strategy_id"}:
            raise ProjectError("Invalid conversion representation.")
        target = result.get(marker["target"])
        if not isinstance(target, dict) or target.get("current") is not True:
            raise ProjectError("Conversion representation is not current.")
        body = target.get("body")
    if not isinstance(body, str) or not body.strip() or len(body) > 200_000:
        raise ProjectError("Invalid conversion body.")
    if paid:
        provenance = _provenance(marker, result)
        if not valid_conversion_provenance(provenance) or any(
            provenance.get(key) != expected for key, expected in (
                ("provider", marker["family"]), ("model", marker["model"]),
                ("reasoning_effort", marker["effort"]), ("attempt_id", marker["attempt_id"]),
            )
        ):
            raise ProjectError("Conversion attempt attribution changed.")


def _settled(db, marker, provenance):
    usage = provenance["usage"]
    workspace = cloud_workspaces.current()
    if workspace is None:
        raise ProjectError("Conversion workspace unavailable.")
    row = db.execute(
        "SELECT p.state,p.conflict,p.claim_id,p.family,p.funding,p.model,p.effort,p.wire_sha,"
        "a.owner,a.locator,a.kind,a.project_id,b.call_limit,r.state,r.input_tokens,"
        "r.output_tokens,r.cached_input_tokens,r.reasoning_output_tokens,r.invalid "
        "FROM provider_attempts_v1 p JOIN admitted_auxiliary_jobs_v1 a ON a.job_id=p.job_id "
        "JOIN admitted_auxiliary_budget_v1 b ON b.job_id=p.job_id "
        "JOIN provider_receipt_evidence_v1 r ON r.attempt_id=p.attempt_id AND r.digest=p.receipt_digest "
        "WHERE p.workspace_id=? AND p.operation_id=? AND p.attempt_id=?",
        (workspace.workspace_id, marker["operation_id"], marker["attempt_id"]),
    ).fetchone()
    if row is None or tuple(row) != (
        "settled", 0, provenance["claim_id"], marker["family"], provenance["funding"],
        marker["model"], marker["effort"], provenance["wire_sha256"], marker["owner"],
        marker["locator"], "text_conversion", marker["project_id"], 1, "terminal",
        usage["input_tokens"], usage["output_tokens"], usage["cached_input_tokens"],
        usage["reasoning_output_tokens"], 0,
    ):
        raise ProjectError("Conversion settlement proof unavailable.")


def reserve(path: str, operation_id: str, marker: dict[str, Any], verify_source):
    _marker(marker)
    with project_write_lock(path):
        _check_owner(path, marker)
        verify_source()
        with cloud_research._transaction() as db:
            _schema(db)
            row = db.execute(
                "SELECT marker,result,result_sha,paid FROM registered_text_conversion_v1 "
                "WHERE project_id=? AND operation_id=?", (marker["project_id"], operation_id),
            ).fetchone()
            if row is not None:
                previous = json.loads(row["marker"])
                _marker(previous)
                if any(previous.get(k) != v for k, v in marker.items() if k != "attempt_id"):
                    raise ProjectError("Conversion request identifier belongs to a different request.")
                if row["result"] is None:
                    raise ProjectError("Conversion request may already have reached the provider.")
                if row["paid"] not in (0, 1) or hashlib.sha256(row["result"].encode()).hexdigest() != row["result_sha"]:
                    raise ProjectError("Conversion result checkpoint changed.")
                result = json.loads(row["result"])
                _validate_result(previous, result, bool(row["paid"]))
                if row["paid"]:
                    _settled(db, previous, _provenance(previous, result))
                return result
            totals = db.execute(
                "SELECT COUNT(*),COALESCE(SUM(length(marker)+COALESCE(length(result),0)),0) "
                "FROM registered_text_conversion_v1 WHERE project_id=?", (marker["project_id"],),
            ).fetchone()
            if totals[0] >= 2000 or totals[1] >= 64_000_000:
                raise ProjectError("Conversion request journal is full.")
            db.execute(
                "INSERT INTO registered_text_conversion_v1(project_id,operation_id,marker) VALUES(?,?,?)",
                (marker["project_id"], operation_id, _encode(marker)),
            )
    return None


def trusted_cache(marker, cached):
    """A current derived representation is a free cache hit only if its body
    matches a previous server-owned settled result for this exact source/route."""
    provenance = cached.get("provenance")
    if not isinstance(provenance, dict) or not provenance.get("attempt_id"):
        return False
    with cloud_research._connect() as db:
        _schema(db)
        rows = db.execute(
            "SELECT marker,result,result_sha FROM registered_text_conversion_v1 "
            "WHERE project_id=? AND paid=1", (marker["project_id"],),
        )
        for row in rows:
            previous = json.loads(row["marker"])
            if previous.get("attempt_id") != provenance["attempt_id"] or any(
                previous.get(k) != v for k, v in marker.items() if k not in ("operation_id", "attempt_id")
            ):
                continue
            if hashlib.sha256(row["result"].encode()).hexdigest() != row["result_sha"]:
                raise ProjectError("Conversion cache checkpoint changed.")
            result = json.loads(row["result"])
            _validate_result(previous, result, True)
            _settled(db, previous, _provenance(previous, result))
            target = result.get(marker["target"])
            return (
                isinstance(target, dict)
                and target.get("body") == cached.get("body")
                and target.get("provenance") == provenance
            )
    return False


def complete(
    path: str, marker: dict[str, Any], mutate: Callable[[], dict[str, Any]],
    verify_source: Callable[[], None], *, paid: bool,
    paid_provenance: dict[str, Any] | None = None,
):
    with project_write_lock(path):
        _check_owner(path, marker)
        verify_source()
        with cloud_research._transaction() as db:
            pending = db.execute(
                "SELECT marker,result FROM registered_text_conversion_v1 "
                "WHERE project_id=? AND operation_id=?",
                (marker["project_id"], marker["operation_id"]),
            ).fetchone()
            if pending is None or pending["marker"] != _encode(marker) or pending["result"] is not None:
                raise ProjectError("Conversion request reservation changed.")
            if paid:
                from sigma.text_views import valid_conversion_provenance

                if not valid_conversion_provenance(paid_provenance) or paid_provenance is None:
                    raise ProjectError("Invalid conversion settlement provenance.")
                _settled(db, marker, paid_provenance)
            result = mutate()
            verify_source()
            _validate_result(marker, result, paid)
            encoded = _encode(result)
            if paid and _provenance(marker, result) != paid_provenance:
                raise ProjectError("Conversion settlement attribution changed.")
            updated = db.execute(
                "UPDATE registered_text_conversion_v1 SET result=?,result_sha=?,paid=? "
                "WHERE project_id=? AND operation_id=? AND marker=? AND result IS NULL",
                (encoded, hashlib.sha256(encoded.encode()).hexdigest(), int(paid),
                 marker["project_id"], marker["operation_id"], _encode(marker)),
            )
            if updated.rowcount != 1:
                raise ProjectError("Conversion request reservation changed.")
        return result
