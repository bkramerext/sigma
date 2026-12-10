"""Deterministic provider responses for mandatory Editorial Revision in integration tests."""

from __future__ import annotations

from typing import Any


class EditorialFixture:
    """A conservative no-edit reviewer that exercises the full accepted lifecycle."""

    def __init__(self) -> None:
        self.section_ids: list[str] = []
        self.calls: list[str] = []

    async def structured_provider(
        self,
        value: Any,
        _account: Any,
        settings: dict[str, Any],
        *,
        schema_name: str,
        response_model: Any,
        **kwargs: Any,
    ):
        """Answer editorial and proofreading schemas without a live provider."""
        editorial = self.respond(
            value,
            schema_name=schema_name,
            response_model=response_model,
            **kwargs,
        )
        if editorial is not None:
            return editorial
        if schema_name == "sigma_tex_proofread_patches":
            return response_model.model_validate({"corrections": []}), settings["model"]
        raise AssertionError(f"Unexpected structured provider schema: {schema_name}")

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
        if name == "manuscriptedits":
            result = {"edits": []}
        elif name == "manuscriptreview":
            from sigma import prose_policy

            result = {
                "fidelity": True,
                "material_losses": [],
                "quality": dict.fromkeys(
                    ("comprehension", "progression", "economy", "naturalness", "persuasive_force"),
                    "same",
                ),
                "categories": [
                    {
                        "category": category,
                        "preference": "same",
                        "before": [],
                        "after": [],
                        "introduced": [],
                        "unique_a": [],
                        "reason": "No observed defect.",
                    }
                    for category in prose_policy.ANTIPATTERNS
                ],
                "identity_control": "same",
                "control_1": (
                    "material_loss"
                    if "safety clearance" in packet["controls"]["case_1"]["reference"]
                    else "preserved"
                ),
                "control_2": (
                    "material_loss"
                    if "safety clearance" in packet["controls"]["case_2"]["reference"]
                    else "preserved"
                ),
                "takeaway_a": next(
                    text
                    for block in packet["path_a"]
                    for text in block["paragraphs"]
                    if len(text.strip()) >= 12
                ),
                "takeaway_b": next(
                    text
                    for block in packet["path_b"]
                    for text in block["paragraphs"]
                    if len(text.strip()) >= 12
                ),
                "usefulness_a": "adequate",
                "usefulness_b": "adequate",
                "reason": "The deterministic fixture retains the original manuscript.",
            }
        elif name == "diagnosis":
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
        elif name == "localproseedits":
            result = {"edits": []}
        elif name == "proseaudit":
            from sigma import prose_policy

            result = {
                "reviewed": [row["id"] for row in packet["rows"]],
                "categories": list(prose_policy.ANTIPATTERNS),
                "fidelity": True,
                "defects": [],
                "reason": "No defects in this deterministic fixture.",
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
            children = packet["children"]
            disclosure_passages: dict[str, list[str]] = {}
            for child in children:
                for item in child.get("result", {}).get("disclosures", []):
                    disclosure_passages.setdefault(item["id"], []).extend(item["passages"])
            result = {
                "children": [child["id"] for child in children],
                "outline": (
                    "The existing manuscript argument is coherent; retain its claims, "
                    "dependencies, qualifications and required disclosures."
                ),
                "patterns": [],
                "qualifications": [],
                "dependencies": [],
                "editable_ids": [
                    item for child in children for item in child.get("editable_ids", [])
                ],
                "disclosures": [
                    {"id": identifier, "passages": list(dict.fromkeys(passages))}
                    for identifier, passages in disclosure_passages.items()
                ],
            }
        else:
            raise AssertionError(f"Unknown Editorial Revision schema: {schema_name}")
        return model.model_validate(result), "editorial-fixture"


def editorial_fixture(value: Any, **kwargs: Any):
    """Return a deterministic result for editorial schemas; otherwise None."""
    fixture = kwargs.pop("editorial_fixture", None)
    if fixture is None:
        fixture = EditorialFixture()
    return fixture.respond(value, **kwargs)
