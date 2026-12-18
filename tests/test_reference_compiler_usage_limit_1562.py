"""Regression: preserve provider usage-limit evidence without authorizing a replay."""

from sigma.research_reference_compiler import interrupted_reason, retry_plan


def test_streamed_chatgpt_usage_limit_interrupt_reason() -> None:
    reason = interrupted_reason(
        1, "ChatGPTProviderRejection", "subscription_sharing_usage_limit_exceeded"
    )
    assert "ChatGPT plan or app usage limit reached" in reason
    assert "subscription_sharing_usage_limit_exceeded" in reason
    assert "settlement remains uncertain" in reason
    assert "Not retried" in reason
    assert "separate from SIGMA's sponsored-dollar allowance" in reason
    assert retry_plan(
        attempt_number=1,
        http_status=200,
        validation_failure=None,
        usage_status="unknown",
        billing_settled=False,
        provider_error_code=None,
    ) == ("uncertain_delivery_or_billing", 0.0)


def test_unclassified_compiler_interruption_keeps_original_message() -> None:
    assert interrupted_reason(2, "ChatGPTProviderRejection", "other_error") == (
        "Reference compilation delivery, usage or settlement uncertain "
        "on attempt 2 (ChatGPTProviderRejection). Not retried; "
        "the original frozen references remain available."
    )
