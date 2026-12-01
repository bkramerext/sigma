"""Private local empirical preflight. No transport, registration or launch authority."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import stat
import subprocess
from pathlib import Path
from typing import Any

VERSION = "rq-local-authorization-v1"
MAX_BYTES = 32 * 1024 * 1024


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("Private preflight rejected")


def _digest(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in "0123456789abcdef" for ch in value)
    )


def private_root(path: Path, checkout: Path) -> Path:
    _require(path.is_absolute() and path.resolve(strict=True) == path)
    _require(path.is_dir() and not path.is_relative_to(checkout.resolve()))
    info = path.stat()
    _require(info.st_uid == os.geteuid() and not info.st_mode & 0o077)
    return path


def read_artifact(root: Path, name: str, expected_sha256: str) -> bytes:
    _require(isinstance(name, str) and Path(name).name == name and name not in ("", ".", ".."))
    _require(_digest(expected_sha256))
    with os.fdopen(
        os.open(root / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        info = os.fstat(stream.fileno())
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid())
        _require(not info.st_mode & 0o077 and info.st_nlink == 1 and info.st_size <= MAX_BYTES)
        raw = stream.read(MAX_BYTES + 1)
    _require(len(raw) <= MAX_BYTES and hashlib.sha256(raw).hexdigest() == expected_sha256)
    return raw


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        _require(key not in result)
        result[key] = value
    return result


def _constant(value: str) -> None:
    raise ValueError("Invalid private JSON constant")


def _json(raw: bytes) -> Any:
    return json.loads(raw, object_pairs_hook=_unique, parse_constant=_constant)


def write_new(root: Path, name: str, value: Any) -> None:
    _require(Path(name).name == name and name not in ("", ".", ".."))
    raw = json.dumps(value, sort_keys=True, allow_nan=False).encode()
    _require(len(raw) <= MAX_BYTES)
    with os.fdopen(
        os.open(root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb"
    ) as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def load_authorization(
    root: Path, checkout: Path, manifest_name: str, expected_sha256: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Verify exact independently retained local bytes, not signer authenticity."""
    root = private_root(root, checkout)
    manifest = _json(read_artifact(root, manifest_name, expected_sha256))
    _require(isinstance(manifest, dict))
    _require(
        set(manifest)
        == {
            "version",
            "mode",
            "checkout_sha",
            "lock_sha256",
            "operator",
            "custodian",
            "approved_at",
            "credential_mode",
            "fallback",
            "retry_unknown",
            "protocol_sha256",
            "campaign_sha256",
            "artifacts",
        }
    )
    _require(manifest["version"] == VERSION and manifest["mode"] == "bounded_live")
    _require(manifest["credential_mode"] == "api_key")
    _require(manifest["fallback"] is False and manifest["retry_unknown"] is False)
    for key in ("operator", "custodian", "approved_at"):
        _require(isinstance(manifest[key], str) and bool(manifest[key].strip()))
    from datetime import datetime

    approval = datetime.fromisoformat(manifest["approved_at"])
    _require(approval.tzinfo is not None)
    for key in ("lock_sha256", "protocol_sha256", "campaign_sha256"):
        _require(_digest(manifest[key]))
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=checkout, text=True).strip()
    _require(head == manifest["checkout_sha"])
    _require(not subprocess.check_output(["git", "status", "--porcelain"], cwd=checkout).strip())
    _require(
        hashlib.sha256((checkout / "uv.lock").read_bytes()).hexdigest() == manifest["lock_sha256"]
    )
    references = manifest["artifacts"]
    _require(
        isinstance(references, dict)
        and set(references)
        == {
            "protocol",
            "cases",
            "snapshots",
            "campaign",
            "bindings",
            "custody",
            "review_plan",
            "pricing",
        }
    )
    artifacts: dict[str, Any] = {}
    filenames: set[str] = set()
    for key, reference in references.items():
        _require(isinstance(reference, dict) and set(reference) == {"file", "sha256"})
        _require(reference["file"] not in filenames)
        filenames.add(reference["file"])
        artifacts[key] = _json(read_artifact(root, reference["file"], reference["sha256"]))
    return manifest, artifacts


def validate_protocol(manifest: dict[str, Any], artifacts: dict[str, Any]) -> None:
    from sigma.rq_general_case_protocol import freeze_case_protocol

    protocol = artifacts["protocol"]
    expected = freeze_case_protocol(
        protocol["phase"],
        artifacts["cases"],
        snapshots=artifacts["snapshots"],
        reviewer_seed=protocol["reviewer_seed"],
    )
    _require(expected == protocol and expected["sha256"] == manifest["protocol_sha256"])
    # The actual consent must be independently retained and checked by the live
    # entrypoint; preflight does not fabricate one from manifest values.
    from sigma.rq_campaign_budget import freeze_campaign

    campaign = artifacts["campaign"]
    rebuilt = freeze_campaign(
        campaign["slots"],
        total_cost_nanos=campaign["total_cost_nanos"],
        total_calls=campaign["total_calls"],
        total_input=campaign["total_input"],
        total_output=campaign["total_output"],
    )
    _require(rebuilt == campaign and rebuilt["sha256"] == manifest["campaign_sha256"])
    expected_kinds = {
        row["slot_id"]: "comparator" if row["arm"] == "unaided_single_model" else "paired"
        for row in protocol["slots"]
    }
    observed_kinds = {
        row["slot_id"]: row["kind"] for row in campaign["slots"] if row["kind"] != "review"
    }
    _require(expected_kinds == observed_kinds)
    _require(any(row["kind"] == "review" for row in campaign["slots"]))


