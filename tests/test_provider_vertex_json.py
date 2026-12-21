"""Offline contract & safe-diagnostic tests; no Google credentials or calls."""

import json
import unittest

from sigma.provider_vertex_json import VertexDomainJSON, rejection_category


class VertexDomainJSONTests(unittest.TestCase):
    def test_schema_is_retained_in_instruction_not_the_native_grammar(self):
        schema = {
            "type": "object",
            "$defs": {"Leaf": {"type": "string", "maxLength": 1000}},
            "properties": {
                "nested": {"type": "array", "maxItems": 24, "items": {"$ref": "#/$defs/Leaf"}},
            },
            "required": ["nested"],
            "additionalProperties": False,
        }
        contract = VertexDomainJSON(schema)
        native = {
            "responseMimeType": "application/json",
            "responseJsonSchema": schema,
            "maxOutputTokens": 4000,
            "thinkingConfig": {"thinkingLevel": "MEDIUM"},
        }
        contract.normalize_config(native)
        self.assertEqual(
            native,
            {
                "responseMimeType": "application/json",
                "maxOutputTokens": 4000,
                "thinkingConfig": {"thinkingLevel": "MEDIUM"},
            },
        )
        instructions = contract.instructions("role instructions")
        self.assertEqual(json.loads(instructions.rsplit("\n", 1)[-1]), schema)
        payload = {
            "generationConfig": native,
            "contents": [{"role": "user", "parts": [{"text": "context"}]}],
            "systemInstruction": {"parts": [{"text": instructions}]},
        }
        self.assertTrue(contract.matches_wire(payload, "context", "role instructions"))
        self.assertFalse(contract.matches_wire(payload, "other context", "role instructions"))
        self.assertFalse(contract.matches_wire(payload, "context", "other instructions"))
        native["responseSchema"] = schema
        self.assertFalse(contract.matches_wire(payload, "context", "role instructions"))

    def test_rejection_categories_do_not_emit_remote_text(self):
        def error(message, details=None):
            return json.dumps(
                {"error": {"status": "INVALID_ARGUMENT", "message": message, "details": details}}
            ).encode()

        self.assertEqual(
            rejection_category(error("Response schema is too complex: PRIVATE"), 400),
            "response_schema",
        )
        self.assertEqual(
            rejection_category(error("bad", [{"field": "thinkingConfig.level"}]), 400),
            "thinking_configuration",
        )
        self.assertEqual(
            rejection_category(error("unsupported argument: PRIVATE"), 400), "invalid_argument"
        )
        self.assertEqual(rejection_category(b"bad", 400), "invalid_request")
        self.assertIsNone(rejection_category(error("Response schema"), 404))


if __name__ == "__main__":
    unittest.main()
