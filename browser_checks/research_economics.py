"""Synthetic read-model browser fixture for the existing Outcome Metrics surface."""

from urllib.parse import urlsplit

from playwright.sync_api import Page, expect


def fixture_economics():
    def measure(total, subtotal, count):
        return {"total": total, "known_subtotal": subtotal, "reported_attempts": count}

    partial = {
        "attempts": 2,
        "inventory_complete": True,
        "input_tokens": measure(17, 17, 2),
        "cached_input_tokens": measure(None, 0, 1),
        "output_tokens": measure(None, 5, 1),
        "reasoning_tokens": measure(None, 0, 1),
        "api_rate_equivalent_usd": measure(None, 0.002, 1),
    }
    complete = {
        **partial,
        "attempts": 1,
        "input_tokens": measure(0, 0, 1),
        "output_tokens": measure(5, 5, 1),
        "api_rate_equivalent_usd": measure(0.002, 0.002, 1),
    }
    dimensions = (
        "objective_alignment",
        "originality",
        "substantive_advancement",
        "evidence_validation",
        "research_health",
    )
    timeline = [
        {
            "strategy_id": strategy,
            "cycle": cycle,
            "committed": score is not None,
            "status": "completed" if score is not None else "failed",
            "scores": dict.fromkeys(dimensions, score),
            "latch": None,
        }
        for strategy, cycle, score in (
            ("alpha", 1, 10),
            ("alpha", 2, None),
            ("alpha", 3, 8),
            ("alpha", 4, 7),
            ("beta", 1, 0),
        )
    ]
    return {
        "version": 1,
        "definitions": {"price_basis": "Synthetic historical API rate fixture"},
        "session": partial,
        "roles": [{"role": "investigator", **complete}, {"role": "skeptic", **partial}],
        "strategies": [{"strategy_id": "alpha", **partial}],
        "turns": [{"role": "skeptic", "strategy_id": "alpha", "cycle": 2, **partial}],
        "unattributed_usage": {"strategy": partial},
        "supervisor_timeline": timeline,
        "advisory": {
            "state": "review_possible_diminishing_returns",
            "recorded_blockers": [{"kind": "evidence", "code": "missing_basis", "source_id": "f1"}],
            "provider_limit_categories": {"rate_limit": 1},
            "automatic_stop": False,
        },
        "attempts": [
            {
                "role": "skeptic",
                "strategy_id": "alpha",
                "cycle": 2,
                "receipt": "confirmed",
                "status": "failed",
                "attempt_status": "unknown",
                "usage_status": "partial",
                "input_tokens": 17,
                "automatic_retry_of": "attempt-1",
            }
        ],
    }


def install_economics_fixture(page: Page, session_id: str) -> None:
    # Only substitute the synthetic saved projection at the actual GET seam.
    # The production application, existing disclosure and real browser remain intact.
    def intercept(route):
        response = route.fetch()
        payload = response.json()
        for session in payload["sessions"]:
            if session["id"] == session_id:
                session["outcome"]["metrics"]["economics"] = fixture_economics()
        route.fulfill(response=response, json=payload)

    page.route("**/api/projects/research-sessions?*", intercept)


