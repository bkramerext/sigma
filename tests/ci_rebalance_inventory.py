"""Executable inventory guard for the explicitly authorized CI redistribution.

The baseline Git blob digests refer to main 43b44f80. Undo only the reviewed
assignment/timing edits; the result must byte-match the original workflows.
Intentional future command changes require an explicit inventory revision.
"""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def _replace_once(text: str, before: str, after: str) -> str:
    assert text.count(before) == 1, before
    return text.replace(before, after)


def _blob_digest(text: str) -> str:
    data = text.encode("utf-8")
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _restore_mailbox_push_filter(text: str) -> str:
    # #1366: reverse only the approved six-mailbox push filter, leaving
    # pull_request, manual dispatch and all job definitions byte-identical.
    return _replace_once(
        text,
        "    branches: [main]\n"
        "    # Mailbox-only direct pushes contain no implementation changes. PRs still run every check.\n"
        "    paths-ignore:\n"
        "      - 'messages/blue.txt'\n"
        "      - 'messages/cyan.txt'\n"
        "      - 'messages/green.txt'\n"
        "      - 'messages/magenta.txt'\n"
        "      - 'messages/red.txt'\n"
        "      - 'messages/yellow.txt'\n",
        "    branches: [main]\n",
    )


def _restore_workflow(text: str, kind: str, inventory: dict) -> str:
    seen_owners = set()
    seen_timing = set()
    blocks = re.split(r"(?=^      - (?:name: |uses:))", text, flags=re.MULTILINE)
    for index, block in enumerate(blocks):
        match = re.match(r"      - name: (.+)\n", block)
        if not match:
            continue
        name = match[1]
        if name in inventory[kind]:
            assert name not in seen_owners, name
            seen_owners.add(name)
            owner = inventory[kind][name]
            if kind == "core":
                block = _replace_once(block, f"matrix.shard == '{owner}'", "matrix.shard == '6'")
            else:
                block = _replace_once(
                    block,
                    f"matrix.group == '{owner['after']}'",
                    f"matrix.group == '{owner['before']}'",
                )
        if name in inventory["timed"][kind] and not (
            kind == "core" and name == "Install locked dependencies" and name in seen_timing
        ):
            assert name not in seen_timing, name
            seen_timing.add(name)
            timing = inventory["timed"][kind][name]
            line = (
                "        shell: bash scripts/ci_timed_step.sh "
                f"{timing['mode']} {timing['label']} {{0}}\n"
            )
            original = "        shell: bash\n" if timing["mode"] == "strict" else ""
            block = _replace_once(block, line, original)
        blocks[index] = block
    assert seen_owners == set(inventory[kind])
    assert seen_timing == set(inventory["timed"][kind])
    restored = "".join(blocks)
    if kind == "core":
        # #1099: reverse exactly the three approved new native registrations.
        # Their complete names, shards, timing labels and commands are checked;
        # any omission, relocation or other workflow edit still fails the guard.
        source_material_steps = (
            "      - name: Mandatory mid-session Source Material Resume trajectories\n"
            "        if: ${{ always() && matrix.shard == '5' }}\n"
            "        shell: bash scripts/ci_timed_step.sh default mandatory-mid-session-source-resume {0}\n"
            "        run: uv run --locked --no-sync python tests/test_mid_session_source_resume.py\n"
            "      - name: Mandatory versioned source permission and archive integrity\n"
            "        if: ${{ always() && matrix.shard == '3' }}\n"
            "        shell: bash scripts/ci_timed_step.sh default mandatory-source-version-permissions {0}\n"
            "        run: uv run --locked --no-sync python tests/test_source_quality_projection.py\n"
            "      - name: Mandatory mid-session Source Material lineage and transfer\n"
            "        if: ${{ always() && matrix.shard == '3' }}\n"
            "        shell: bash scripts/ci_timed_step.sh default mandatory-mid-session-source-lineage {0}\n"
            "        run: uv run --locked --no-sync python tests/test_mid_session_source_lineage.py\n"
        )
        following = "      - name: Mandatory targeted context selection\n"
        restored = _replace_once(restored, source_material_steps + following, following)
        restored = _replace_once(
            restored,
            "          path: |\n"
            "            ${{ runner.temp }}/sigma-test-timing.json\n"
            "            ${{ runner.temp }}/sigma-ci-step-timing.jsonl\n",
            "          path: ${{ runner.temp }}/sigma-test-timing.json\n",
        )
    else:
        restored = _replace_once(
            restored,
            "Browser acceptance (${{ matrix.group }}/4)",
            "Browser acceptance (${{ matrix.group }}/3)",
        )
        restored = _replace_once(restored, "group: ['1', '2', '3', '4']", "group: ['1', '2', '3']")
        restored = _replace_once(
            restored,
            "Require all four browser groups to pass",
            "Require all three browser groups to pass",
        )
        # #1044: reverse only the authorized Project Types proxy wiring.
        restored = _replace_once(
            restored,
            "          export SIGMA_API_TARGET=http://127.0.0.1:8026\n",
            "",
        )
        restored = _replace_once(
            restored,
            " && curl -fsS http://127.0.0.1:5173/api/project-types >/dev/null; then break; fi",
            "; then break; fi",
        )
        restored = _replace_once(
            restored,
            "          curl -fsS http://127.0.0.1:5173/api/project-types >/dev/null\n",
            "",
        )
        path = "            ${{ runner.temp }}/sigma-ci-step-timing.jsonl\n"
        assert restored.count(path) == 2
        restored = restored.replace(path, "")
    return restored


