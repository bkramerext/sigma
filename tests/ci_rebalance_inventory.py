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
        production = _read(path)
        if kind == "core":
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
            stabilization_matrix = (
                "      # PR stabilization for this branch is scoped to Parts 3-5; "
                "normal runs retain the full matrix.\n"
                "      matrix:\n"
                "        shard: ${{ github.event_name == 'pull_request' && "
                "github.event.pull_request.head.ref == "
                "'fix/blue-1286-editorial-lifecycle' && fromJSON('[\"3\",\"4\",\"5\"]') "
                "|| fromJSON('[\"1\",\"2\",\"3\",\"4\",\"5\",\"6\",\"7\",\"8\"]') }}\n"
            )
            canonical_matrix = (
                "      matrix:\n"
                "        shard: [\"1\", \"2\", \"3\", \"4\", \"5\", \"6\", \"7\", \"8\"]\n"
            )
            production = _replace_once(production, stabilization_matrix, canonical_matrix)
            real_pdf_overlay = (
                "  real-paper-pdf:\n"
                "    if: ${{ github.event_name != 'pull_request' || "
                "github.event.pull_request.head.ref != "
                "'fix/blue-1286-editorial-lifecycle' }}\n"
                "    name: Two-creator real PDF acceptance\n"
            )
            real_pdf_canonical = (
                "  real-paper-pdf:\n"
                "    name: Two-creator real PDF acceptance\n"
            )
            production = _replace_once(production, real_pdf_overlay, real_pdf_canonical)
        else:
            browser_overlay = (
                "  browser:\n"
                "    if: ${{ github.event_name != 'pull_request' || "
                "github.event.pull_request.head.ref != "
                "'fix/blue-1286-editorial-lifecycle' }}\n"
                "    name: Browser acceptance (${{ matrix.group }}/4)\n"
            )
            browser_canonical = (
                "  browser:\n"
                "    name: Browser acceptance (${{ matrix.group }}/4)\n"
            )
            production = _replace_once(production, browser_overlay, browser_canonical)
            browser_gate_overlay = (
                "  browser-gate:\n"
                "    name: Browser acceptance\n"
                "    if: ${{ always() && (github.event_name != 'pull_request' || "
                "github.event.pull_request.head.ref != "
                "'fix/blue-1286-editorial-lifecycle') }}\n"
            )
            browser_gate_canonical = (
                "  browser-gate:\n"
                "    name: Browser acceptance\n"
                "    if: ${{ always() }}\n"
            )
            production = _replace_once(production, browser_gate_overlay, browser_gate_canonical)
        assert _blob_digest(production) == inventory["parallel_activation_1108"][kind], kind
        serial_path = f"tests/ci_{kind}_serial_workflow.yml"
        original = _restore_workflow(_read(serial_path), kind, inventory)
        assert _blob_digest(original) == inventory["baseline"][kind], kind
    ruff_overlay = (
        "  ruff:\n"
        "    if: ${{ github.event_name != 'pull_request' || "
        "github.event.pull_request.head.ref != "
        "'fix/blue-1286-editorial-lifecycle' }}\n"
        "    name: Ruff check and format\n"
    )
    ruff_canonical = (
        "  ruff:\n"
        "    name: Ruff check and format\n"
    )
    ruff = _replace_once(_read(".github/workflows/ruff.yml"), ruff_overlay, ruff_canonical)
    assert _blob_digest(ruff) == inventory["baseline"]["ruff"]
    # #1100: reverse the two normal owner changes before earlier rounds.
    tooling = _read("src/sigma/tooling.py")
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
    # #1289: the mandatory provider-free editorial suite is now part of
    # the local full-test command inventory. Remove only this reviewed addition
    # before checking the unchanged CI-rebalance baseline.
    tooling = _replace_once(
        tooling,
        '            [*python, "python", "tests/test_paper_editorial_revision.py"],\n',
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
