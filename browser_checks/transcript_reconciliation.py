"""Provider-free Chromium checks for transcript navigation and stale async work."""

import os

from playwright.sync_api import expect, sync_playwright

URL = os.environ.get("SIGMA_BROWSER_BASE_URL", "http://127.0.0.1:5173").rstrip("/")


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get(
                "SIGMA_BROWSER_EXECUTABLE", playwright.chromium.executable_path
            ),
            headless=True,
        )
        page = browser.new_page(viewport={"width": 1200, "height": 900})
        # Fail closed: not even an unexpected request can reach a paid converter.
        page.route("**/api/projects/text/convert", lambda route: route.abort())
        page.goto(URL, wait_until="domcontentloaded")
        page.evaluate(
            """async () => {
                const React = (await import('/node_modules/.vite/deps/react.js')).default;
                const ReactDOM = await import('/node_modules/.vite/deps/react-dom_client.js');
                // Vite's optimized CommonJS dependency may expose only a default export.
                const createRoot = ReactDOM.createRoot ?? ReactDOM.default?.createRoot;
                if (typeof createRoot !== 'function')
                    throw new Error('React DOM createRoot unavailable in browser fixture');
                const { default: SessionLogPage } = await import('/src/SessionLogPage.tsx');
                const host = document.createElement('main');
                host.className = 'workspace-page session-workspace';
                document.body.replaceChildren(host);
                const root = createRoot(host);
                const stamp = '2026-01-01T00:00:00Z';
                const id = 'shared-request';
                const originalFetch = window.fetch.bind(window);
                const fixture = {
                    mode: 'holdConfig', configs: 0, conversions: 0,
                    oldPolls: [], pendingConfig: null, pendingConversion: null,
                };
                const snapshot = name => {
                    if (name === 'presentation') {
                        const strategy = '11111111-2222-3333-4444-555555555555';
                        const request = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee';
                        const step = '12345678-1234-1234-1234-123456789abc';
                        const rawText = 'Original raw evidence: ' + request;
                        fixture.rawText = rawText;
                        const identity = {
                            role: 'investigator', strategy_id: strategy, round: 3,
                            step_id: step, request_id: request, timestamp: stamp,
                        };
                        return {
                            events: [
                                { ...identity, seq: 81, type: 'provider_request' },
                                { ...identity, seq: 89, type: 'provider_response',
                                    response: { output_text: rawText } },
                                { seq: 90, type: 'provider_request', timestamp: stamp,
                                    role: 'skeptic', strategy_id: strategy, round: 2,
                                    step_id: 'pending-step', request_id: 'pending-request',
                                    brainstorm_mode: true },
                                { seq: 91, type: 'session_event', timestamp: stamp,
                                    role: 'supervisor', strategy_id: strategy, round: 3,
                                    step_id: request, event_kind: 'supervisor.review',
                                    message: 'Unverified review.' },
                            ],
                            transcript_state: [
                                { step_id: step, role: 'investigator', strategy_id: strategy,
                                    round: 3, status: 'completed', text: 'Saved result.' },
                                { step_id: 'pending-step', request_id: 'pending-request',
                                    role: 'skeptic', strategy_id: strategy, round: 2,
                                    status: 'running', brainstorm_mode: true },
                                ...['investigator', 'skeptic', 'supervisor'].map(role => ({
                                    step_id: 'active-' + role, role, strategy_id: strategy,
                                    round: 4, status: 'running', started_at: stamp,
                                })),
                            ],
                            cursor: 91, project_id: 'presentation-fixture',
                            project_title: 'Presentation fixture', short_name: 'Presentation',
                            session: { number: 3, status: 'running' },
                            transcript_state_version: 'presentation-version',
                        };
                    }
                    const text = name === 'a'
                        ? 'Session A accepted original text for a sufficiently long result.'
                        : 'Session B accepted original text for a sufficiently long result.';
                    const saved = {
                        step_id: 'shared-step', request_id: id,
                        role: 'investigator', strategy_id: 'strategy', round: 1,
                        status: 'completed', text, finished_at: stamp,
                        content_digest: 'fixture-digest-' + name,
                    };
                    return {
                        events: [{
                            seq: 1, timestamp: stamp, type: 'provider_response',
                            step_id: 'shared-step', request_id: id,
                            response: { output_text: text },
                        }],
                        transcript_responses: {
                            '1': { text, content_digest: 'fixture-digest-' + name,
                                conversion_digest: 'fixture-conversion-' + name },
                        },
                        cursor: 1, project_id: 'project-' + name,
                        project_title: 'Fixture ' + name.toUpperCase(),
                        short_name: 'Fixture ' + name.toUpperCase(),
                        session: { number: name === 'a' ? 1 : 2, status: 'running' },
                        transcript_state_version: 'version-' + name,
                        transcript_state: name === 'a' ? [saved] : [
                            saved, {
                                step_id: 'missing-reply', role: 'skeptic',
                                strategy_id: 'strategy', round: 1, status: 'completed',
                                text: 'Session B saved critique without a retained raw reply.',
                            },
                        ],
                    };
                };
                window.fetch = async (input, init) => {
                    const url = new URL(typeof input === 'string' ? input : input.url, location.origin);
                    if (url.pathname.endsWith('/log')) {
                        const name = url.pathname.includes('/presentation/log')
                            ? 'presentation' : url.pathname.includes('/a/log') ? 'a' : 'b';
                        if (name === 'a' && url.searchParams.get('after') !== '0') {
                            // Deliberately ignore abort to exercise the stale-response guard.
                            return new Promise(resolve => fixture.oldPolls.push(
                                () => resolve(Response.json(snapshot('a')))
                            ));
                        }
                        return Response.json(snapshot(name));
                    }
                    if (url.pathname.endsWith('/proposals/config')
                        && url.searchParams.get('purpose') === 'markdown') {
                        fixture.configs++;
                        const config = () => Response.json({available: true, binding: 'fixture'});
                        if (fixture.mode === 'holdConfig')
                            return new Promise(resolve => {
                                fixture.pendingConfig = () => resolve(config());
                            });
                        return config();
                    }
                    if (url.pathname === '/api/projects/text/convert') {
                        fixture.conversions++;
                        const sent = JSON.parse(init.body);
                        if (!sent.expected_digest.startsWith('fixture-conversion-'))
                            throw new Error('Conversion must bind exact displayed source');
                        return new Promise(resolve => {
                            fixture.pendingConversion = () => resolve(Response.json({
                                body: 'STALE CONVERSION MUST NEVER APPEAR',
                                source_digest: sent.expected_digest,
                            }));
                        });
                    }
                    return originalFetch(input, init);
                };
                fixture.navigate = name => {
                    history.replaceState(null, '', '?session_log=' + name + '&path=/fixture/' + name);
                    root.render(React.createElement(SessionLogPage));
                };
                window.transcriptFixture = fixture;
                fixture.navigate('a');
            }"""
        )
        accepted = page.locator('[data-transcript-entry="response-shared-request"]')
        markdown = accepted.locator(".session-transcript-entry-markdown")
        expect(page).to_have_title("Fixture A, Session 1")
        expect(markdown).to_be_visible()
        markdown.click()
        page.wait_for_function("() => !!window.transcriptFixture.pendingConfig")
        page.wait_for_function("() => window.transcriptFixture.oldPolls.length > 0")
        page.evaluate("window.transcriptFixture.navigate('b')")
        expect(page).to_have_title("Fixture B, Session 2")
        expect(markdown).to_have_attribute("aria-pressed", "false")
        page.evaluate(
            """async () => {
                const f = window.transcriptFixture;
                f.pendingConfig();
                f.oldPolls.splice(0).forEach(release => release());
                // Wait through a frame so both stale promises can settle.
                await new Promise(resolve => requestAnimationFrame(resolve));
            }"""
        )
        accepted.locator("button[aria-expanded]").click()
        expect(accepted).to_contain_text("Session B accepted original text")
        expect(page.get_by_text("Session A accepted original text", exact=False)).to_have_count(0)
        assert page.evaluate("window.transcriptFixture.conversions") == 0

        # Now let the mocked conversion start, then navigate before its reply.
        page.evaluate(
            """() => {
                window.transcriptFixture.mode = 'holdConversion';
                window.transcriptFixture.navigate('a');
            }"""
        )
        expect(page).to_have_title("Fixture A, Session 1")
        markdown.click()
        page.wait_for_function("() => !!window.transcriptFixture.pendingConversion")
        page.evaluate("window.transcriptFixture.navigate('b')")
        expect(page).to_have_title("Fixture B, Session 2")
        page.evaluate(
            """async () => {
                window.transcriptFixture.pendingConversion();
                await new Promise(resolve => requestAnimationFrame(resolve));
            }"""
        )
        expect(markdown).to_have_attribute("aria-pressed", "false")
        accepted.locator("button[aria-expanded]").click()
        expect(accepted).to_contain_text("Session B accepted original text")
        expect(page.get_by_text("STALE CONVERSION MUST NEVER APPEAR")).to_have_count(0)
        recovered = page.locator('[data-transcript-entry="saved-missing-reply"]')
        expect(recovered).to_contain_text("Reconstructed from saved state")
        recovered.locator(".session-transcript-entry-markdown").click()
        expect(recovered).to_contain_text("Session B saved critique")
        # The only conversion was the intentionally mocked A request.
        assert page.evaluate("window.transcriptFixture.conversions") == 1

        # Role labels and secondary metadata are independent of body disclosure.
        # Keep the original raw identity in the evidence body and copy action,
        # but never expose it in normal labels or group headings.
        page.evaluate(
            """() => {
                Object.defineProperty(navigator, 'clipboard', {
                    configurable: true,
                    value: {writeText: async text => {window.transcriptFixture.copiedText = text;}},
                });
                window.transcriptFixture.navigate('presentation');
            }"""
        )
        expect(page).to_have_title("Presentation, Session 3")
        raw = page.locator(
            '[data-transcript-entry="raw-response-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee-89"]'
        )
        saved = page.locator('[data-transcript-entry="saved-12345678-1234-1234-1234-123456789abc"]')
        pending = page.locator('[data-transcript-entry="pending-pending-request"]')
        review = page.locator('[data-transcript-entry="raw-event-91"]')
        disclosure = raw.locator("button[aria-expanded]")
        metadata = raw.locator(".session-transcript-entry-metadata")
        expect(disclosure).to_have_text("Investigator")
        expect(metadata).to_have_text(
            "Raw response (acceptance unverified) · Uncertain attribution · Raw #89 · Request #81"
        )
        expect(disclosure).to_have_attribute("aria-expanded", "false")
        expect(metadata).to_be_visible()
        expect(saved.locator(".chat-disclosure-button strong")).to_have_text("Investigator")
        expect(saved.locator(".session-transcript-entry-metadata")).to_have_text(
            "Reconstructed from saved state · Time unavailable"
        )
        expect(pending.locator(".chat-disclosure-button strong")).to_have_text("Co-investigator")
        expect(pending.locator(".session-transcript-entry-metadata")).to_have_text(
            "Awaiting response… · Raw #90"
        )
        expect(review.locator(".chat-disclosure-button strong")).to_have_text("Supervisor")
        expect(review.locator(".session-transcript-entry-metadata")).to_contain_text(
            "Raw review (acceptance unverified)"
        )
        assert page.evaluate(
            """() => [...document.querySelectorAll(
                '.session-transcript-turn-heading, .session-transcript-entry-heading, '
                + '.session-transcript-entry-metadata'
            )].every(node => !/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i
                .test(node.textContent))"""
        )
        for width in (1200, 360):
            page.set_viewport_size({"width": width, "height": 900})
            expect(metadata).to_be_visible()
            # The metadata starts below the disclosure/actions, never inside
            # the fixed-width role column or overlapping an action.
            geometry = raw.evaluate(
                """node => {
                    const heading = node.querySelector('.session-transcript-entry-heading');
                    const button = heading.querySelector('.chat-disclosure-button');
                    const markdown = heading.querySelector('.session-transcript-entry-markdown');
                    const copy = heading.querySelector('.session-transcript-entry-copy');
                    const meta = node.querySelector('.session-transcript-entry-metadata');
                    const [b, m, c, t, h] = [button, markdown, copy, meta, heading]
                        .map(element => element.getBoundingClientRect());
                    const label = button.querySelector('strong').getBoundingClientRect();
                    const row = node.getBoundingClientRect();
                    // Wrapping is permitted only when the available width
                    // cannot fit the three controls. In either layout, no
                    // control or label can intersect another or escape the row.
                    const intersects = (a, z) =>
                        a.left < z.right && z.left < a.right
                        && a.top < z.bottom && z.top < a.bottom;
                    const track = heading.querySelector('.session-transcript-role-track')
                        .getBoundingClientRect();
                    const fits = track.width + m.width + c.width + 12 <= h.width;
                    const inside = r => r.left >= row.left - 1 && r.right <= row.right + 1;
                    const valid = label.right <= b.right + 1 && label.left >= b.left - 1
                        && !intersects(b, m) && !intersects(b, c) && !intersects(m, c)
                        && !intersects(label, m) && !intersects(label, c)
                        && (!fits || (b.right <= m.left && m.right <= c.left))
                        && t.top >= h.bottom - 1
                        && [b, m, c, t].every(inside);
                    return {valid, viewport: innerWidth, b, m, c, t, h, label, row};
                }"""
            )
            assert geometry["valid"], geometry
            # Real reconstructed running rows exercise the clickable status
            # link and Markdown/Copy together for every agent role.
            active_rows = page.locator('[data-transcript-entry^="saved-active-"]')
            expect(active_rows).to_have_count(3)
            for row in active_rows.all():
                expect(row.locator(".session-transcript-current-turn")).to_be_visible()
                spacing = row.evaluate(
                    """node => {
                        const heading = node.querySelector('.session-transcript-entry-heading');
                        const track = heading.querySelector('.session-transcript-role-track');
                        const title = track.querySelector('strong').getBoundingClientRect();
                        const link = track.querySelector('a').getBoundingClientRect();
                        const markdown = heading.querySelector('.session-transcript-entry-markdown')
                            .getBoundingClientRect();
                        const copy = heading.querySelector('.session-transcript-entry-copy')
                            .getBoundingClientRect();
                        const reference = document.querySelector(
                            '[data-transcript-entry="saved-12345678-1234-1234-1234-123456789abc"]'
                        ).querySelector('.session-transcript-entry-markdown').getBoundingClientRect();
                        return {titleGap: link.left - title.right,
                            actionGap: markdown.left - link.right,
                            copyGap: copy.left - markdown.right,
                            aligned: Math.abs(markdown.left - reference.left) < 1,
                            trackGap: getComputedStyle(track).columnGap};
                    }"""
                )
                assert spacing["trackGap"] == "4px", spacing
                assert 0 <= spacing["titleGap"] <= 9, spacing
                assert spacing["actionGap"] >= 14, spacing
                assert abs(spacing["copyGap"] - 6) < 0.1, spacing
                assert spacing["aligned"], spacing
        disclosure.focus()
        disclosure.press("Enter")
        expect(disclosure).to_have_attribute("aria-expanded", "true")
        expect(metadata).to_be_visible()
        original = page.evaluate("window.transcriptFixture.rawText")
        expect(raw.locator(".session-transcript-plain")).to_have_text(original)
        raw.locator(".session-transcript-entry-copy").click()
        page.wait_for_function(
            "() => window.transcriptFixture.copiedText === window.transcriptFixture.rawText"
        )
        raw.locator(".session-transcript-entry-markdown").click()
        expect(raw.locator(".session-transcript-entry-markdown")).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(metadata).to_be_visible()
        disclosure.press("Space")
        expect(disclosure).to_have_attribute("aria-expanded", "false")
        expect(metadata).to_be_visible()
        assert page.evaluate("window.transcriptFixture.conversions") == 1
        browser.close()
    print(
        "PASS provider-free transcript navigation, stale async guards, Markdown and metadata layout"
    )


if __name__ == "__main__":
    main()
