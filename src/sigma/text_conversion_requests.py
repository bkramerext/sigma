"""Server-owned registered conversion intent and result journal.

Not a portable project artifact: importing a project cannot introduce a
settled request or authorize replay. All journal mutations occur under the
canonical project writer; physical claims verify the immutable pending row.
"""

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from sigma import cloud_research, cloud_workspaces, project_collaboration
from sigma.inference_adapter import AttemptReceipt, InferenceBinding, UsageObservation
from sigma.projects import ProjectError, project_write_lock
from sigma.provider_admission import _binding_json, _digest, _receipt_digest

if TYPE_CHECKING:
    from sigma.provider_lifecycle import BrowserAuthority, FencedRole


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
            native_mode INTEGER NOT NULL DEFAULT 0,
            native_receipt TEXT,
            native_receipt_sha TEXT,
            PRIMARY KEY(project_id, operation_id)
        )
    """)
    columns = {
        row["name"] for row in db.execute("PRAGMA table_info(registered_text_conversion_v1)")
    }
    for name, definition in (
        ("native_mode", "INTEGER NOT NULL DEFAULT 0"),
        ("native_receipt", "TEXT"),
        ("native_receipt_sha", "TEXT"),
    ):
        if name not in columns:
            db.execute(f"ALTER TABLE registered_text_conversion_v1 ADD COLUMN {name} {definition}")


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
        "c.token_reservation,c.input_tokens,c.output_tokens,r.observed_effective_mode "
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
        receipt = AttemptReceipt(
            "terminal",
            UsageObservation(**usage),
            row["http_status"],
            observed_effective_mode=row[-1],
        )
        # Match the original admitted physical receipt, not a newly shaped
        # serialization of requested Mode or historical Standard metadata.
        digest = _receipt_digest(receipt)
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
        or (binding.reasoning_mode == "pro") != (receipt.observed_effective_mode == "pro")
        or digest != row["receipt_digest"]
        or tuple(row)[24:-1]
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
        "SELECT * FROM registered_text_conversion_v1 WHERE project_id=? AND operation_id=?",
        (marker["project_id"], origin),
    ).fetchone()
    if (
        row is None
        or row["paid"] != 1
        or _native_mode(row) != 0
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


@contextmanager
def _native_journal_role(path, marker, *, required=False):
    """Hold live role for native journal mutation or same-route replay."""
    from sigma.provider_lifecycle import role_fence
    from sigma.provider_managed_legacy import current_native_selection

    native = current_native_selection()
    if native is None:
        if required:
            raise ProjectError("Native conversion execution authority unavailable.")
        yield False
        return
    if (
        native.execution is None
        or native.execution.kind != "text_conversion"
        or native.execution.run_id != marker["operation_id"]
        or native.project_id != marker["project_id"]
        or native.path != path
    ):
        raise ProjectError("Native conversion journal identity changed.")
    with role_fence(native.browser) as live:
        _check_live_creator(native.browser, live, marker)
        yield True


def reserve(path: str, operation_id: str, marker: dict[str, Any], verify_source, *, native=False):
    _marker(marker)
    if operation_id != marker["operation_id"]:
        raise ProjectError("Conversion request identity changed.")
    with project_write_lock(path), _native_journal_role(path, marker, required=native) as scoped:
        if scoped != native:
            raise ProjectError("Conversion journal route changed.")
        _check_owner(path, marker)
        verify_source()
        with cloud_research._transaction() as db:
            _schema(db)
            row = db.execute(
                "SELECT * FROM registered_text_conversion_v1 WHERE project_id=? AND operation_id=?",
                (marker["project_id"], operation_id),
            ).fetchone()
            if row is not None:
                previous = json.loads(row["marker"])
                _marker(previous)
                if _native_mode(row) != int(native) or any(
                    previous.get(k) != v for k, v in marker.items() if k != "attempt_id"
                ):
                    raise ProjectError(
                        "Conversion request identifier belongs to a different request."
                    )
                if row["result"] is None:
                    raise ProjectError("Conversion request may already have reached the provider.")
                return _verify_saved_result(db, previous, row)
            if native:
                _require_no_registered_claim(db, marker)
            totals = db.execute(
                "SELECT COUNT(*),COALESCE(SUM(length(marker)+COALESCE(length(result),0)),0) "
                "FROM registered_text_conversion_v1 WHERE project_id=?",
                (marker["project_id"],),
            ).fetchone()
            if totals[0] >= 2000 or totals[1] >= 64_000_000:
                raise ProjectError("Conversion request journal is full.")
            db.execute(
                "INSERT INTO registered_text_conversion_v1(project_id,operation_id,marker,native_mode) "
                "VALUES(?,?,?,?)",
                (marker["project_id"], operation_id, _encode(marker), int(native)),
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
            "WHERE project_id=? AND paid=1 AND native_mode=0",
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
    with project_write_lock(path), _native_journal_role(path, marker) as scoped:
        _check_owner(path, marker)
        verify_source()
        with cloud_research._transaction() as db:
            pending = db.execute(
                "SELECT * FROM registered_text_conversion_v1 WHERE project_id=? AND operation_id=?",
                (marker["project_id"], marker["operation_id"]),
            ).fetchone()
            if (
                pending is None
                or pending["marker"] != _encode(marker)
                or pending["result"] is not None
                or _native_mode(pending) != int(scoped)
                or (
                    _native_mode(pending) == 1
                    and (
                        paid
                        or cache_origin is not None
                        or marker["target"] != marker["source_format"]
                    )
                )
            ):
                raise ProjectError("Conversion request reservation changed.")
            if _native_mode(pending) == 1:
                _require_no_registered_claim(db, marker)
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


def _native_mode(row) -> int:
    keys = row.keys()
    mode = row["native_mode"] if "native_mode" in keys else 0
    if type(mode) is not int or mode not in (0, 1):
        raise ProjectError("Conversion journal route changed.")
    return mode


def _require_no_registered_claim(db, marker):
    workspace = cloud_workspaces.current()
    if workspace is None or workspace.verified_subject != marker["owner"]:
        raise ProjectError("Conversion workspace unavailable.")
    if (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='admitted_auxiliary_jobs_v1'"
        ).fetchone()
        and db.execute(
            "SELECT 1 FROM admitted_auxiliary_jobs_v1 WHERE workspace_id=? "
            "AND operation_id=? AND kind='text_conversion'",
            (workspace.workspace_id, marker["operation_id"]),
        ).fetchone()
    ):
        raise ProjectError("Conversion has conflicting registered execution evidence.")
    return workspace


def _native_provenance(marker):
    return {
        "provider": "openai",
        "model": marker["model"],
        "reasoning_effort": marker["effort"],
    }


def _native_usage(raw):
    usage = raw.get("usage")
    details = usage.get("input_tokens_details", {}) if isinstance(usage, dict) else {}
    incoming = usage.get("input_tokens") if isinstance(usage, dict) else None
    outgoing = usage.get("output_tokens") if isinstance(usage, dict) else None
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    if (
        type(incoming) is not int
        or type(outgoing) is not int
        or not 0 <= incoming <= 2**63 - 1
        or not 0 <= outgoing <= 2**63 - 1 - incoming
        or not isinstance(details, dict)
        or ("cached_tokens" in details and (type(cached) is not int or not 0 <= cached <= incoming))
    ):
        return None
    return [incoming, outgoing, cached]


def _hash(value):
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def _native_receipt_digest(marker, receipt, result_sha):
    return _hash(["native-conversion-v1", marker, receipt, result_sha])


def _native_settled(db, marker, receipt, *, historical):
    from sigma.provider_native_claims import _original_project_rows, _require_result_settlement

    workspace = _require_no_registered_claim(db, marker)
    claim_value = receipt["claim"]
    if receipt["funding"] == "personal":
        if claim_value is not None or receipt["settlement_sha"] is not None:
            raise ProjectError("Personal conversion cannot carry Sponsored liability.")
        return
    if receipt["funding"] != "sponsored" or not isinstance(claim_value, dict):
        raise ProjectError("Native conversion funding proof unavailable.")
    claim = cloud_research.NativeProjectClaimIdentity(**claim_value)
    if (claim.workspace_id, claim.owner, claim.project_id, claim.locator) != (
        workspace.workspace_id,
        marker["owner"],
        marker["project_id"],
        marker["locator"],
    ):
        raise ProjectError("Original conversion claim identity changed.")
    attempt = cloud_research.ProviderAttempt(
        claim.job_id,
        claim.call_id,
        marker["model"],
        native_funding="sponsored",
        native_project_claim=claim,
    )
    saved, job, call = _original_project_rows(
        db, attempt, historical_epoch=claim.epoch if historical else None
    )
    _require_result_settlement(saved, job, call)
    state, incoming, outgoing, _amount, cached = json.loads(saved["usage_json"])
    if (
        state != "usage_estimated"
        or receipt["usage"] != [incoming, outgoing, cached]
        or receipt["settlement_sha"] != saved["receipt_sha"]
        or db.execute(
            "SELECT COUNT(*) FROM native_project_claims_v1 WHERE workspace_id=? "
            "AND project_id=? AND locator=? AND fingerprint=?",
            (claim.workspace_id, claim.project_id, claim.locator, claim.fingerprint),
        ).fetchone()[0]
        != 1
    ):
        raise ProjectError("Original conversion settlement changed.")


def _verify_saved_result(db, marker, row):
    if (
        row["paid"] not in (0, 1)
        or not isinstance(row["result"], str)
        or hashlib.sha256(row["result"].encode()).hexdigest() != row["result_sha"]
    ):
        raise ProjectError("Conversion result checkpoint changed.")
    result = json.loads(row["result"])
    if _native_mode(row) == 0:
        _verify_result_proof(db, marker, result, row["paid"], row["cache_origin"])
        return result
    _require_no_registered_claim(db, marker)
    if marker["target"] == marker["source_format"]:
        if row["native_receipt"] is not None or row["native_receipt_sha"] is not None:
            raise ProjectError("Authored conversion receipt changed.")
        _verify_result_proof(db, marker, result, row["paid"], row["cache_origin"])
        return result
    if row["cache_origin"] is not None or not isinstance(row["native_receipt"], str):
        raise ProjectError("Native conversion receipt unavailable.")
    receipt = json.loads(row["native_receipt"])
    if (
        not isinstance(receipt, dict)
        or set(receipt)
        != {"funding", "claim", "settlement_sha", "usage", "wire_sha256", "response_sha256"}
        or receipt["funding"] not in ("personal", "sponsored")
        or row["paid"] != int(receipt["funding"] == "sponsored")
        or any(
            not isinstance(receipt[key], str) or not re.fullmatch(r"[0-9a-f]{64}", receipt[key])
            for key in ("wire_sha256", "response_sha256")
        )
        or row["native_receipt_sha"] != _native_receipt_digest(marker, receipt, row["result_sha"])
    ):
        raise ProjectError("Native conversion receipt changed.")
    _validate_result(marker, result, False)
    if _provenance(marker, result) != _native_provenance(marker):
        raise ProjectError("Native conversion result attribution changed.")
    _native_settled(db, marker, receipt, historical=True)
    return result


def _check_live_creator(browser: "BrowserAuthority", live: "FencedRole", marker) -> None:
    workspace = cloud_workspaces.current()
    principal = live.principal
    if (
        workspace is None
        or workspace.guest
        or not workspace.workspace_id
        or workspace.verified_subject != browser.owner
        or principal.subject != browser.owner
        or principal.subject != marker["owner"]
        or principal.role not in ("member", "admin")
        or not workspace.email
        or workspace.email.casefold() != principal.email.casefold()
        or marker["creator"] != principal.email.casefold()
    ):
        raise ProjectError("Verified conversion creator authorization changed.")


def replay_completed(path, operation_id, authored, verify_source, *, browser: "BrowserAuthority"):
    """Replay an exact authored conversion under live role, not current payer."""
    from sigma.provider_lifecycle import role_fence

    try:
        with project_write_lock(path, advance_revision=False), role_fence(browser) as live:
            _check_live_creator(browser, live, authored)
            _check_owner(path, authored)
            verify_source()
            database = cloud_research._database()
            if not database.exists():
                return None
            uri = database.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")
                if not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='registered_text_conversion_v1'"
                ).fetchone():
                    return None
                row = db.execute(
                    "SELECT * FROM registered_text_conversion_v1 WHERE project_id=? AND operation_id=?",
                    (authored["project_id"], operation_id),
                ).fetchone()
                if row is None:
                    return None
                marker = json.loads(row["marker"])
                _marker(marker)
                original = {
                    key: value
                    for key, value in marker.items()
                    if key
                    not in (
                        "operation_id",
                        "attempt_id",
                        "status",
                        "connection_id",
                        "family",
                        "model",
                        "effort",
                    )
                }
                if marker["operation_id"] != operation_id or original != authored:
                    raise ProjectError("Conversion request belongs to a different authored input.")
                if row["result"] is None:
                    raise ProjectError("Conversion request may already have reached the provider.")
                return _verify_saved_result(db, marker, row)
    except ProjectError:
        raise
    except (sqlite3.Error, OSError, TypeError, ValueError, KeyError, IndexError) as exc:
        raise ProjectError("Conversion historical proof could not be verified.") from exc


def complete_native(
    path: str,
    marker: dict[str, Any],
    mutate: Callable[[], dict[str, Any]],
    verify_source: Callable[[], None],
    *,
    attempt: cloud_research.ProviderAttempt | None,
    raw: dict[str, Any],
    payload: dict[str, Any],
    provenance: dict[str, Any],
):
    """Publish the existing server-owned conversion result once under original payer evidence."""
    from sigma.provider_lifecycle import role_fence
    from sigma.provider_managed_legacy import current_native_selection
    from sigma.provider_native_claims import _fingerprint

    _marker(marker)
    native = current_native_selection()
    if native is None or native.execution is None:
        raise ProjectError("Native conversion execution authority unavailable.")
    selected, browser = native.selected, native.browser
    if (
        native.execution.kind != "text_conversion"
        or native.execution.run_id != marker["operation_id"]
        or (native.project_id, native.path, browser.owner)
        != (marker["project_id"], path, marker["owner"])
        or selected.kind not in ("chatgpt", "chatgpt_sponsored")
        or selected.family != "openai"
        or marker["family"] != "openai"
        or (selected.connection_id, selected.model, selected.effort)
        != (marker["connection_id"], marker["model"], marker["effort"])
        or payload.get("model") != selected.model
        or payload.get("reasoning") != {"effort": selected.effort}
        or payload.get("stream") is not True
        or "max_output_tokens" in payload
        or not isinstance(raw, dict)
        or raw.get("status") != "completed"
        or raw.get("model") != selected.model
        or provenance != _native_provenance(marker)
        or marker["target"] == marker["source_format"]
    ):
        raise ProjectError("Native conversion result identity changed.")
    authored_input = payload.get("input")
    if (
        not isinstance(authored_input, list)
        or len(authored_input) != 1
        or not isinstance(authored_input[0], dict)
        or authored_input[0].get("role") != "user"
        or not isinstance(authored_input[0].get("content"), str)
        or hashlib.sha256(authored_input[0]["content"].encode()).hexdigest()
        != marker["input_sha256"]
    ):
        raise ProjectError("Native conversion authored input changed.")
    # Reuse the existing conversion's schema and Markdown normalization.
    # The receipt must describe the actual accepted body, not arbitrary text
    # supplied by a publisher after a successful but unrelated response.
    from sigma.text_conversion import Converted, _unwrap_redundant_numeric_math

    try:
        authored = json.loads(authored_input[0]["content"])
        if (
            authored["source_format"] != marker["source_format"]
            or authored["target_format"] != marker["target"]
            or hashlib.sha256(authored["text"].encode()).hexdigest() != marker["source_digest"]
        ):
            raise ProjectError("Native conversion source changed.")
        parts = [
            part
            for item in raw.get("output", [])
            if item.get("type") == "message"
            for part in item.get("content", [])
        ]
        texts = [part["text"] for part in parts if part.get("type") == "output_text"]
        if len(texts) != 1 or any(part.get("type") == "refusal" for part in parts):
            raise ProjectError("Native conversion terminal output unavailable.")
        converted = Converted.model_validate_json(texts[0])
        expected_body = converted.body
        if marker["target"] == "markdown":
            expected_body = _unwrap_redundant_numeric_math(expected_body, authored["text"])
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise ProjectError("Native conversion terminal output invalid.") from exc
    funding = "sponsored" if selected.kind == "chatgpt_sponsored" else "personal"
    with project_write_lock(path), role_fence(browser) as live:
        _check_live_creator(browser, live, marker)
        _check_owner(path, marker)
        verify_source()
        with cloud_research._transaction() as db:
            _schema(db)
            workspace = _require_no_registered_claim(db, marker)
            pending = db.execute(
                "SELECT * FROM registered_text_conversion_v1 WHERE project_id=? AND operation_id=?",
                (marker["project_id"], marker["operation_id"]),
            ).fetchone()
            if (
                pending is None
                or _native_mode(pending) != 1
                or pending["marker"] != _encode(marker)
                or pending["result"] is not None
                or pending["native_receipt"] is not None
                or pending["native_receipt_sha"] is not None
            ):
                raise ProjectError("Native conversion reservation changed.")
            claim_value, settlement_sha = None, None
            if funding == "sponsored":
                if (
                    attempt is None
                    or attempt.native_project_claim is None
                    or attempt.native_funding != "sponsored"
                    or not attempt.dispatched
                    or not attempt.settled
                    or attempt.model != marker["model"]
                ):
                    raise ProjectError("Original Sponsored conversion claim unavailable.")
                claim = attempt.native_project_claim
                expected = _fingerprint(
                    selected,
                    payload,
                    8000,
                    json.dumps(
                        [
                            workspace.workspace_id,
                            marker["project_id"],
                            marker["locator"],
                            asdict(native.execution),
                        ],
                        sort_keys=True,
                        separators=(",", ":"),
                        default=str,
                    ),
                )
                if claim.fingerprint != expected or (claim.job_id, claim.call_id) != (
                    attempt.job_id,
                    attempt.call_id,
                ):
                    raise ProjectError("Original Sponsored conversion claim changed.")
                saved = db.execute(
                    "SELECT receipt_sha FROM native_project_claims_v1 WHERE call_id=?",
                    (claim.call_id,),
                ).fetchone()
                if saved is None:
                    raise ProjectError("Original Sponsored conversion receipt unavailable.")
                claim_value = asdict(claim)
                settlement_sha = saved["receipt_sha"]
            elif attempt is not None:
                raise ProjectError("Personal conversion cannot use a paid claim.")
            receipt = {
                "funding": funding,
                "claim": claim_value,
                "settlement_sha": settlement_sha,
                "usage": _native_usage(raw),
                "wire_sha256": _hash(payload),
                "response_sha256": _hash(raw),
            }
            _native_settled(db, marker, receipt, historical=False)
            result = mutate()
            verify_source()
            _validate_result(marker, result, False)
            body = result["body"] if "body" in result else result[marker["target"]]["body"]
            if (
                _provenance(marker, result) != provenance
                or body != expected_body
                or ("body" in result and result["warnings"] != converted.warnings)
            ):
                raise ProjectError("Native conversion result attribution changed.")
            encoded = _encode(result)
            result_sha = hashlib.sha256(encoded.encode()).hexdigest()
            updated = db.execute(
                "UPDATE registered_text_conversion_v1 SET result=?,result_sha=?,paid=?,"
                "native_receipt=?,native_receipt_sha=? WHERE project_id=? AND operation_id=? "
                "AND marker=? AND native_mode=1 AND result IS NULL",
                (
                    encoded,
                    result_sha,
                    int(funding == "sponsored"),
                    _encode(receipt),
                    _native_receipt_digest(marker, receipt, result_sha),
                    marker["project_id"],
                    marker["operation_id"],
                    _encode(marker),
                ),
            )
            if updated.rowcount != 1:
                raise ProjectError("Native conversion publication changed.")
            return result
