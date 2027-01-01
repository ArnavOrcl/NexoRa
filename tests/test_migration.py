import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

from nexora.demo import run_demo
from nexora.history import build_run_evidence
from nexora.migration import (
    Discrepancy,
    convert_account,
    convert_customer,
    convert_records,
    create_staging,
    load_records,
    reconcile,
    retry_account,
)
from nexora.source import LegacyAccount, LegacyCustomer, LegacyRecords, LegacyTransaction, read_demo_source, read_source_profile
from nexora.manual import default_manual_rules
from nexora.review import approved_mapping_from_form, render_page, staging_comparison, staging_preview

DEMO_SOURCE = read_demo_source()
DEMO_RECORDS = convert_records(DEMO_SOURCE)


class AccountTypeTests(unittest.TestCase):
    def test_legacy_codes_map_to_expected_staging_types(self):
        self.assertEqual([convert_account(row).account_type for row in DEMO_SOURCE.accounts], ["SAVINGS", "CURRENT"])

    def test_unknown_legacy_code_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unknown legacy account type.*A001"):
            convert_account(DEMO_SOURCE.accounts[0]._replace(type_code="OTHER"))

    def test_retry_restores_type_and_reconciliation_flags_a_wrong_type(self):
        with closing(create_staging()) as staging:
            load_records(staging, DEMO_RECORDS)
            with staging:
                staging.execute("DELETE FROM transactions WHERE account_id = ?", ("A001",))
                staging.execute("DELETE FROM accounts WHERE id = ?", ("A001",))

            retry_account(staging, DEMO_RECORDS, "A001")
            retry_account(staging, DEMO_RECORDS, "A001")
            self.assertEqual(reconcile(staging, DEMO_RECORDS), [])

            with staging:
                staging.execute("UPDATE accounts SET account_type = ? WHERE id = ?", ("CURRENT", "A001"))
            self.assertEqual(
                reconcile(staging, DEMO_RECORDS),
                [Discrepancy("accounts", "A001", "account_type", "SAVINGS", "CURRENT")],
            )
            with self.assertRaisesRegex(ValueError, "Staged account A001 conflicts"):
                retry_account(staging, DEMO_RECORDS, "A001")


class CustomerDateTests(unittest.TestCase):
    def test_ambiguous_date_uses_the_declared_format(self):
        customer = DEMO_SOURCE.customers[0]
        self.assertEqual(convert_customer(customer, source_date_format="DD/MM/YYYY").date_of_birth, "1995-05-12")
        self.assertEqual(convert_customer(customer, source_date_format="MM/DD/YYYY").date_of_birth, "1995-12-05")

    def test_unknown_format_and_invalid_date_are_rejected(self):
        customer = DEMO_SOURCE.customers[0]
        with self.assertRaisesRegex(ValueError, "Unsupported legacy date format"):
            convert_customer(customer, source_date_format="YYYY/MM/DD")
        for value in ("31/02/1995", "2/05/1995", "1995-05-12"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "customer C001"):
                convert_customer(customer._replace(date_of_birth=value), source_date_format="DD/MM/YYYY")

    def test_reconciliation_catches_a_valid_date_with_the_wrong_meaning(self):
        with closing(create_staging()) as staging:
            load_records(staging, DEMO_RECORDS)
            self.assertEqual(reconcile(staging, DEMO_RECORDS), [])

            with staging:
                staging.execute("UPDATE customers SET date_of_birth = ? WHERE id = ?", ("1995-12-05", "C001"))

            self.assertEqual(
                reconcile(staging, DEMO_RECORDS),
                [Discrepancy("customers", "C001", "date_of_birth", "1995-05-12", "1995-12-05")],
            )


