import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, call, patch

from nexora.demo import run_demo
from nexora.manual import build_manual_records, default_manual_rules
from nexora.mapping import MappingProposal, source_account_codes, target_account_types
from nexora.ollama import propose_account_mappings
from nexora.review import ReviewHandler, approved_mapping_from_form, render_page
from nexora.source import read_demo_source, read_source_profile


class MappingAgentTests(unittest.TestCase):
    @patch("nexora.ollama.request_ollama")
    def test_northbridge_proposals_receive_only_profile_categories_and_observed_codes(self, request):
        source = read_source_profile(Path(__file__).resolve().parents[1] / "examples" / "northbridge-bank.json")
        codes = source_account_codes(source)
        request.return_value = {"proposals": [
            {"source_code": code, "target_type": None, "reason": "Confirm with the source owner."}
            for code in codes
        ]}

        proposals = propose_account_mappings(codes, target_account_types(source), source.account_type_descriptions)

        self.assertEqual([proposal.source_code for proposal in proposals], ["ESC", "OPR", "X17"])
        self.assertEqual(request.call_args.args[1], {
            "observed_account_codes": ("ESC", "OPR", "X17"),
            "target_account_types": source.account_type_descriptions,
        })
        self.assertNotIn("SAVINGS", repr(request.call_args))
        self.assertNotIn("CURRENT", repr(request.call_args))
        result = run_demo("clean", source_reader=lambda: source)
        self.assertEqual(result.remaining, [])
        self.assertEqual(result.staged.transactions[0].amount_paise, -1825)

    @patch("nexora.ollama.request_ollama")
    def test_proposes_mapping_and_flags_an_unclear_code(self, request):
        request.return_value = {"proposals": [
            {"source_code": "SAV", "target_type": "SAVINGS", "reason": "SAV abbreviates savings."},
            {"source_code": "ZZZ", "target_type": None, "reason": "Confirm the source meaning with a reviewer."},
        ]}

        proposals = propose_account_mappings(("SAV", "ZZZ"), ("SAVINGS",), {"SAVINGS": "Savings deposit"})

        self.assertEqual([proposal.target_type for proposal in proposals], ["SAVINGS", None])
        self.assertEqual(request.call_args.args[1], {
            "observed_account_codes": ("SAV", "ZZZ"), "target_account_types": {"SAVINGS": "Savings deposit"},
        })

    @patch("nexora.ollama.request_ollama")
    def test_rejects_an_invented_source_code(self, request):
        request.return_value = {"proposals": [
            {"source_code": "OTHER", "target_type": "CURRENT", "reason": "The wrong code."},
        ]}

        with self.assertRaisesRegex(ValueError, "unknown or repeated source code"):
            propose_account_mappings(("CUR",), ("CURRENT",))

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
        self.assertIn('<summary>Custom</summary>', page)
        self.assertIn('type="text" id="custom-type-CUR" name="mapping_CUR" value="CURRENT"', page)
        self.assertIn('name="scenario" value="missing-account"', page)
        self.assertIn("Approve mappings and run", page)

        data = {"reviewed_mappings": ["1"], "mapping_CUR": ["CURRENTXYS"], "mapping_SAV": [""]}
        with self.assertRaisesRegex(ValueError, "printable characters"):
            approved_mapping_from_form(data)

        data["mapping_SAV"] = [" savings "]
        approved_mapping = approved_mapping_from_form(data)
        result = run_demo("missing-account", approved_account_mapping=approved_mapping)
        self.assertEqual(result.staged.accounts[0].account_type, "CURRENTXYS")
        result_page = render_page("missing-account", result, True, approved_mapping=approved_mapping)
        self.assertIn("Approved account mappings", result_page)
        self.assertIn('type="hidden" name="mapping_SAV" value="SAVINGS"', result_page)
        self.assertIn('type="hidden" name="mapping_CUR" value="CURRENTXYS"', result_page)
        self.assertIn("Approve retry in demo", result_page)
        retried = run_demo("missing-account", approved_account_mapping=approved_mapping, approve_retry=True)
        self.assertEqual(retried.staged.accounts[1].account_type, "CURRENTXYS")
        self.assertEqual(retried.remaining, [])

    def test_custom_mapping_applies_and_retries_rules_across_all_tables(self):
        page = render_page("missing-account", manual_values={})
        self.assertIn("Custom mapping", page)
        self.assertIn('name="manual_customers_name"', page)
        self.assertEqual(page.count('name="manual_accounts_balance_paise"'), 1)
        self.assertIn('name="manual_transactions_amount_paise"', page)
        self.assertNotIn('name="manual_accounts_0_id"', page)
        self.assertNotIn("Mapping Agent proposal", page)

        rules = default_manual_rules()
        rules.update({
            "manual_customers_name": "upper",
            "manual_accounts_id": "prefix",
            "manual_accounts_id_setting": "NEW-",
            "manual_accounts_balance_paise": "scale",
            "manual_accounts_balance_paise_setting": "2",
            "manual_transactions_account_id": "prefix",
            "manual_transactions_account_id_setting": "NEW-",
            "manual_transactions_amount_paise": "credit-negative",
        })
        blocked = run_demo("missing-account", manual_values=rules)
        result_page = render_page("missing-account", blocked, manual_values=rules)
        self.assertIn('name="manual_accounts_id_setting" value="NEW-"', result_page)

        result = run_demo("missing-account", manual_values=rules, approve_retry=True)

        self.assertEqual([row.name for row in result.staged.customers], ["DEMO CUSTOMER ONE", "DEMO CUSTOMER TWO"])
        self.assertEqual([row.id for row in result.staged.accounts], ["NEW-A001", "NEW-A002"])
        self.assertEqual([row.balance_paise for row in result.staged.accounts], [200000, 500000])
        self.assertEqual([row.account_id for row in result.staged.transactions], ["NEW-A001", "NEW-A002"])
        self.assertEqual([row.amount_paise for row in result.staged.transactions], [30000, -50000])
        self.assertEqual(result.remaining, [])

    def test_custom_mapping_rejects_invalid_rules_and_links(self):
        source = read_demo_source()
        defaults = default_manual_rules()
        for changes, message in (
            ({"manual_customers_date_of_birth": "month-first"}, "Invalid birth date"),
            ({"manual_accounts_balance_paise": "scale", "manual_accounts_balance_paise_setting": "12.34"}, "whole-number multiplier"),
            ({"manual_transactions_account_id": "prefix", "manual_transactions_account_id_setting": "UNKNOWN-"}, "which is missing"),
            ({"manual_accounts_account_type_setting": "SAV=SAVINGS"}, "must cover exactly"),
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, message):
                build_manual_records(source, defaults | changes)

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
        self.assertEqual(page.count('<ol class="workflow-map">'), 1)
        self.assertIn('data-stage="review-mappings" data-awaiting aria-current="step"', page)
        self.assertIn("Mapping Agent proposal", page)