def check_ci_rebalance_inventory() -> None:
    inventory = json.loads(_read("tests/ci_rebalance_inventory.json"))
    assert len(inventory["core"]) == 21
    assert len(inventory["browser"]) == 16
    assert set(inventory["core"].values()) == set(range(1, 9))
    assert {owner["after"] for owner in inventory["browser"].values()} == set(range(1, 5))
    for kind, path in (
        ("core", ".github/workflows/verify.yml"),
        ("browser", ".github/workflows/browser-verification.yml"),
    ):
        # #1108: pin the reviewed production dispatch and independently
        # reverse the complete preserved serial recipe to the original baseline.
        production = _restore_mailbox_push_filter(_read(path))
        if kind == "core":
            # #1341: reverse the exact registered rewind boundary step.
            rewind_boundary = (
                "      - name: Mandatory registered paper rewind boundary\n"
                "        if: ${{ always() && matrix.shard == '8' }}\n"
                "        shell: bash scripts/ci_timed_step.sh default "
                "mandatory-registered-paper-rewind-boundary {0}\n"
                "        run: uv run --locked --no-sync python "
                "tests/test_registered_paper_rewind_preview_1341.py\n"
            )
            following_rewind = "      - name: Mandatory auxiliary funding portability\n"
            production = _replace_once(
                production, rewind_boundary + following_rewind, following_rewind
            )
            # #1341: reverse the exact unknown-liability acceptance step.
            unknown_liability = (
                "      - name: Mandatory registered paper unknown liability\n"
                "        if: ${{ always() && matrix.shard == '8' }}\n"
                "        shell: bash scripts/ci_timed_step.sh default "
                "mandatory-registered-paper-unknown-liability {0}\n"
                "        run: uv run --locked --no-sync python "
                "tests/test_registered_paper_unknown_charge_1341.py\n"
            )
            following_unknown = "      - name: Mandatory auxiliary funding portability\n"
            production = _replace_once(
                production, unknown_liability + following_unknown, following_unknown
            )
            # #1341: reverse the approved registered paper race step first,
            # checking exact command, shard, timing and adjacency.
            paper_race = (
                "      - name: Mandatory registered paper policy race\n"
                "        if: ${{ always() && matrix.shard == '8' }}\n"
                "        shell: bash scripts/ci_timed_step.sh default "
                "mandatory-registered-paper-policy-race {0}\n"
                "        run: uv run --locked --no-sync python "
                "tests/test_registered_paper_policy_race_1341.py\n"
            )
            following_race = "      - name: Mandatory auxiliary funding portability\n"
            production = _replace_once(production, paper_race + following_race, following_race)
            # #1341: reverse only the exact approved mandatory offline composition step.
            # Its command, shard and placement remain guarded by the historical digest.
            composition = (
                "      - name: Mandatory offline provider API composition\n"
                "        if: ${{ always() && matrix.shard == '8' }}\n"
                "        shell: bash scripts/ci_timed_step.sh default "
                "mandatory-offline-provider-api-composition {0}\n"
                "        run: uv run --locked --no-sync python "
                "tests/test_provider_api_composition_1341.py\n"
            )
            following_composition = "      - name: Mandatory auxiliary funding portability\n"
            production = _replace_once(
                production, composition + following_composition, following_composition
            )
            # #752: reverse exactly the authorized additional mandatory step,
            # preserving the reviewed parallel activation digest and baseline.
            previous = (
                "        run: uv run --locked --no-sync python "
                "tests/test_mid_session_source_resume.py\n"
            )
            discovery = (
                "      - name: Mandatory offline scholarly metadata discovery\n"
                "        if: ${{ always() && matrix.shard == '5' }}\n"
                "        shell: bash scripts/ci_timed_step.sh default "
                "mandatory-literature-discovery {0}\n"
                "        run: uv run --locked --no-sync python tests/test_literature_discovery.py\n"
            )
            following = (
                "      - name: Mandatory versioned source permission and archive integrity\n"
            )
            production = _replace_once(
                production, previous + discovery + following, previous + following
            )
        assert _blob_digest(production) == inventory["parallel_activation_1108"][kind], kind
        serial_path = f"tests/ci_{kind}_serial_workflow.yml"
        serial = _read(serial_path)
        if kind == "browser":
            # #1612: reverse only the approved Session download regression at its
            # reviewed location. All historical commands and digests stay intact.
            before_download = (
                "          uv run --with playwright python browser_checks/save_as_contract.py\n"
            )
            download_fixture = (
                "          # Exercise the real Session header download and stop/resume against the same offline API.\n"
                "          SIGMA_PAUSED_UI=http://127.0.0.1:5173 "
                "SIGMA_PAUSED_FIXTURE=http://127.0.0.1:8001 uv run --with playwright "
                "python browser_checks/paused_session_clarity.py\n"
            )
            after_download = (
                "      # Upload failures must remain release-blocking. A single retry handles\n"
            )
            serial = _replace_once(
                serial,
                before_download + download_fixture + after_download,
                before_download + after_download,
            )
            # #1586: reverse only the newly registered draft browser fixture.
            before_draft = "          uv run --with playwright python browser_checks/direct_key_settings_1576.py\n"
            draft_fixture = (
                "          # Unmounted reversible key-draft dialog and original status recovery.\n"
                "          uv run --with playwright python browser_checks/provider_key_draft_dialog_1586.py\n"
            )
            after_draft = "          # Gemini OAuth busy recovery, project discovery and staged Model/Thinking.\n"
            serial = _replace_once(
                serial, before_draft + draft_fixture + after_draft, before_draft + after_draft
            )
            # #1461: reverse only the direct-key browser fixture at its
            # reviewed position, preserving all historical digest checks.
            before_key = (
                "          uv run --with playwright python browser_checks/dual_pmt_settings.py\n"
            )
            key_fixture = (
                "          # Real direct-key method/slot and credential-generation UI acceptance.\n"
                "          uv run --with playwright python browser_checks/direct_key_settings_1576.py\n"
            )
            after_key = "          # Gemini OAuth busy recovery, project discovery and staged Model/Thinking.\n"
            serial = _replace_once(
                serial, before_key + key_fixture + after_key, before_key + after_key
            )
            # #1537: reverse the exact two new acceptance commands first.
            # Both adjacency guards retain the original serial recipe digest.
            before_settings = (
                "          uv run --with playwright python "
                "browser_checks/provider_session_generation.py\n"
            )
            settings = (
                "          # Actual two-slot settings UI with independent offline CAS readbacks.\n"
                "          uv run --with playwright python browser_checks/dual_pmt_settings.py\n"
                "          # Gemini OAuth busy recovery, project discovery and staged Model/Thinking.\n"
                "          uv run --with playwright python browser_checks/gemini_recovery.py\n"
            )
            after_settings = (
                "      - name: Obligation recovery and public legal pages browser acceptance\n"
            )
            serial = _replace_once(
                serial,
                before_settings + settings + after_settings,
                before_settings + after_settings,
            )
            before_transcript = "          uv run --with playwright python browser_checks/transcript_reconciliation.py\n"
            transcript = (
                "          # Saved PMT and versioned Brainstorm projection, real reader, no provider.\n"
                "          uv run --with playwright python browser_checks/dual_pmt_transcript.py\n"
            )
            after_transcript = (
                "          uv run --with playwright python browser_checks/project_email.py\n"
            )
            serial = _replace_once(
                serial,
                before_transcript + transcript + after_transcript,
                before_transcript + after_transcript,
            )
            # #1532: reverse only the exact added provider generation fixture.
            # Keep the approved historical browser digest and verify placement.
            before = (
                "          uv run --with playwright python "
                "browser_checks/pane_collapse_autosave.py\n"
            )
            addition = (
                "          # Provider React context, receipt and dialog generation fences.\n"
                "          uv run --with playwright python "
                "browser_checks/provider_session_generation.py\n"
            )
            following = (
                "      - name: Obligation recovery and public legal pages browser acceptance\n"
            )
            serial = _replace_once(serial, before + addition + following, before + following)
        original = _restore_workflow(serial, kind, inventory)
        assert _blob_digest(original) == inventory["baseline"][kind], kind
    ruff = _restore_mailbox_push_filter(_read(".github/workflows/ruff.yml"))
    assert _blob_digest(ruff) == inventory["baseline"]["ruff"]
    # #1100: reverse the two normal owner changes before earlier rounds.
    tooling = _read("src/sigma/tooling.py")
    # #1496: reverse only the approved setup configuration validation hook.
    # Preserve the historical test-command inventory and baseline digest.
    setup_validation = (
        '    if command == "setup":\n'
        "        from sigma.setup_configuration import prepare_local_setup\n"
        "\n"
        "        if not prepare_local_setup(ROOT):\n"
        "            return 2\n"
        "        install_zstd = _zstd_setup_steps()\n"
    )
    tooling = _replace_once(
        tooling,
        setup_validation,
        '    if command == "setup":\n        install_zstd = _zstd_setup_steps()\n',
    )
    # #1246: reverse exactly the new audit test and its shard-1 ownership.
    # Keep the original command inventory digest and historical moves intact.
    tooling = _replace_once(
        tooling,
        '            [*python, "python", "tests/test_publication_audit.py"],\n',
        "",
    )
    tooling = _replace_once(
        tooling,
        '                    "tests/test_publication_audit.py",\n',
        "",
    )
    # #1317: reverse only the added local Report font setup, preserving the
    # historical compression setup invariant and baseline digest.
    tooling = _replace_once(
        tooling,
        '            if sys.platform == "darwin":\n'
        "                steps.append(\n"
        '                    ["uv", "run", "--locked", "--no-sync", "python", "-m", "sigma.report_fonts"]\n'
        "                )\n",
        "",
    )
    # #1109: reverse only the exact approved local codec provisioning block.
    # Keep the original baseline digest and all other command guards unchanged.
    compression_setup = (
        '        if os.environ.get("CI") != "true":\n'
        "            steps.extend(\n"
        "                [\n"
        '                    ["uv", "sync", "--locked", "--group", "dev", "--extra", "context-compression"],\n'
        "                    [\n"
        '                        "uv",\n'
        '                        "run",\n'
        '                        "--locked",\n'
        '                        "--no-sync",\n'
        '                        "python",\n'
        '                        "-c",\n'
        '                        \'import tiktoken; assert tiktoken.get_encoding("o200k_base").encode_ordinary("test")\',\n'
        "                    ],\n"
        "                ]\n"
        "            )\n"
    )
    tooling = _replace_once(tooling, compression_setup, "")
    round_1100 = inventory["normal_rebalance_1100"]
    sage = round_1100["tests/sage_execution.py"]
    tooling = _replace_once(
        tooling,
        '            elif "tests/research_sessions_part2.py" in step or '
        f'"tests/sage_execution.py" in step:\n                owner = {sage["after"]}',
        '            elif "tests/research_sessions_part2.py" in step:\n'
        "                owner = 5\n"
        f'            elif "tests/sage_execution.py" in step:\n                owner = {sage["before"]}',
    )
    split = round_1100["tests/research_sessions_part3b.py"]
    tooling = _replace_once(
        tooling,
        f"                owner = {split['after']} if extra_half_b else 6",
        f"                owner = {split['before']} if extra_half_b else 6",
    )
    tooling = _replace_once(
        tooling,
        '            elif "tests/sage_execution.py" in step:\n'
        "                owner = 8\n"
        '            elif "tests/research_sessions_part4.py" in step:\n'
        "                owner = 4",
        '            elif "tests/sage_execution.py" in step:\n                owner = 1',
    )
    for filename, move in inventory["normal_rebalance_1033"].items():
        owner = move["after"]
        previous = move["before"]
        replacement = (
            f'            elif "{filename}" in step:\n                owner = {previous}\n'
            if move["prior_override"]
            else ""
        )
        tooling = _replace_once(
            tooling,
            f'            elif "{filename}" in step:\n                owner = {owner}\n',
            replacement,
        )
    # Expand equivalent Ruff-consolidated conditions before reversing ownership.
    for first, second, owner in (
        ("tests/project_settings.py", "tests/test_sample_copies.py", 3),
        ("tests/cloud_auth_part2.py", "tests/papers_part1.py", 5),
        ("tests/recents.py", "tests/storage.py", 2),
    ):
        tooling = _replace_once(
            tooling,
            f'            elif "{first}" in step or "{second}" in step:\n'
            f"                owner = {owner}\n",
            f'            elif "{first}" in step:\n                owner = {owner}\n'
            f'            elif "{second}" in step:\n                owner = {owner}\n',
        )
    round_six = inventory["normal_rebalance_round6"]
    filenames = "".join(f'                    "{name}",\n' for name in round_six)
    prefix = "            elif any(\n                filename in step\n                for filename in (\n"
    suffix = "                )\n            ):\n                owner = 1\n"
    tooling = _replace_once(tooling, prefix + filenames + suffix, "")
    for filename, move in inventory["normal_rebalance_1020"].items():
        tooling = _replace_once(
            tooling,
            f'            elif "{filename}" in step:\n                owner = {move["after"]}\n',
            "",
        )
    for filename, move in inventory["normal_rebalance_round4"].items():
        owner = move["after"]
        previous = move["before"]
        replacement = (
            f'            elif "{filename}" in step:\n                owner = {previous}\n'
            if move["prior_override"]
            else ""
        )
        tooling = _replace_once(
            tooling,
            f'            elif "{filename}" in step:\n                owner = {owner}\n',
            replacement,
        )
    for round_name in ("normal_rebalance_round2", "normal_rebalance_round3"):
        for filename, move in inventory[round_name].items():
            owner = move["after"]
            tooling = _replace_once(
                tooling,
                f'            elif "{filename}" in step:\n                owner = {owner}\n',
                "",
            )
    # The mandatory editorial core suite is part of the local full-test
    # inventory; reverse that addition for the historical baseline digest.
    tooling = _replace_once(
        tooling,
        '            [*python, "python", "tests/test_paper_editorial_revision.py"],\n',
        "",
    )
    # #1310: reverse exactly the standalone provider-free benchmark registration.
    tooling = _replace_once(
        tooling,
        '            [*python, "python", "tests/prose_benchmarks.py"],\n',
        "",
    )
    assert _blob_digest(tooling) == inventory["baseline"]["tooling"]

    # The wrapper must not mask failing scripts or change shell/trap semantics.
    with TemporaryDirectory() as directory:
        root = Path(directory)
        summary = root / "summary"
        env = {**os.environ, "RUNNER_TEMP": directory, "GITHUB_STEP_SUMMARY": str(summary)}
        fixture = root / "fixture.sh"
        fixture.write_text("trap 'echo cleanup' EXIT\nfalse | true\necho passed\n")
        for mode, expected in (("default", 0), ("strict", 1)):
            result = subprocess.run(
                ["bash", str(ROOT / "scripts/ci_timed_step.sh"), mode, mode, str(fixture)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == expected, result
            assert "cleanup" in result.stdout
            assert ("passed" in result.stdout) == (expected == 0)
        rows = [
            json.loads(line)
            for line in (root / "sigma-ci-step-timing.jsonl").read_text().splitlines()
        ]
        assert [row["exit_code"] for row in rows] == [0, 1]
        assert all(row["duration_seconds"] >= 0 for row in rows)
        assert "strict:" in summary.read_text()


if __name__ == "__main__":
    check_ci_rebalance_inventory()