def validate_manifest_roster(
    manifest: dict[str, Any],
    artifacts: dict[str, Any],
    root: Path,
    credential_digest: str,
) -> None:
    """Cross-check the complete frozen roster, not custody authentication.

    The live runner must still rebuild the selected binding from actual
    restored records and raw source/access/custody bytes before dispatch.
    """
    from datetime import datetime

    from sigma.rq_benchmarks import freeze

    _require(_digest(credential_digest))
    protocol, campaign = artifacts["protocol"], artifacts["campaign"]
    bindings, custody = artifacts["bindings"], artifacts["custody"]
    pricing, review = artifacts["pricing"], artifacts["review_plan"]
    slots = protocol["slots"]
    by_slot = {slot["slot_id"]: slot for slot in slots}
    _require(isinstance(bindings, dict) and set(bindings) == set(by_slot))
    execution = [row for row in campaign["slots"] if row["kind"] != "review"]
    reviews = [row for row in campaign["slots"] if row["kind"] == "review"]
    _require([row["slot_id"] for row in execution] == [row["slot_id"] for row in slots])
    _require(
        isinstance(custody, dict)
        and set(custody) == {"version", "protocol_sha256", "custodian", "slot_commitments"}
        and custody["version"] == "rq-live-custody-v1"
        and custody["protocol_sha256"] == manifest["protocol_sha256"]
        and custody["custodian"] == manifest["custodian"]
        and isinstance(custody["slot_commitments"], dict)
        and set(custody["slot_commitments"]) == set(by_slot)
    )
    _require(
        isinstance(pricing, dict)
        and set(pricing) == {"version", "models", "reviewed_at"}
        and pricing["version"] == "rq-live-pricing-v1"
        and isinstance(pricing["models"], dict)
        and datetime.fromisoformat(pricing["reviewed_at"]).tzinfo is not None
    )
    _require(
        isinstance(review, dict)
        and set(review) == {"version", "protocol_sha256", "reviewers", "slots", "provider_mode"}
        and review["version"] == "rq-live-human-review-v1"
        and review["protocol_sha256"] == manifest["protocol_sha256"]
        and review["provider_mode"] == "human_only"
        and isinstance(review["reviewers"], list)
        and len(review["reviewers"]) >= 2
        and all(isinstance(x, str) and bool(x.strip()) for x in review["reviewers"])
        and len(set(review["reviewers"])) == len(review["reviewers"])
        and isinstance(review["slots"], dict)
        and bool(reviews)
        and set(review["slots"]) == {row["slot_id"] for row in reviews}
    )
    for row in reviews:
        assigned = review["slots"][row["slot_id"]]
        _require(
            isinstance(assigned, dict)
            and set(assigned) == {"binding_sha256", "reviewer_id"}
            and assigned["binding_sha256"] == row["binding_sha256"]
            and assigned["reviewer_id"] in review["reviewers"]
        )
    # Validate the actual treatment/reviewer allocation, not just matching
    # caller-supplied digests across the review plan and campaign.
    from sigma.rq_live_review import validate_review_allocations

    validate_review_allocations(protocol, review)
    custody_keys = (
        "history_projection_sha256",
        "restore_sha256",
        "source_snapshot_sha256",
        "custody_commitment_sha256",
        "starting_state_sha256",
        "access_sha256",
    )
    models: set[str] = set()
    physical: set[str] = set()
    matched: dict[tuple[Any, ...], tuple[Any, ...]] = {}
    for allocation in execution:
        identifier = allocation["slot_id"]
        slot, binding = by_slot[identifier], bindings[identifier]
        _require(
            isinstance(binding, dict)
            and binding["mode"] == "bounded_live"
            and binding["slot_id"] == identifier
            and binding["sha256"] == allocation["binding_sha256"]
            and freeze({k: v for k, v in binding.items() if k != "sha256"}) == binding["sha256"]
            and binding["limits"] == allocation["limits"]
            and binding["credential_digest"] == credential_digest
            and binding["campaign_journal"] == str(root / "campaign-journal.json")
            and binding["arm"] == slot["arm"]
            and binding["physical_slot_id"] not in physical
        )
        physical.add(binding["physical_slot_id"])
        for key in (
            "case_sha256",
            "starting_state_sha256",
            "source_snapshot_sha256",
            "access_sha256",
            "custody_commitment_sha256",
            "snapshot_sha256",
        ):
            if key in slot:
                _require(binding[key] == slot[key])
        _require(all(_digest(binding[key]) for key in custody_keys))
        _require(
            custody["slot_commitments"][identifier] == {key: binding[key] for key in custody_keys}
        )
        model = binding["model"]
        _require(isinstance(model, str) and bool(model.strip()))
        models.add(model)
        rates = pricing["models"][model]
        rate_keys = {"input_price_per_million", "output_price_per_million"}
        _require(isinstance(rates, dict) and set(rates) == rate_keys)
        for key in rate_keys:
            rate = rates[key]
            _require(
                type(rate) in (int, float)
                and math.isfinite(rate)
                and rate > 0
                and rate == binding["limits"][key]
            )
        pair = (slot["case_key"], slot["block"], slot.get("contrast"))
        match = (
            model,
            binding["reasoning_effort"],
            binding["limits"]["output_tokens_per_call"],
            binding["limits"]["input_price_per_million"],
            binding["limits"]["output_price_per_million"],
        )
        _require(matched.setdefault(pair, match) == match)
    _require(set(pricing["models"]) == models)


