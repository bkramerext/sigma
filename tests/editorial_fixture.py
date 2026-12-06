"""Deterministic provider responses for mandatory Editorial Revision in integration tests."""

from __future__ import annotations

from typing import Any


class EditorialFixture:
    """A conservative no-edit reviewer that exercises the full accepted lifecycle."""

    def __init__(self) -> None:
        self.section_ids: list[str] = []
        self.calls: list[str] = []

    def respond(self, value: Any, **kwargs: Any):
        schema_name = kwargs.get("schema_name", "")
        if not schema_name.startswith("sigma_editorial_"):
            return None
        from sigma import papers

        packet = __import__("json").loads(
            papers._provider_input_text(
                value, schema_name, kwargs.get("max_input_bytes", papers.MAX_PROVIDER_INPUT_BYTES)
            )
        )
        model = kwargs["response_model"]
        return self.respond_packet(schema_name, packet, model)

    def respond_packet(self, schema_name: str, packet: dict[str, Any], model: Any):
        if not schema_name.startswith("sigma_editorial_"):
            return None
        name = schema_name.removeprefix("sigma_editorial_")
        self.calls.append(schema_name)
        if name == "diagnosis":
            rows = packet["rows"]
            if any(row.get("id") == "p1" and row.get("path") == ["title"] for row in rows):
                self.section_ids = []
            for row in rows:
                path = row.get("path", [])
                if (
                    len(path) == 3
                    and path[0] == "sections"
                    and path[2] == "heading"
                    and row["id"] not in self.section_ids
                ):
                    self.section_ids.append(row["id"])
            result = {
                "passages": [
                    {
                        "id": row["id"],
                        "argument_role": "Existing manuscript content",
                        "proposition": str(row.get("value", ""))[:200],
                        "qualification": "",
                        "dependencies": [],
                    }
                    for row in rows
                ],
                "patterns": [],
                "outline": "The existing manuscript is internally coherent; no supported edit is warranted.",
            }
        elif name == "plan":
            children = packet["children"]
            editable_ids = [item for child in children for item in child.get("editable_ids", [])]
            result = {
                "children": [child["id"] for child in children],
                "argument": "Preserve the existing commissioned argument and its evidence.",
                "patterns": [],
                "qualifications": [],
                "issues": [],
                "rationale": "The supplied diagnosis supports no material, representation-safe revision.",
                "blocking_problems": [],
                "editable_ids": editable_ids,
                "section_order": list(self.section_ids),
            }
        elif name == "assessment":
            rows = packet["rows"]
            reviewed = [row["id"] for row in rows]
            eligible = [
                row["id"]
                for row in rows
                if row.get("candidate_path") is not None
                and isinstance(row.get("candidate"), str)
                and row["candidate"].strip()
                and row.get("path", [None])[0]
                not in {"claims", "validation_warnings", "intent_coverage", "open_obligations"}
            ]
            disclosures = []
            if eligible:
                for required in packet["required_disclosures"]:
                    disclosures.append({"id": required["id"], "passages": [eligible[0]]})
            result = {
                "reviewed": reviewed,
                "fidelity": True,
                "problems": [],
                "editorial_findings": [],
                "disclosures": disclosures,
                "summary": "The candidate preserves the original argument and all required qualifications.",
            }
        elif name == "verdict":
            children = packet["children"]
            changed = packet["changed"]
            result = {
                "children": [child["id"] for child in children],
                "fidelity": True,
                "outcome": "improved" if changed else "justified_no_edit",
                "resolved_issues": list(range(1, len(packet["planned_issues"]) + 1)),
                "problems": [],
                "rationale": "Independent paired review found no loss of meaning or evidence.",
            }
        elif name == "summary":
            raise AssertionError("Fixture unexpectedly required editorial hierarchy reduction.")
        else:
            raise AssertionError(f"Unknown Editorial Revision schema: {schema_name}")
        return model.model_validate(result), "editorial-fixture"


def editorial_fixture(value: Any, **kwargs: Any):
    """Return a deterministic result for editorial schemas; otherwise None."""
    fixture = kwargs.pop("editorial_fixture", None)
    if fixture is None:
        fixture = EditorialFixture()
    return fixture.respond(value, **kwargs)
