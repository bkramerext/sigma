"""Independent deterministic HTTP fixture for #1537, based on G's published API.

This is not a replacement for server acceptance. It exercises real browser
transport and controls with an independent in-memory CAS service, no real
credentials, upstream requests or client-authored funding.
"""

from copy import deepcopy
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from dual_pmt_assertions import SettingsReadback, SlotPMT

PREFIX = "/api/ai/providers"
SLOTS = ("primary", "secondary")
SPONSORED = "fixture-sponsored"
GEMINI = "fixture-gemini"
PERSONAL = "fixture-personal"


class SettingsFixture:
    def __init__(self, *, configured: bool = False):
        self.connections = {
            SPONSORED: {
                "connection_id": SPONSORED,
                "provider": "chatgpt_sponsored",
                "sponsored": True,
                "availability": "available",
                "account_label": "Fixture sponsor",
            },
            GEMINI: {
                "connection_id": GEMINI,
                "provider": "gemini",
                "sponsored": False,
                "availability": "available",
                "account_label": "Fixture Google",
                "project_id": "fixture-project",
            },
            PERSONAL: {
                "connection_id": PERSONAL,
                "provider": "chatgpt",
                "sponsored": False,
                "availability": "available",
                "account_label": "Fixture personal",
            },
        }
        self.models = {
            SPONSORED: (("gpt-6-sol", "Sol"), ("gpt-6-luna", "Luna")),
            PERSONAL: (("gpt-6-sol", "Sol"), ("gpt-6-luna", "Luna")),
            GEMINI: (("gemini-4-neon", "Neon"), ("gemini-4-argon", "Argon")),
        }
        self.efforts = ("low", "medium", "high")
        self.enabled = True
        self.revision = 1
        self.selected = {"primary": SPONSORED, "secondary": GEMINI if configured else None}
        self.preferences = {
            (slot, connection): (models[0][0], "medium", 1)
            for slot in SLOTS
            for connection, models in self.models.items()
        }
        self.preferences["primary", SPONSORED] = ("gpt-6-sol", "high", 1)
        self.receipts = {}
        self.mutations = []
        self.errors = []

    def effective(self, slot):
        selected = self.selected[slot]
        if not self.enabled or selected is None:
            return None
        if self.connections[selected]["availability"] != "available":
            return None
        return selected

    def role_connection(self, slot):
        # Authoritative fixture role projection is separate from the inventory:
        # the latter never invents a configured Secondary.
        if slot == "secondary" and self.selected[slot] is None:
            slot = "primary"
        return self.effective(slot)

    def reason(self, slot):
        if not self.enabled:
            return "browse_only"
        if self.selected[slot] is None:
            return "secondary_unconfigured" if slot == "secondary" else "selection_required"
        return "connection_unavailable" if self.effective(slot) is None else None

    def inventory(self):
        return {
            "provider_ui_version": 1,
            "revision": str(self.revision),
            "mode": "explicit" if self.enabled else "browse",
            "explicit_selection": True,
            "personal_staging_available": True,
            "model_selection_enabled": self.enabled,
            "requested_connection_id": self.selected["primary"],
            "effective_connection_id": self.effective("primary"),
            **({"unavailable_reason": reason} if (reason := self.reason("primary")) else {}),
            "connections": list(deepcopy(self.connections).values()),
            "secondary": {
                "configured": self.selected["secondary"] is not None,
                "requested_connection_id": self.selected["secondary"],
                "effective_connection_id": self.effective("secondary"),
                "unavailable_reason": self.reason("secondary"),
            },
        }

    def catalog(self, connection, slot):
        model, thinking, revision = self.preferences[slot, connection]
        return {
            "connection_id": connection,
            "revision": str(revision),
            "selected_model_id": model,
            "selected_thinking_id": thinking,
            "models": [
                {
                    "id": identifier,
                    "label": label,
                    "relative_cost": "$$" if label in ("Sol", "Argon") else "$",
                    "efforts": [{"id": effort, "label": effort.title()} for effort in self.efforts],
                    "availability": self.connections[connection]["availability"],
                }
                for identifier, label in self.models[connection]
            ],
        }

    def readback(self):
        def pair(slot):
            connection = self.selected[slot]
            if connection is None:
                return None
            model, thinking, _ = self.preferences[slot, connection]
            return SlotPMT(connection, model, thinking, self.connections[connection]["sponsored"])

        def preference_revision(slot):
            connection = self.selected[slot]
            return str(self.preferences[slot, connection][2]) if connection else None

        return SettingsReadback(
            str(self.revision),
            self.enabled,
            pair("primary"),
            pair("secondary"),
            preference_revision("primary"),
            preference_revision("secondary"),
        )

    def _available(self, connection):
        return (
            connection in self.connections
            and self.connections[connection]["availability"] == "available"
        )

    def _select(self, body):
        assert set(body) <= {
            "operation_id",
            "expected_revision",
            "connection_id",
            "model_selection_enabled",
            "slot",
        }
        slot = body.get("slot", "primary")
        enabled = body.get("model_selection_enabled", True)
        connection = body["connection_id"]
        assert slot in SLOTS and type(enabled) is bool
        if body["expected_revision"] != str(self.revision):
            return "stale_revision"
        if slot == "secondary" and (not self.enabled or not enabled):
            return "invalid_selection"
        if slot == "primary" and enabled and connection is None:
            return "invalid_selection"
        if not enabled and connection is not None:
            return "invalid_selection"
        if connection is not None and not self._available(connection):
            return "connection_unavailable"
        if slot == "primary" and not enabled:
            self.enabled = False  # Stored PMTs are not destroyed by browse-only.
        else:
            self.selected[slot] = connection
            if slot == "primary":
                self.enabled = True
        self.revision += 1
        return None

    def _preference(self, body, connection):
        assert set(body) <= {
            "operation_id",
            "expected_revision",
            "model_id",
            "thinking_id",
            "slot",
            "expected_selection_revision",
        }
        slot = body.get("slot", "primary")
        assert slot in SLOTS
        _, _, revision = self.preferences[slot, connection]
        selection_revision = body.get("expected_selection_revision")
        if body["expected_revision"] != str(revision) or (
            selection_revision is not None
            and (selection_revision != str(self.revision) or self.selected[slot] != connection)
        ):
            return "stale_revision"
        model, thinking = body["model_id"], body["thinking_id"]
        if (
            not self.enabled
            or not self._available(connection)
            or model not in {row[0] for row in self.models[connection]}
            or thinking not in self.efforts
        ):
            return "preference_unavailable"
        self.preferences[slot, connection] = (model, thinking, revision + 1)
        if selection_revision is not None:
            self.revision += 1
        return None

    def _swap(self, body):
        assert set(body) == {
            "operation_id",
            "expected_revision",
            "primary_connection_id",
            "secondary_connection_id",
            "primary_preference_revision",
            "secondary_preference_revision",
        }
        primary, secondary = self.selected["primary"], self.selected["secondary"]
        if (
            body["expected_revision"] != str(self.revision)
            or body["primary_connection_id"] != primary
            or body["secondary_connection_id"] != secondary
        ):
            return "stale_revision"
        if not self.enabled or not self._available(primary) or not self._available(secondary):
            return "preference_unavailable"
        first = self.preferences["primary", primary]
        second = self.preferences["secondary", secondary]
        if body["primary_preference_revision"] != str(first[2]) or body[
            "secondary_preference_revision"
        ] != str(second[2]):
            return "stale_revision"
        # Compute the complete new state before publishing either slot.
        preferences = dict(self.preferences)
        for slot, connection, pair in (
            ("primary", secondary, second),
            ("secondary", primary, first),
        ):
            preferences[slot, connection] = (*pair[:2], preferences[slot, connection][2] + 1)
        self.preferences = preferences
        self.selected = {"primary": secondary, "secondary": primary}
        self.revision += 1
        return None

    def request(self, method, url, body=None):
        parsed = urlsplit(url)
        path = parsed.path
        query = parse_qs(parsed.query)
        if method == "GET" and path == PREFIX:
            return 200, self.inventory()
        if method == "GET" and path.startswith(PREFIX + "/operations/"):
            operation = path.rsplit("/", 1)[1]
            if operation not in self.receipts:
                return 200, {"operation_id": operation, "status": "unknown"}
            return 200, deepcopy(self.receipts[operation][1])
        tail = path.removeprefix(PREFIX + "/").split("/")
        if method == "GET" and len(tail) == 2 and tail[1] == "models":
            slot = query.get("slot", ["primary"])[0]
            assert slot in SLOTS
            return 200, self.catalog(tail[0], slot)
        assert body is not None, (method, path)
        operation = body["operation_id"]
        assert str(UUID(operation)) == operation
        signature = (method, path, deepcopy(body))
        if operation in self.receipts:
            previous, receipt = self.receipts[operation]
            assert signature == previous, "Conflicting operation ID"
            return (200 if receipt["status"] == "applied" else 409), deepcopy(receipt)
        if method == "POST" and path == PREFIX + "/select":
            error = self._select(body)
        elif method == "POST" and path == PREFIX + "/swap":
            error = self._swap(body)
        elif method == "PUT" and len(tail) == 2 and tail[1] == "preferences":
            error = self._preference(body, tail[0])
        else:
            raise AssertionError(f"Unexpected fixture request: {method} {path}")
        receipt = {"operation_id": operation, "status": "rejected" if error else "applied"}
        if error:
            receipt["error_code"] = error
        else:
            receipt["revision"] = (
                self.catalog(tail[0], body.get("slot", "primary"))["revision"]
                if method == "PUT"
                else str(self.revision)
            )
        self.receipts[operation] = (signature, receipt)
        self.mutations.append(signature)
        return (409 if error else 200), deepcopy(receipt)

    def route(self, route):
        """Install with page.route("**/api/**", fixture.route); never fall through."""
        try:
            request = route.request
            body = request.post_data_json if request.method in ("POST", "PUT") else None
            status, payload = self.request(request.method, request.url, body)
            route.fulfill(status=status, json=payload)
        except Exception as exc:  # noqa: BLE001 - fail closed on every fixture routing error.
            self.errors.append(str(exc))
            route.abort()