async def preflight(root: Path, checkout: Path, name: str, digest: str) -> dict[str, Any]:
    manifest, artifacts = load_authorization(root, checkout, name, digest)
    validate_protocol(manifest, artifacts)
    from sigma import chat, chatgpt_auth, rq_bounded_admission

    chat.require_local_supervisor_wire_transport()
    _require((await chatgpt_auth.preferences())["mode"] == "api_key")
    token = os.environ.get("OPENAI_API_KEY", "").strip()
    _require(bool(token))
    validate_manifest_roster(
        manifest, artifacts, root, rq_bounded_admission.credential_fingerprint(token)
    )
    _require(os.environ.get("SIGMA_RQ_BOUNDED_ARMS_ENABLED") != "1")
    return {
        "version": VERSION,
        "local_manifest_bytes_verified": True,
        "case_protocol_rebuilt": True,
        "credential_mode_checked": True,
        "provider_calls": 0,
        "launch_authorized": False,
        "custody_authenticated": False,
        "campaign_plan_rebuilt": True,
        "manifest_roster_cross_checked": True,
        "campaign_enforcement_verified": False,
        "status": "NO_GO_PENDING_LIVE_ADMISSION_AND_CAMPAIGN_VALIDATION",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--action",
        choices=(
            "preflight",
            "fixture-export",
            "fixture-agreement",
            "run-historical",
            "historical-status",
        ),
        default="preflight",
    )
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--run-spec")
    parser.add_argument("--run-spec-sha256")
    parser.add_argument("--checkpoint")
    parser.add_argument("--checkpoint-sha256")
    parser.add_argument("--max-slots", type=int, default=8)
    args = parser.parse_args(argv)
    try:
        checkout = Path(__file__).resolve().parents[2]
        if args.action == "preflight":
            report = asyncio.run(
                preflight(args.root, checkout, args.manifest, args.expected_sha256)
            )
        elif args.action in ("run-historical", "historical-status"):
            from sigma.rq_historical_runner import historical_status, run_historical_calibration

            root = private_root(args.root, checkout)
            _require(args.manifest == "authorization.json")
            _require(Path(args.out).name == args.out and args.out not in ("", ".", ".."))
            _require(not os.path.lexists(root / args.out))
            _require(
                args.out
                not in (
                    "campaign-journal.json",
                    "campaign-journal.json.lock",
                    "historical-run.lock",
                )
                and not args.out.startswith("checkpoint-")
            )
            if args.action == "historical-status":
                report = historical_status(root, checkout, args.expected_sha256)
            else:
                _require(bool(args.run_spec) and _digest(args.run_spec_sha256))
                _require(bool(args.checkpoint) == bool(args.checkpoint_sha256))
                checkpoint = (
                    {"file": args.checkpoint, "sha256": args.checkpoint_sha256}
                    if args.checkpoint
                    else None
                )
                report = asyncio.run(
                    run_historical_calibration(
                        root,
                        checkout,
                        args.expected_sha256,
                        run_spec={"file": args.run_spec, "sha256": args.run_spec_sha256},
                        checkpoint=checkpoint,
                        max_slots=args.max_slots,
                    )
                )
        else:
            from sigma.rq_matched_review import fixture_agreement, registered_fixture_export

            root = private_root(args.root, checkout)
            spec = _json(read_artifact(root, args.manifest, args.expected_sha256))
            if args.action == "fixture-export":
                report = registered_fixture_export(
                    spec["trials"], reviewer_seed=spec["reviewer_seed"]
                )
            else:
                report = fixture_agreement(**spec)
        write_new(args.root, args.out, report)
    except (Exception, KeyboardInterrupt) as exc:
        if args.action == "run-historical":
            parser.exit(
                2, "Historical runner stopped; retain journal and artifacts, do not retry.\n"
            )
        if isinstance(
            exc,
            (ValueError, TypeError, KeyError, OSError, RuntimeError, subprocess.SubprocessError),
        ):
            parser.exit(2, "Private preflight rejected; no launch or provider request.\n")
        raise
    return 2 if args.action == "preflight" else 0


if __name__ == "__main__":
    raise SystemExit(main())
