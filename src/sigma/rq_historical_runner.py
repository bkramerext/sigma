"""Operator-local initial historical calibration driver.

No transport is implemented here. Only the existing one-use live ports may
dispatch after independent authorization, consent and physical binding checks.
"""

from __future__ import annotations

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sigma import chat, chatgpt_auth
from sigma import rq_bounded_admission as bounded
from sigma import rq_campaign_budget as campaign
from sigma import rq_live_calibration as live
from sigma import rq_local_empirical as local
from sigma.rq_architecture_profiles import profiles
from sigma.rq_general_case_protocol import validate_case_consent

Record = dict[str, Any]
VERSION = "rq-historical-run-v1"
CHECKPOINT_VERSION = "rq-historical-checkpoint-v1"


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("Historical calibration runner rejected")


def _ref(root: Path, reference: Record) -> bytes:
    _require(isinstance(reference, dict) and set(reference) == {"file", "sha256"})
    return local.read_artifact(root, reference["file"], reference["sha256"])


@contextmanager
def _exclusive_runner(root: Path) -> Iterator[None]:
    """Exclude concurrent bridge invocations without holding the journal lock."""
    fd = os.open(
        root / "historical-run.lock",
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
        0o600,
    )
    try:
        campaign._private_fd(fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _load(root: Path, checkout: Path, auth_sha: str) -> tuple[Record, Record]:
    manifest, artifacts = local.load_authorization(root, checkout, "authorization.json", auth_sha)
    local.validate_protocol(manifest, artifacts)
    protocol = artifacts["protocol"]
    _require(protocol["phase"] == "historical_calibration" and len(protocol["slots"]) == 8)
    allocations = artifacts["campaign"]["slots"]
    order = [slot["slot_id"] for slot in protocol["slots"]]
    _require(
        [slot["slot_id"] for slot in allocations[:8]] == order
        and all(slot["kind"] != "review" for slot in allocations[:8])
        and all(slot["kind"] == "review" for slot in allocations[8:])
    )
    return manifest, artifacts


def validate_output_name(root: Path, checkout: Path, auth_sha: str, name: str) -> None:
    """Do not let a report occupy an allocated or reserved runtime path."""
    root = local.private_root(root, checkout)
    _, artifacts = _load(root, checkout, auth_sha)
    reserved = {slot["slot_id"] for slot in artifacts["campaign"]["slots"]}
    reserved.update(("campaign-journal.json", "campaign-journal.json.lock", "historical-run.lock"))
    _require(
        Path(name).name == name
        and name not in ("", ".", "..")
        and name not in reserved
        and not name.startswith("checkpoint-")
        and not os.path.lexists(root / name)
    )


def _state(journal: Path, plan: Record) -> Record | None:
    if not os.path.lexists(journal):
        # A crash between exclusive lock creation and journal creation is ambiguous.
        _require(not os.path.lexists(journal.with_name(journal.name + ".lock")))
        return None
    campaign._verify_plan(plan, plan["sha256"])
    with campaign._locked(journal):
        return campaign._read(journal, plan["sha256"], plan)


def _summary(state: Record | None, plan: Record) -> Record:
    claims = state["claims"] if state is not None else {}
    treatments = [row["slot_id"] for row in plan["slots"] if row["kind"] != "review"]
    active = sum(not claim["terminal"] for claim in claims.values())
    completed = sum(
        identifier in claims and claims[identifier]["terminal"] for identifier in treatments
    )
    if state is None:
        status = "NOT_INITIALIZED"
    elif state["stopped"] or active:
        status = "FENCED_OR_ACTIVE"
    elif completed == len(treatments):
        status = "TREATMENTS_COMPLETE"
    else:
        status = "BETWEEN_SLOTS"
    return {
        "version": VERSION,
        "status": status,
        "planned_treatments": len(treatments),
        "claimed_treatments": sum(identifier in claims for identifier in treatments),
        "terminal_treatments": completed,
        "active_claims": active,
        "stopped": state is not None and state["stopped"],
        "scientific_result_accepted": False,
        "custody_authenticated": False,
    }


def historical_status(root: Path, checkout: Path, auth_sha: str) -> Record:
    """Read only; never initialize, resume, settle or dispatch."""
    root = local.private_root(root, checkout)
    _, artifacts = _load(root, checkout, auth_sha)
    plan = artifacts["campaign"]
    return _summary(_state(root / "campaign-journal.json", plan), plan)


def _context(
    root: Path,
    reference: Record,
    binding: Record,
    artifacts: Record,
    auth_raw: bytes,
    auth_sha: str,
    consent: Record,
) -> Record:
    sidecar = local._json(_ref(root, reference))
    _require(
        isinstance(sidecar, dict)
        and set(sidecar)
        == {
            "preview",
            "history_projection",
            "history_inventory",
            "access",
            "restore_receipt",
            "source",
            "custody",
        }
    )
    source = _ref(root, sidecar["source"])
    custody = _ref(root, sidecar["custody"])
    protocol = artifacts["protocol"]
    return {
        "preview": sidecar["preview"],
        "history_projection": sidecar["history_projection"],
        "history_inventory": sidecar["history_inventory"],
        "access": sidecar["access"],
        "restore_receipt": sidecar["restore_receipt"],
        "source_bytes": source,
        "custody_bytes": custody,
        "expected_history_sha256": binding["history_projection_sha256"],
        "expected_restore_sha256": binding["restore_sha256"],
        "credential_digest": binding["credential_digest"],
        "campaign_journal": str(root / "campaign-journal.json"),
        "protocol": protocol,
        "expected_protocol_sha256": protocol["sha256"],
        "cases": artifacts["cases"],
        "snapshots": artifacts["snapshots"],
        "reviewer_seed": protocol["reviewer_seed"],
        "authorization_bytes": auth_raw,
        "expected_authorization_sha256": auth_sha,
        "consent": consent,
        "campaign_plan": artifacts["campaign"],
        "expected_campaign_sha256": artifacts["campaign"]["sha256"],
    }


def _checkpoint(
    root: Path,
    reference: Record | None,
    auth_sha: str,
    spec_sha: str,
    completed: list[str],
) -> dict[str, str]:
    if not completed:
        _require(reference is None)
        return {}
    _require(reference is not None)
    assert reference is not None
    data = local._json(_ref(root, reference))
    _require(
        isinstance(data, dict)
        and set(data) == {"version", "authorization_sha256", "run_spec_sha256", "results"}
        and data["version"] == CHECKPOINT_VERSION
        and data["authorization_sha256"] == auth_sha
        and data["run_spec_sha256"] == spec_sha
        and isinstance(data["results"], dict)
        and set(data["results"]) == set(completed)
        and all(local._digest(value) for value in data["results"].values())
    )
    for identifier in completed:
        terminal = live.bind_terminal_live_result(
            root / identifier,
            expected_result_sha256=data["results"][identifier],
            expected_authorization_sha256=auth_sha,
        )
        _require(terminal["binding"]["review_eligible"] is True)
    return dict(data["results"])


async def run_historical_calibration(
    root: Path,
    checkout: Path,
    auth_sha: str,
    *,
    run_spec: Record,
    checkpoint: Record | None = None,
    max_slots: int = 8,
) -> Record:
    """Run the frozen treatment prefix, or continue after a verified checkpoint.

    The run-spec digest and authorization digest are separate independently
    retained commitments. A checkpoint is local evidence, not authenticated
    custody; the caller independently retains its digest before continuation.
    An ambiguous or consumed slot is never resumed or replaced.
    """
    root = local.private_root(root, checkout)
    _require(type(max_slots) is int and 1 <= max_slots <= 8)
    with _exclusive_runner(root):
        manifest, artifacts = _load(root, checkout, auth_sha)
        auth_raw = local.read_artifact(root, "authorization.json", auth_sha)
        _require(local._json(auth_raw) == manifest)
        spec = local._json(_ref(root, run_spec))
        _require(
            isinstance(spec, dict)
            and set(spec) == {"version", "authorization_sha256", "consent", "slots"}
            and spec["version"] == VERSION
            and spec["authorization_sha256"] == auth_sha
            and isinstance(spec["slots"], dict)
        )
        protocol, plan = artifacts["protocol"], artifacts["campaign"]
        order = [row["slot_id"] for row in protocol["slots"]]
        _require(set(spec["slots"]) == set(order))
        _require(
            all(
                isinstance(ref, dict) and set(ref) == {"file", "sha256"}
                for ref in spec["slots"].values()
            )
            and len({ref["file"] for ref in spec["slots"].values()}) == len(order)
        )
        validate_case_consent(
            protocol,
            protocol["sha256"],
            consent=spec["consent"],
            expected_authorization_sha256=auth_sha,
            expected_campaign_sha256=plan["sha256"],
        )
        bounded.require_integrated_ports()
        chat.require_local_supervisor_wire_transport()
        _require((await chatgpt_auth.preferences())["mode"] == "api_key")
        credential = bounded.credential_fingerprint(os.environ.get("OPENAI_API_KEY", "").strip())
        local.validate_manifest_roster(manifest, artifacts, root, credential)
        _require(
            all(
                os.environ.get(key) == value
                for key, value in profiles()["paired_control"].experiment_environment().items()
            )
        )
        journal = root / "campaign-journal.json"
        state = _state(journal, plan)
        claims = state["claims"] if state is not None else {}
        _require(
            state is None
            or (not state["stopped"] and all(row["terminal"] for row in claims.values()))
        )
        completed = order[: len(claims)]
        # A treatment driver must never consume or jump over review allocations.
        _require(set(claims) == set(completed))
        results = _checkpoint(root, checkpoint, auth_sha, run_spec["sha256"], completed)
        remaining = order[len(completed) :]
        # Validate every remaining sidecar and physical binding before any new claim.
        contexts: dict[str, Record] = {}
        for identifier in remaining:
            binding = artifacts["bindings"][identifier]
            context = _context(
                root,
                spec["slots"][identifier],
                binding,
                artifacts,
                auth_raw,
                auth_sha,
                spec["consent"],
            )
            live.validate_live_binding(binding, binding["sha256"], **context)
            live._validate_binding_roster(manifest, artifacts, journal, binding)
            directory = root / identifier
            if os.path.lexists(directory):
                live._private_directory(directory)
                _require(not any(directory.iterdir()))
            contexts[identifier] = context
        if not remaining:
            # Completed campaign can be inspected, not rerun.
            raise ValueError("Historical treatment roster already consumed")
        # Refuse known checkpoint collisions before any provider work.
        for count in range(len(completed) + 1, len(order) + 1):
            _require(not os.path.lexists(root / f"checkpoint-{count}.json"))
        if state is None:
            campaign.initialize(journal, plan, plan["sha256"])
        last_checkpoint: Record | None = None
        for identifier in remaining[:max_slots]:
            binding = artifacts["bindings"][identifier]
            context = contexts[identifier]
            directory = root / identifier
            if not os.path.lexists(directory):
                directory.mkdir(mode=0o700)
            if binding["arm"] == "unaided_single_model":
                result = await live.run_unaided_slot(
                    binding,
                    binding["sha256"],
                    journal=journal,
                    directory=directory,
                    validation=context,
                )
            else:
                _require(binding["arm"] == "paired_control")
                preview = context["preview"]
                result = await live.run_paired_slot(
                    binding,
                    binding["sha256"],
                    journal=journal,
                    directory=directory,
                    validation=context,
                    start_args={
                        "path": preview["project_path"],
                        "strategy_id": preview["strategy_ids"][0],
                        "strategy_ids": preview["strategy_ids"],
                        "idempotency_key": preview["idempotency_key"],
                        "expected_project_id": preview["project_id"],
                        "session_settings": preview["session_settings"],
                    },
                )
            digest = live._record_digest(result)
            terminal = live.bind_terminal_live_result(
                directory, expected_result_sha256=digest, expected_authorization_sha256=auth_sha
            )
            _require(terminal["binding"]["review_eligible"] is True)
            state = _state(journal, plan)
            _require(state is not None and not state["stopped"])
            assert state is not None
            results[identifier] = digest
            _require(set(state["claims"]) == set(results))
            data = {
                "version": CHECKPOINT_VERSION,
                "authorization_sha256": auth_sha,
                "run_spec_sha256": run_spec["sha256"],
                "results": dict(results),
            }
            name = f"checkpoint-{len(results)}.json"
            local.write_new(root, name, data)
            last_checkpoint = {"file": name, "sha256": live._record_digest(data)}
        return {**_summary(state, plan), "checkpoint": last_checkpoint}
