"""Run the unchanged strict OpenAI replay with synthetic wire-digest evidence."""

import json
import os
from pathlib import Path
from unittest.mock import patch

import provider_replay as replay


def main() -> None:
    tapes: list[list[dict[str, str | int]]] = []
    encode = replay.encode_tape
    integrate = replay.run_integrations

    def capture(exchanges: list[replay.Exchange]) -> bytes:
        encoded = encode(exchanges)
        tapes.append(
            [
                {
                    "request_sha256": item.request_sha256,
                    "status": item.status,
                    "content_type": item.content_type,
                }
                for item in exchanges
            ]
        )
        return encoded

    async def integration_with_evidence(root: Path) -> None:
        # Record only already-validated synthetic integration tapes, not negative
        # transport-only test cases, credentials, raw prompts or responses.
        with patch.object(replay, "encode_tape", capture):
            await integrate(root)

    with patch.object(replay, "run_integrations", integration_with_evidence):
        replay.main()
    assert tapes, "No production synthetic replay tapes were captured"
    report = {
        "origin": "synthetic_fixture_only",
        "endpoint": replay.ENDPOINT,
        "tapes": tapes,
    }
    output = json.dumps(report, indent=2)
    destination = os.environ.get("SIGMA_INFERENCE_EVIDENCE")
    if destination:
        Path(destination).write_text(output + "\n", encoding="utf-8")
    print(f"PASS recorded wire digests from {len(tapes)} production replay tapes")


if __name__ == "__main__":
    main()
