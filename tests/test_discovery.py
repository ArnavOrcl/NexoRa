import unittest
from copy import deepcopy
from json import loads
from pathlib import Path
from unittest.mock import patch

from nexora.discovery import inspect_source, propose_columns

PROFILE = Path(__file__).resolve().parents[1] / "examples" / "alternate-bank.json"


class DiscoveryTests(unittest.TestCase):
    def test_inspection_reports_shapes_without_record_values(self):
        tables = {table.name: table for table in inspect_source(PROFILE)}

        self.assertEqual(tables["party_master"].row_count, 2)
        self.assertEqual(tables["party_master"].column_types["birth_iso"], ("str",))
        self.assertEqual(tables["posting_log"].column_types["amount_minor"], ("decimal_text",))
        self.assertNotIn("Sample Customer A", repr(tables))

    @patch("nexora.discovery.request_ollama")
    def test_column_proposal_keeps_an_ambiguous_field_for_review(self, request):
        proposal = loads(PROFILE.read_text(encoding="utf-8"))["tables"]
        proposal["customers"]["columns"]["date_of_birth"] = None
        request.return_value = proposal

        result = propose_columns(inspect_source(PROFILE))

        self.assertEqual(result["accounts"]["columns"]["customer_id"], "holder_key")
        self.assertIsNone(result["customers"]["columns"]["date_of_birth"])
        supplied_metadata = request.call_args.args[1]
        self.assertEqual(supplied_metadata["source_tables"]["posting_log"]["amount_minor"], ("decimal_text",))
        self.assertNotIn("Sample Customer A", repr(supplied_metadata))

    @patch("nexora.discovery.request_ollama")
    def test_proposal_rejects_unknown_and_wrong_type_columns(self, request):
        original = loads(PROFILE.read_text(encoding="utf-8"))["tables"]
        for column, message in (("not_in_source", "unknown column"), ("flow", "incompatible values")):
            with self.subTest(column=column), self.assertRaisesRegex(ValueError, message):
                request.return_value = deepcopy(original)
                request.return_value["transactions"]["columns"]["amount"] = column
                propose_columns(inspect_source(PROFILE))
