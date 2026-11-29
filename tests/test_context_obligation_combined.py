"""Required combined Wave 2 test; run explicitly on the integrated candidate.

No skip or fake lifecycle schema is permitted here. Standalone BLUE and GREEN
branches cannot both satisfy this contract until Coordinator combines them.
"""

from copy import deepcopy
from importlib import import_module

from sigma import research_sessions as sessions


def run() -> None:
    obligation_lifecycle = import_module("sigma.obligation_lifecycle")
    record = {"mode": "api_key", "model": "gpt-6.1-sol", "reasoning_effort": "high"}
    context = {
        "current_peer_access": {},
        "obligation_ledger": [{"obligation_id": "O1", "status": "blocked"}],
    }
    original = sessions._role_request_payload(record, "skeptic", {})
    modern = sessions._role_request_payload(
        {**record, "obligation_lifecycle_version": 1}, "skeptic", context
    )
    legacy = original["text"]["format"]["schema"]["$defs"]["ObligationReview"]["properties"]
    modern_schema = modern["text"]["format"]["schema"]
    review = modern_schema["$defs"]["ObligationReview"]["properties"]
    assert "depends_on" not in legacy
    assert "blocked" not in legacy["status"]["pattern"]
    assert "depends_on" in review
    assert "blocked" in review["status"]["pattern"]
    assert "context_requests" in modern_schema["properties"]
    assert "obligation_reviews" in modern_schema["properties"]
    assert "continuation_reviews" not in modern_schema["properties"]
    assert "blocked" in obligation_lifecycle.OPEN_STATES
    assert sessions._role_request_payload(record, "skeptic", {}) == original
    assert (
        sessions._role_request_payload(
            {**record, "obligation_lifecycle_version": 1}, "skeptic", deepcopy(context)
        )
        == modern
    )

    # A blocked source must be material even when its text is not relevant.
    artifacts = [
        {"id": "blocked-source", "claim_or_question": "Other", "method": "Original."},
        *[
            {"id": f"a{i}", "claim_or_question": "spectral boundary", "method": "Recent."}
            for i in range(40)
        ],
    ]
    selected, _ = sessions._select_context_artifacts(
        artifacts,
        "investigator",
        None,
        [{"status": "blocked", "source_artifact_ids": ["blocked-source"]}],
        query="spectral boundary",
    )
    assert "blocked-source" in {row["id"] for row in selected}
    print("PASS combined v3 context and GREEN lifecycle schema/materiality")


if __name__ == "__main__":
    run()
