import unittest
from unittest.mock import patch

from nexora.demo import run_demo
from nexora.investigation import InvestigationSummary, ToolCall, ToolResult
from nexora.ollama import ask_ollama, parse_decision
from nexora.review import render_page


class InvestigationTests(unittest.TestCase):
    def test_model_can_follow_reconciliation_evidence_to_source_relationships(self):
        def model(trace):
            if not trace:
                return ToolCall("reconciliation")
            if len(trace) == 1:
                issue = trace[0].data["discrepancies"][0]
                return ToolCall("source_relationships", account_id=issue["record_id"])
            transaction = trace[1].data["transactions"][0]
            return InvestigationSummary(f"{transaction['id']} belongs to {transaction['account_id']}.", (1, 2))

        result = run_demo("missing-account", investigator=model)

        self.assertIsNotNone(result.investigation)
        self.assertEqual(result.investigation.explanation, "T001 belongs to A001.")
        self.assertEqual(result.investigation.evidence_steps, (1, 2))
        self.assertIsNone(result.after_retry)
        self.assertTrue(result.remaining)

    def test_bad_citation_leaves_rule_based_recovery_available(self):
        def model(trace):
            return InvestigationSummary("A001 is missing.", (1,))

        result = run_demo("missing-account", investigator=model)

        self.assertIsNone(result.investigation)
        self.assertIsNotNone(result.investigation_error)
        self.assertEqual(result.recommendation.account_id, "A001")
        self.assertTrue(result.remaining)

    def test_model_call_limit_keeps_wrong_owner_blocked(self):
        calls = []

        def model(trace):
            calls.append(len(trace))
            return ToolCall("load_report")

        result = run_demo("wrong-owner", investigator=model)

        self.assertEqual(calls, [0, 1, 2, 3])
        self.assertIsNotNone(result.investigation_error)
        self.assertIsNone(result.recommendation)
        self.assertTrue(result.remaining)


class OllamaEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.reconciliation = ToolResult(ToolCall("reconciliation"), {"discrepancies": [
            {"table": "accounts", "record_id": "A001", "field": "record", "expected": "present", "actual": None},
        ]})

    @patch("nexora.ollama.HTTPConnection")
    def test_ollama_cannot_request_an_unrelated_account(self, connection):
        response = connection.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"message":{"content":"{\\"action\\":\\"source_relationships\\",\\"account_id\\":\\"A002\\"}"}}'

        with self.assertRaisesRegex(ValueError, "without a reconciliation discrepancy"):
            ask_ollama((self.reconciliation,))

    def test_displayed_summary_uses_cited_facts_instead_of_model_prose(self):
        trace = (self.reconciliation, ToolResult(ToolCall("source_relationships", "A001"), {
            "account": {"id": "A001", "customer_id": "C001"}, "transactions": [{"id": "T001"}],
        }))

        result = parse_decision({"action": "summarize", "evidence_steps": [1, 2]}, trace)

        self.assertIn("Account A001 is missing", result.explanation)
        self.assertIn("linked transactions are T001", result.explanation)
        with self.assertRaises(ValueError):
            parse_decision({"action": "summarize", "evidence_steps": [1], "explanation": "A003 is missing"}, trace)

    def test_review_page_shows_readable_evidence_and_appropriate_action(self):
        def model(trace):
            if not trace:
                return ToolCall("reconciliation")
            if len(trace) == 1:
                return ToolCall("source_relationships", account_id="A001")
            return parse_decision({"action": "summarize", "evidence_steps": [1, 2]}, trace)

        missing = render_page("missing-account", run_demo("missing-account", investigator=model), ai_enabled=True)
        wrong_owner = render_page("wrong-owner", run_demo("wrong-owner", investigator=model), ai_enabled=True)

        self.assertIn("AI recovery investigation", missing)
        self.assertIn("Traced the source relationships", missing)
        self.assertIn("Linked transactions", missing)
        self.assertNotIn("{&#x27;discrepancies&#x27;:", missing)
        self.assertIn("Approve retry in demo", missing)
        self.assertIn("Manual review required", wrong_owner)
        self.assertNotIn("Approve retry in demo", wrong_owner)
