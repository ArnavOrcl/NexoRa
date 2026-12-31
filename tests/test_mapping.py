import unittest
from dataclasses import replace
from unittest.mock import Mock, call, patch

from nexora.demo import run_demo
from nexora.manual import build_manual_records, staged_fields
from nexora.mapping import MappingProposal
from nexora.ollama import propose_account_mappings
from nexora.review import ReviewHandler, approved_mapping_from_form, render_page
from nexora.source import read_demo_source


class MappingAgentTests(unittest.TestCase):
    @patch("nexora.ollama.request_ollama")
    def test_proposes_mapping_and_flags_an_unclear_code(self, request):
        request.return_value = {"proposals": [
            {"source_code": "SAV", "target_type": "SAVINGS", "reason": "SAV abbreviates savings."},
            {"source_code": "ZZZ", "target_type": None, "reason": "Confirm the source meaning with a reviewer."},
        ]}

        proposals = propose_account_mappings(("SAV", "ZZZ"))

        self.assertEqual([proposal.target_type for proposal in proposals], ["SAVINGS", None])
        self.assertEqual(request.call_args.args[1], {"observed_account_codes": ("SAV", "ZZZ")})

    @patch("nexora.ollama.request_ollama")
    def test_rejects_an_invented_source_code(self, request):
        request.return_value = {"proposals": [
            {"source_code": "OTHER", "target_type": "CURRENT", "reason": "The wrong code."},
        ]}

        with self.assertRaisesRegex(ValueError, "unknown or repeated source code"):
            propose_account_mappings(("CUR",))

    def test_migration_requires_complete_approval_for_a_new_code(self):
        demo = read_demo_source()
        alternate = replace(demo, accounts=(demo.accounts[0]._replace(type_code="PASSBOOK"), demo.accounts[1]))

        with self.assertRaisesRegex(ValueError, "Unknown legacy account type"):
            run_demo("clean", source_reader=lambda: alternate)
        with self.assertRaisesRegex(ValueError, "must cover exactly"):
            run_demo("clean", source_reader=lambda: alternate, approved_account_mapping={"CUR": "CURRENT"})

        result = run_demo(
            "clean", source_reader=lambda: alternate,
            approved_account_mapping={"PASSBOOK": "SAVINGS", "CUR": "CURRENT"},
        )

        self.assertEqual(result.expected.accounts[0].account_type, "SAVINGS")
        self.assertEqual(result.remaining, [])

    def test_browser_mapping_review_preserves_approved_types_for_retry(self):
        proposals = (
            MappingProposal("CUR", "CURRENT", "CUR indicates a current account."),
            MappingProposal("SAV", None, "Confirm the type with the source owner."),
        )
        page = render_page("missing-account", ai_enabled=True, proposals=proposals)
        self.assertIn("Mapping Agent proposal", page)
        self.assertIn("Needs review", page)
        self.assertIn('name="scenario" value="missing-account"', page)
        self.assertIn("Approve mappings and run", page)

        data = {"reviewed_mappings": ["1"], "mapping_CUR": ["CURRENT"], "mapping_SAV": [""]}
        with self.assertRaisesRegex(ValueError, "must be SAVINGS or CURRENT"):
            approved_mapping_from_form(data)

        data["mapping_SAV"] = ["SAVINGS"]
        approved_mapping = approved_mapping_from_form(data)
        result = run_demo("missing-account", approved_account_mapping=approved_mapping)
        result_page = render_page("missing-account", result, True, approved_mapping=approved_mapping)
        self.assertIn("Approved account mappings", result_page)
        self.assertIn('type="hidden" name="mapping_SAV" value="SAVINGS"', result_page)
        self.assertIn("Approve retry in demo", result_page)

    def test_custom_mapping_edits_and_retries_values_across_all_tables(self):
        page = render_page("missing-account", manual_values={})
        self.assertIn("Custom mapping", page)
        self.assertIn('name="manual_customers_0_name"', page)
        self.assertIn('name="manual_accounts_0_balance_paise"', page)
        self.assertIn('name="manual_transactions_0_amount_paise"', page)
        self.assertNotIn("Mapping Agent proposal", page)

        values = {key: str(default) for _, _, _, _, key, _, default in staged_fields(read_demo_source())}
        values.update({
            "manual_customers_0_name": "Edited Customer",
            "manual_accounts_0_id": "A123",
            "manual_accounts_0_balance_paise": "97500",
            "manual_transactions_0_account_id": "A123",
            "manual_transactions_0_amount_paise": "-12300",
        })
        blocked = run_demo("missing-account", manual_values=values)
        result_page = render_page("missing-account", blocked, manual_values=values)
        self.assertIn('name="manual_accounts_0_id" value="A123"', result_page)

        result = run_demo("missing-account", manual_values=values, approve_retry=True)

        self.assertEqual(result.staged.customers[0].name, "Edited Customer")
        self.assertEqual(result.staged.accounts[1].id, "A123")
        self.assertEqual(result.staged.accounts[1].balance_paise, 97500)
        self.assertEqual(result.staged.transactions[0].account_id, "A123")
        self.assertEqual(result.staged.transactions[0].amount_paise, -12300)
        self.assertEqual(result.remaining, [])

    def test_custom_mapping_rejects_invalid_dates_amounts_and_links(self):
        source = read_demo_source()
        defaults = {key: str(default) for _, _, _, _, key, _, default in staged_fields(source)}
        for key, value, message in (
            ("manual_customers_0_date_of_birth", "2025-02-30", "valid date"),
            ("manual_accounts_0_balance_paise", "12.34", "whole number of paise"),
            ("manual_transactions_0_account_id", "UNKNOWN", "which is missing"),
        ):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, message):
                build_manual_records(source, {**defaults, key: value})

    @patch("nexora.review.propose_account_mappings")
    def test_mapping_proposal_streams_live_steps_before_the_review_page(self, propose):
        handler = object.__new__(ReviewHandler)
        handler.start_stream = Mock()
        handler.send_update = Mock()
        propose.return_value = (MappingProposal("SAV", "SAVINGS", "Savings abbreviation."),)

        handler.send_mapping_proposal("missing-account", streaming=True)

        handler.start_stream.assert_called_once_with()
        self.assertEqual(handler.send_update.call_args_list[:2], [
            call(stage="inspect-mappings"), call(stage="propose-mappings"),
        ])
        page = handler.send_update.call_args.kwargs["html"]
        self.assertIn("Agent orchestration", page)
        self.assertIn('data-stage="review-mappings" data-awaiting', page)
        self.assertIn("Mapping Agent proposal", page)