class SourceReaderTests(unittest.TestCase):
    def test_alternate_bank_profile_controls_columns_conversions_and_retry(self):
        profile = Path(__file__).resolve().parents[1] / "examples" / "alternate-bank.json"
        source = read_source_profile(profile)
        clean = run_demo("clean", source_reader=lambda: source)
        retried = run_demo("missing-account", source_reader=lambda: source, approve_retry=True)

        self.assertEqual(clean.staged.customers[0].id, "P17")
        self.assertEqual(clean.staged.customers[0].date_of_birth, "1991-07-18")
        self.assertEqual(clean.staged.accounts[0].account_type, "Reserve")
        self.assertEqual(clean.staged.accounts[0].balance_paise, 85000)
        self.assertEqual(clean.staged.transactions[0].amount_paise, -425)
        self.assertEqual(retried.recommendation.account_id, "D17")
        self.assertEqual(retried.staged, clean.staged)
        evidence = build_run_evidence(retried, retry_approved=True)
        self.assertEqual((evidence["currency_code"], evidence["minor_unit"]), ("EUR", "cents"))

        page = render_page(source=source, manual_values={})
        self.assertIn("Harbor Demo Bank", page)
        self.assertIn("party_key", page)
        self.assertIn("amount_minor + flow", page)
        self.assertIn("4.25 euros + OUT", staging_comparison("transactions", clean))
        self.assertIn("-425 cents", page)
        self.assertEqual(approved_mapping_from_form({
            "reviewed_mappings": ["1"], "mapping_SV": ["reserve"], "mapping_DDA": ["Operating"],
        }, source), source.account_type_mapping)

    def test_retry_and_reconciliation_use_one_snapshot_from_the_supplied_reader(self):
        reader = Mock(return_value=LegacyRecords(
            customers=(LegacyCustomer("C010", "Alternate Customer", "12/05/1995"),),
            accounts=(LegacyAccount("A010", "C010", 2_000, "CUR"),),
            transactions=(LegacyTransaction("T010", "A010", 4, "DEBIT"),),
            date_format="MM/DD/YYYY",
        ))

        result = run_demo("missing-account", source_reader=reader, approve_retry=True)

        reader.assert_called_once_with()
        self.assertEqual(result.expected.customers[0].date_of_birth, "1995-12-05")
        self.assertEqual(result.expected.accounts[0].account_type, "CURRENT")
        self.assertEqual(result.expected.transactions[0].amount_paise, -400)
        self.assertEqual(result.recommendation.account_id, "A010")
        self.assertEqual(result.recommendation.transaction_ids, ("T010",))
        self.assertEqual(result.after_retry, [])

    def test_staging_preview_shows_actual_rows_before_and_after_retry(self):
        blocked = run_demo("missing-account")
        retried = run_demo("missing-account", approve_retry=True)

        self.assertEqual([account.id for account in blocked.staged.accounts], ["A002"])
        self.assertEqual([row.id for row in blocked.staged.transactions], ["T002"])
        self.assertEqual(retried.staged, retried.expected)
        self.assertIn('<td class="compare-old">A001</td><td class="compare-new">Missing</td>', staging_preview(blocked))
        self.assertIn("A001", staging_preview(retried))
        self.assertIn("T001", staging_preview(retried))
        self.assertIn("after the approved retry", staging_preview(retried))
        self.assertIn('id="staging-tab-accounts" name="staging-table" type="radio" value="accounts" checked', staging_preview(retried))

    def test_wrong_owner_preview_shows_the_staged_customer(self):
        result = run_demo("wrong-owner")

        self.assertEqual(result.expected.accounts[0].customer_id, "C001")
        self.assertEqual(result.staged.accounts[0].customer_id, "C002")
        self.assertIn("<code>A001</code></th><td>C002</td>", staging_preview(result))
        self.assertIn('<td class="compare-old">C001</td><td class="compare-new is-changed">C002</td>', staging_preview(result))

    def test_compare_matches_a_renamed_account_and_shows_source_transaction_units(self):
        values = default_manual_rules() | {
            "manual_accounts_id": "prefix", "manual_accounts_id_setting": "NEW-",
            "manual_transactions_account_id": "prefix", "manual_transactions_account_id_setting": "NEW-",
        }
        result = run_demo("clean", manual_values=values)

        self.assertIn('<td class="compare-old">A001</td><td class="compare-new is-changed">NEW-A001</td>', staging_comparison("accounts", result))
        self.assertIn('<td class="compare-old">300 rupees + DEBIT</td><td class="compare-new is-changed">-30000</td>', staging_comparison("transactions", result))
        self.assertEqual(staging_preview(result).count('role="switch"'), 3)

    def test_compare_highlights_only_changed_values_and_marks_record_boundaries(self):
        result = run_demo("clean")
        customers = staging_comparison("customers", result)

        self.assertIn('<td class="compare-old">C001</td><td class="compare-new">C001</td>', customers)
        self.assertIn('<td class="compare-old">12/05/1995</td><td class="compare-new is-changed">1995-05-12</td>', customers)
        self.assertEqual(customers.count('class="record-end"'), len(result.source.customers))
