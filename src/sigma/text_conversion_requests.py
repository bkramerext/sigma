"""Server-owned registered conversion intent and result journal.

Not a portable project artifact: importing a project cannot introduce a
settled request or authorize replay. All journal mutations occur under the
canonical project writer; physical claims verify the immutable pending row.
"""

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from sigma import cloud_research, cloud_workspaces, project_collaboration
from sigma.inference_adapter import AttemptReceipt, InferenceBinding, UsageObservation
from sigma.projects import ProjectError, project_write_lock
from sigma.provider_admission import _binding_json, _digest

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
            cache_origin TEXT,
            PRIMARY KEY(project_id, operation_id)
        )
    """)


def _marker(value: dict[str, Any]) -> None:
    required = {
        "operation_id",
        "attempt_id",
        "status",
        "creator",
        "owner",
        "locator",
        "project_id",
        "connection_id",
        "family",
        "model",
        "effort",
        "scope",
        "strategy_id",
        "session_id",
        "field_path",
        "qa_id",
        "target",
        "source_format",
        "source_digest",
        "input_sha256",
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
            "WHERE project_id=? AND operation_id=?",
            (project_id, operation_id),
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
        if set(result) - {
            "plain",
            "markdown",
            "source_format",
            "source_digest",
            "scope",
            "strategy_id",
        }:
            raise ProjectError("Invalid conversion representation.")
        target = result.get(marker["target"])
        if not isinstance(target, dict) or target.get("current") is not True:
            raise ProjectError("Conversion representation is not current.")
        body = target.get("body")
    if not isinstance(body, str) or not body.strip() or len(body) > 200_000:
        raise ProjectError("Invalid conversion body.")
    if paid:
        provenance = _provenance(marker, result)
        if (
            not isinstance(provenance, dict)
            or not valid_conversion_provenance(provenance)
            or any(
                provenance.get(key) != expected
                for key, expected in (
                    ("provider", marker["family"]),
                    ("model", marker["model"]),
                    ("reasoning_effort", marker["effort"]),
                    ("attempt_id", marker["attempt_id"]),
                )
            )
        ):
            raise ProjectError("Conversion attempt attribution changed.")


def _settled(db, marker, provenance):
    usage = provenance["usage"]
    workspace = cloud_workspaces.current()
    if workspace is None or workspace.verified_subject != marker["owner"]:
        raise ProjectError("Conversion workspace unavailable.")
    rows = db.execute(
        "SELECT p.attempt_id,p.state,p.conflict,p.claim_id,p.family,p.funding,p.model,p.effort,"
        "p.wire_sha,a.owner,a.locator,a.kind,a.project_id,b.call_limit,r.state,r.input_tokens,"
        "r.output_tokens,r.cached_input_tokens,r.reasoning_output_tokens,r.invalid,"
        "p.binding_digest,e.binding_json,p.receipt_digest,r.http_status,c.status,"
        "c.token_reservation,c.input_tokens,c.output_tokens "
        "FROM admitted_auxiliary_jobs_v1 a "
        "JOIN admitted_auxiliary_budget_v1 b ON b.job_id=a.job_id "
        "JOIN provider_attempts_v1 p ON p.job_id=a.job_id AND p.workspace_id=a.workspace_id "
        "JOIN provider_binding_evidence_v1 e ON e.attempt_id=p.attempt_id "
        "JOIN provider_receipt_evidence_v1 r ON r.attempt_id=p.attempt_id AND r.digest=p.receipt_digest "
        "JOIN calls c ON c.call_id=p.attempt_id AND c.workspace_id=p.workspace_id AND c.session_id=p.job_id "
        "WHERE a.workspace_id=? AND a.operation_id=? AND a.kind='text_conversion'",
        (workspace.workspace_id, marker["operation_id"]),
    ).fetchall()
    if len(rows) != 1:
        raise ProjectError("Conversion settlement proof unavailable.")
    row = rows[0]
    expected = (
        marker["attempt_id"],
        "settled",
        0,
        provenance["claim_id"],
        marker["family"],
        provenance["funding"],
        marker["model"],
        marker["effort"],
        provenance["wire_sha256"],
        marker["owner"],
        marker["locator"],
        "text_conversion",
        marker["project_id"],
        1,
        "terminal",
        usage["input_tokens"],
        usage["output_tokens"],
        usage["cached_input_tokens"],
        usage["reasoning_output_tokens"],
        0,
    )
    if tuple(row)[:20] != expected:
        raise ProjectError("Conversion settlement proof unavailable.")
    try:
        binding = InferenceBinding(**json.loads(row["binding_json"]))
        receipt = AttemptReceipt("terminal", UsageObservation(**usage), row["http_status"])
        digest = hashlib.sha256(
            json.dumps(asdict(receipt), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    except (TypeError, ValueError) as exc:
        raise ProjectError("Conversion historical proof is invalid.") from exc
    if (
        _binding_json(binding) != row["binding_json"]
        or _digest(binding) != row["binding_digest"]
        or binding.connection_id != marker["connection_id"]
        or binding.owner != marker["owner"]
        or binding.project != marker["project_id"]
        or binding.operation_id != marker["operation_id"]
        or binding.attempt_id != marker["attempt_id"]
        or binding.family != marker["family"]
        or binding.funding != provenance["funding"]
        or binding.model != marker["model"]
        or binding.effort != marker["effort"]
        or digest != row["receipt_digest"]
        or tuple(row)[24:]
        != (
            "usage_estimated",
            usage["input_tokens"] + usage["output_tokens"],
            usage["input_tokens"],
            usage["output_tokens"],
        )
    ):
        raise ProjectError("Conversion historical proof changed.")
    counts = db.execute(
        "SELECT COUNT(*) FROM provider_attempts_v1 p JOIN admitted_auxiliary_jobs_v1 a "
        "ON a.job_id=p.job_id WHERE a.workspace_id=? AND a.operation_id=? AND a.kind='text_conversion'",
        (workspace.workspace_id, marker["operation_id"]),
    ).fetchone()
    if counts[0] != 1:
        raise ProjectError("Conversion physical claim count changed.")


def _cached_proof(db, marker, result, origin):
    """Bind a free cache result to the original paid journal entry and receipt."""
    if not isinstance(origin, str) or origin == marker["operation_id"]:
        raise ProjectError("Conversion cache origin unavailable.")
    row = db.execute(
        "SELECT marker,result,result_sha,paid FROM registered_text_conversion_v1 "
        "WHERE project_id=? AND operation_id=?",
        (marker["project_id"], origin),
    ).fetchone()
    if (
        row is None
        or row["paid"] != 1
        or not isinstance(row["result"], str)
        or hashlib.sha256(row["result"].encode()).hexdigest() != row["result_sha"]
    ):
        raise ProjectError("Conversion cache origin changed.")
    previous = json.loads(row["marker"])
    _marker(previous)
    if previous["operation_id"] != origin or any(
        previous.get(key) != value
        for key, value in marker.items()
        if key not in ("operation_id", "attempt_id")
    ):
        raise ProjectError("Conversion cache identity changed.")
    original = json.loads(row["result"])
    _validate_result(previous, original, True)
    _settled(db, previous, _provenance(previous, original))
    cached = result.get(marker["target"])
    prior = original.get(marker["target"])
    if (
        not isinstance(cached, dict)
        or not isinstance(prior, dict)
        or cached.get("body") != prior.get("body")
        or cached.get("provenance") != prior.get("provenance")
    ):
        raise ProjectError("Conversion cache attribution changed.")


def _verify_result_proof(db, marker, result, paid, cache_origin):
    _validate_result(marker, result, bool(paid))
    if paid == 1 and cache_origin is None:
        _settled(db, marker, _provenance(marker, result))
    elif paid == 0 and marker["target"] == marker["source_format"] and cache_origin is None:
        target = result.get(marker["target"])
        if (
            not isinstance(target, dict)
            or hashlib.sha256(target["body"].encode()).hexdigest() != marker["source_digest"]
        ):
            raise ProjectError("Authored conversion source changed.")
    elif paid == 0 and marker["target"] != marker["source_format"]:
        _cached_proof(db, marker, result, cache_origin)
    else:
        raise ProjectError("Conversion result proof kind changed.")


def reserve(path: str, operation_id: str, marker: dict[str, Any], verify_source):
    _marker(marker)
    with project_write_lock(path):
        _check_owner(path, marker)
        verify_source()
        with cloud_research._transaction() as db:
            _schema(db)
            row = db.execute(
                "SELECT marker,result,result_sha,paid,cache_origin FROM registered_text_conversion_v1 "
                "WHERE project_id=? AND operation_id=?",
                (marker["project_id"], operation_id),
            ).fetchone()
            if row is not None:
                previous = json.loads(row["marker"])
                _marker(previous)
                if any(previous.get(k) != v for k, v in marker.items() if k != "attempt_id"):
                    raise ProjectError(
                        "Conversion request identifier belongs to a different request."
                    )
                if row["result"] is None:
                    raise ProjectError("Conversion request may already have reached the provider.")
                if (
                    row["paid"] not in (0, 1)
                    or hashlib.sha256(row["result"].encode()).hexdigest() != row["result_sha"]
                ):
                    raise ProjectError("Conversion result checkpoint changed.")
                result = json.loads(row["result"])
                _verify_result_proof(db, previous, result, row["paid"], row["cache_origin"])
                return result
            totals = db.execute(
                "SELECT COUNT(*),COALESCE(SUM(length(marker)+COALESCE(length(result),0)),0) "
                "FROM registered_text_conversion_v1 WHERE project_id=?",
                (marker["project_id"],),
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
        return None
    with cloud_research._connect() as db:
        _schema(db)
        rows = db.execute(
            "SELECT marker,result,result_sha FROM registered_text_conversion_v1 "
            "WHERE project_id=? AND paid=1",
            (marker["project_id"],),
        )
        for row in rows:
            previous = json.loads(row["marker"])
            if previous.get("attempt_id") != provenance["attempt_id"] or any(
                previous.get(k) != v
                for k, v in marker.items()
                if k not in ("operation_id", "attempt_id")
            ):
                continue
            if hashlib.sha256(row["result"].encode()).hexdigest() != row["result_sha"]:
                raise ProjectError("Conversion cache checkpoint changed.")
            result = json.loads(row["result"])
            _validate_result(previous, result, True)
            _settled(db, previous, _provenance(previous, result))
            target = result.get(marker["target"])
            if (
                isinstance(target, dict)
                and target.get("body") == cached.get("body")
                and target.get("provenance") == provenance
            ):
                return previous["operation_id"]
    return None


def complete(
    path: str,
    marker: dict[str, Any],
    mutate: Callable[[], dict[str, Any]],
    verify_source: Callable[[], None],
    *,
    paid: bool,
    paid_provenance: dict[str, Any] | None = None,
    cache_origin: str | None = None,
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
            if (
                pending is None
                or pending["marker"] != _encode(marker)
                or pending["result"] is not None
            ):
                raise ProjectError("Conversion request reservation changed.")
            if paid:
                from sigma.text_views import valid_conversion_provenance

                if not valid_conversion_provenance(paid_provenance) or paid_provenance is None:
                    raise ProjectError("Invalid conversion settlement provenance.")
                _settled(db, marker, paid_provenance)
            result = mutate()
            verify_source()
            _verify_result_proof(db, marker, result, int(paid), cache_origin)
            encoded = _encode(result)
            if paid and _provenance(marker, result) != paid_provenance:
                raise ProjectError("Conversion settlement attribution changed.")
            updated = db.execute(
                "UPDATE registered_text_conversion_v1 SET result=?,result_sha=?,paid=?,cache_origin=? "
                "WHERE project_id=? AND operation_id=? AND marker=? AND result IS NULL",
                (
                    encoded,
                    hashlib.sha256(encoded.encode()).hexdigest(),
                    int(paid),
                    cache_origin,
                    marker["project_id"],
                    marker["operation_id"],
                    _encode(marker),
                ),
            )
            if updated.rowcount != 1:
                raise ProjectError("Conversion request reservation changed.")
        return result