def check_economics(page: Page, session_id: str) -> None:
    row = page.locator(f'li[data-session-id="{session_id}"]')
    summary = (
        row.locator("summary")
        .filter(has_text="Metrics")
        .filter(has=page.get_by_text("Metrics", exact=True))
    )
    writes: list[str] = []

    def record_write(request):
        # The workspace independently renews its browser lease every 15 seconds.
        # This exact POST is not a Metrics-panel data mutation; retain every other write.
        path = urlsplit(request.url).path
        if request.method == "POST" and path == "/api/projects/research-presence/workspace":
            return
        if request.method not in ("GET", "HEAD", "OPTIONS") and "/api/" in path:
            writes.append(request.url)

    page.on("request", record_write)
    try:
        summary.focus()
        summary.press("Enter")
        panel = row.locator(".research-economics")
        expect(panel).to_be_visible()
        peers = panel.locator(":scope > details")
        expect(peers).to_have_count(5)
        assert peers.locator(":scope > summary").all_inner_texts() == [
            "Operational",
            "Research quality",
            "Token usage",
            "Supervisor dimensions over time",
            "Research advisory",
        ]
        expect(panel.locator(":scope > details[open]")).to_have_count(0)
        expect(panel.get_by_text("Session totals", exact=True)).not_to_be_visible()
        expect(panel.get_by_text("Recorded blockers", exact=True)).not_to_be_visible()
        gaps = peers.evaluate_all(
            "nodes => nodes.slice(1).map((el, i) => "
            "el.getBoundingClientRect().top - nodes[i].getBoundingClientRect().bottom)"
        )
        assert min(gaps) > 0 and max(gaps) - min(gaps) <= 1, gaps
        operational = row.locator(".outcome-metric-group").first
        quality = row.locator(".outcome-metric-group").last
        expect(operational).not_to_have_attribute("open", "")
        expect(quality).not_to_have_attribute("open", "")
        operational.locator(":scope > summary").click()
        expect(operational).to_have_attribute("open", "")
        expect(quality).not_to_have_attribute("open", "")
        metric_label = operational.get_by_text("Backend build", exact=True)
        metric_label.hover()
        expect(page.get_by_role("tooltip")).to_contain_text("software commit")
        operational.locator(":scope > summary").click()
        expect(panel.locator(".economics-group[open]")).to_have_count(0)
        token = peers.nth(2)
        token.locator(":scope > summary").press("Enter")
        expect(token).to_have_attribute("open", "")
        expect(panel.locator(":scope > details[open]")).to_have_count(1)
        expect(panel.get_by_text("Session totals", exact=True)).to_be_visible()
        expect(token).to_contain_text("At least 5 recorded (1 of 2 identified attempts)")
        expect(token).to_contain_text("At least $0.002 recorded")
        panel.get_by_text("Usage breakdown", exact=True).click()
        expect(panel.locator(".economics-group[open]")).to_have_count(1)
        role = panel.locator(".economics-usage-row").filter(has_text="Role · investigator")
        expect(role).to_be_visible()
        expect(role).to_contain_text("Input tokens")
        expect(role.get_by_text("0", exact=True).first).to_be_visible()
        expect(panel.get_by_text("By strategy and turn", exact=True)).to_be_visible()
        expect(panel.get_by_text("Strategy · alpha", exact=True)).to_be_visible()
        expect(panel.get_by_text("Unattributed usage", exact=True)).to_be_visible()
        unknown = panel.locator(".economics-usage-row").filter(has_text="Unknown strategy")
        expect(unknown).to_be_visible()
        expect(unknown).to_contain_text("At least 5 recorded (1 of 2 identified attempts)")
        turn = panel.locator("summary").filter(has_text="Turn · alpha · cycle 2 · skeptic")
        turn.click()
        expect(turn.locator("..")).to_contain_text("Unavailable")
        panel.get_by_text("Attempt receipts and recovery", exact=True).click()
        receipts = (
            panel.locator("details.economics-scope")
            .filter(has=page.get_by_text("Attempt receipts and recovery", exact=True))
            .locator("details.economics-slot")
        )
        expect(receipts).to_have_count(len(fixture_economics()["attempts"]))
        expect(panel.locator("details.economics-slot[open]")).to_have_count(0)
        expect(receipts.first.locator("dl")).not_to_be_visible()
        receipts.first.locator(":scope > summary").click()
        expect(receipts.first.locator("dl")).to_be_visible()
        expect(panel.locator("details.economics-slot[open]")).to_have_count(1)
        for receipt in receipts.all()[1:]:
            receipt.locator(":scope > summary").click()
        expect(panel).to_contain_text("retry of attempt-1")
        expect(panel.get_by_text("retry of attempt-1", exact=True)).to_be_visible()
        panel.get_by_text("Supervisor dimensions over time", exact=True).click()
        panel.get_by_text("Supervisor timeline · Strategy alpha", exact=True).click()
        panel.get_by_text("Supervisor timeline · Strategy beta", exact=True).click()
        expect(panel.locator("svg[role=img]")).to_have_count(10)
        for chart in panel.locator("svg[role=img]").all():
            expect(chart).to_be_visible()
        expect(panel.locator("[data-missing-score]")).to_have_count(5)
        expect(panel.locator("[data-score-segment]")).to_have_count(5)
        for slots in panel.get_by_text("Recorded review slots", exact=True).all():
            slots.click()
            records = slots.locator("../..").locator("details.economics-slot")
            assert records.count() > 0
            for record in records.all():
                expect(record).not_to_have_attribute("open", "")
                expect(record.locator("dl")).not_to_be_visible()
                record.locator(":scope > summary").click()
                expect(record.locator("dl")).to_be_visible()
        expect(panel.get_by_text("Not recorded", exact=True)).to_have_count(5)
        panel.get_by_text("Research advisory", exact=True).click()
        expect(panel.get_by_text("Recorded blockers", exact=True)).to_be_visible()
        expect(panel.get_by_text("Provider access and limits", exact=True)).to_be_visible()
        expect(panel.get_by_text("rate limit", exact=True)).to_be_visible()
        input_label = panel.get_by_text("Input tokens", exact=True).first
        input_label.hover()
        expect(page.get_by_role("tooltip")).to_contain_text("Reported tokens sent")
        page.mouse.move(0, 0)
        expect(page.get_by_role("tooltip")).not_to_be_visible()
        page.keyboard.press("Tab")
        input_label.focus()
        expect(input_label).to_be_focused()
        assert input_label.evaluate("el => el.matches(':focus-visible')")
        expect(page.get_by_role("tooltip")).to_contain_text("Reported tokens sent")
        expect(panel).to_contain_text("Review possible diminishing returns")
        expect(panel).to_contain_text("missing basis")
        expect(panel).to_contain_text("Advisory only — no automatic stop")
        for width in (390, 320):
            page.set_viewport_size({"width": width, "height": 844})
            expect(panel).to_be_visible()
            assert panel.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            assert panel.locator(".economics-chart").first.evaluate(
                "el => el.scrollWidth <= el.clientWidth + 1"
            )
        page.set_viewport_size({"width": 1440, "height": 1000})
        summary.focus()
        summary.press("Enter")
        expect(panel).not_to_be_visible()
        expect(summary).to_be_focused()
        assert not writes, writes
        print("PASS Outcome Metrics scopes, unknowns, charts, advisory, keyboard and mobile")
    finally:
        page.remove_listener("request", record_write)
