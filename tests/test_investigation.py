import unittest

from nexora.demo import run_demo
from nexora.investigation import InvestigationSummary, ToolCall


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
