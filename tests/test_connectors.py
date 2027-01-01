import re
import unittest
from dataclasses import replace
from datetime import datetime
from io import BytesIO
from json import loads
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch
from urllib.parse import urlencode

from nexora.demo import run_demo
from nexora.database_config import database_settings, required_setting
from nexora.history import RunSummary, read_run, record_run
from nexora.investigation import InvestigationSummary, OwnerProposal, ToolCall
from nexora.migration import Discrepancy, convert_records
from nexora.mysql_source import read_mysql_source
from nexora.oracle_schema import EXPECTED_PRIMARY_KEYS, REQUIRED_COLUMNS, ensure_oracle_schema
from nexora.oracle_staging import (
    INSERT_ACCOUNT, INSERT_CUSTOMER, INSERT_OWNER_CORRECTION, INSERT_REPORT, INSERT_TRANSACTION,
    UPDATE_OWNER, OracleStaging, archive_oracle_report,
)
from nexora.review import ReviewHandler, render_page
from nexora.source import load_source_profile, read_demo_source, read_source_profile
from nexora.staging import SQLiteStaging


class MySQLSourceTests(unittest.TestCase):
    def test_profile_reads_mapped_columns_in_a_single_read_only_snapshot(self):
        profile = load_source_profile(Path(__file__).resolve().parents[1] / "examples" / "mysql-demo.json")
        connection = Mock()
        cursor = connection.cursor.return_value
        cursor.fetchall.side_effect = [
            [dict(id="C9", name="Mock", date_of_birth="25/10/1990")],
            [dict(id="A9", customer_id="C9", balance_paise=1000, type_code="SAV")],
            [dict(id="T9", account_id="A9", amount_rupees=10, direction="DEBIT")],
        ]

        source = read_mysql_source(profile, connect=lambda: connection)

        connection.start_transaction.assert_called_once_with(
            isolation_level="REPEATABLE READ", consistent_snapshot=True, readonly=True,
        )
        self.assertEqual(
            cursor.execute.call_args_list[-1],
            call("SELECT `account_id`, `amount_rupees`, `direction`, `id` FROM `legacy_transactions`"),
        )
        self.assertEqual(convert_records(source).transactions[0].amount_paise, -1000)
        connection.rollback.assert_called_once_with()
        connection.close.assert_called_once_with()


class DatabaseSettingsTests(unittest.TestCase):
    @patch.dict("nexora.database_config.environ", {"NEXORA_ORACLE_USER": "OVERRIDE"}, clear=True)
    def test_local_settings_preserve_password_punctuation_and_respect_environment_overrides(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as directory:
            path = Path(directory) / ".env"
            path.write_text(
                '# Fictional values only\nNEXORA_ORACLE_USER=DEMO\nNEXORA_ORACLE_PASSWORD="mock#value=1"\nOTHER_SETTING=ignored\n',
                encoding="utf-8",
            )
            settings = database_settings(path)

        self.assertEqual(required_setting("NEXORA_ORACLE_USER", settings), "OVERRIDE")
        self.assertEqual(required_setting("NEXORA_ORACLE_PASSWORD", settings), "mock#value=1")
        self.assertNotIn("OTHER_SETTING", settings)
        with self.assertRaisesRegex(ValueError, "NEXORA_ORACLE_DSN"):
            required_setting("NEXORA_ORACLE_DSN", settings)


class OracleStagingTests(unittest.TestCase):
    def setUp(self):
        self.connection = Mock()
        self.cursor = self.connection.cursor.return_value
        self.stage = OracleStaging(connect=lambda: self.connection)
        self.records = convert_records(read_demo_source())

    @staticmethod
    def timestamped(rows, timestamp=None):
        return [(*row, timestamp) for row in rows]

    def test_runner_reads_from_oracle_and_reconciles_after_retry(self):
        reference = self.stage.reference
        customers = [(row.id, row.name, datetime.fromisoformat(row.date_of_birth)) for row in self.records.customers]
        later = datetime(2027, 1, 1, 10, 30)
        self.cursor.fetchall.side_effect = [
            self.timestamped(customers), self.timestamped([self.records.accounts[1]]), self.timestamped([self.records.transactions[1]]),
            self.timestamped(customers), self.timestamped(self.records.accounts, later), self.timestamped(self.records.transactions, later),
        ]
        self.cursor.fetchone.side_effect = [(reference,), (reference,), None, None, (reference,)]

        stage_events = []
        result = run_demo(
            "missing-account", approve_retry=True, staging_factory=lambda: self.stage,
            on_stage=stage_events.append,
        )

        self.assertEqual(stage_events, ["load", "stage", "reconcile", "retry", "recheck"])
        self.assertEqual(result.staging_reference, reference)
        self.assertEqual(result.staged, self.records)
        self.assertEqual(result.after_retry, [])
        self.assertEqual(result.staged_updated_at["accounts"]["A001"], "2027-01-01T10:30:00.000000+00:00")
        page = render_page("missing-account", result, oracle_staging=True)
        self.assertIn("Last updated (UTC)", page)
        self.assertIn("Stage in Oracle Database", page)
        self.assertIn("Stage in SQLite", render_page())
        self.assertEqual(self.cursor.executemany.call_args_list[0], call(
            INSERT_CUSTOMER, [(reference, *row) for row in customers],
        ))
        self.cursor.execute.assert_any_call(INSERT_ACCOUNT, (reference, *self.records.accounts[0]))
        self.cursor.execute.assert_any_call(INSERT_TRANSACTION, (reference, *self.records.transactions[0]))
        self.connection.close.assert_called_once_with()

    def test_retry_does_not_overwrite_or_duplicate_existing_rows(self):
        reference = self.stage.reference
        self.cursor.fetchone.side_effect = [(reference,), self.records.accounts[0], self.records.transactions[0]]

        self.stage.retry(self.records, self.records.accounts[0].id)

        self.assertTrue(all("INSERT" not in call.args[0] for call in self.cursor.execute.call_args_list))
        self.connection.commit.assert_called_once_with()

        self.connection.reset_mock()
        self.cursor.fetchone.side_effect = [(reference,), self.records.accounts[0]._replace(balance_paise=1)]
        with self.assertRaisesRegex(ValueError, "conflicts with the source record"):
            self.stage.retry(self.records, self.records.accounts[0].id)
        self.connection.rollback.assert_called_once_with()
        self.connection.commit.assert_not_called()

    def test_setup_resumes_a_partial_schema_and_leaves_valid_tables_in_place(self):
        all_columns = [(table, column, data_type) for table, columns in REQUIRED_COLUMNS.items() for column, data_type in columns.items()]
        all_columns += [(table, "LAST_UPDATED_AT", "TIMESTAMP(6) WITH TIME ZONE") for table in REQUIRED_COLUMNS]
        all_keys = [(table, column) for table, columns in EXPECTED_PRIMARY_KEYS.items() for column in columns]
        self.cursor.fetchall.side_effect = [[("STAGE_RUNS", "RUN_ID", "VARCHAR2")], [("STAGE_RUNS", "RUN_ID")], all_columns, all_keys]

        ensure_oracle_schema(self.connection)

        created = [item.args[0] for item in self.cursor.execute.call_args_list if item.args[0].startswith("CREATE TABLE")]
        self.assertEqual([statement.split()[2] for statement in created], [
            "stage_customers", "stage_accounts", "stage_transactions", "stage_run_reports", "stage_owner_corrections",
        ])
        self.assertTrue(all(not statement.endswith(";") for statement in created))
        self.cursor.execute.assert_any_call("ALTER TABLE STAGE_RUNS ADD (LAST_UPDATED_AT TIMESTAMP WITH TIME ZONE)")

        self.cursor.execute.reset_mock()
        self.cursor.fetchall.side_effect = [all_columns, all_keys]
        ensure_oracle_schema(self.connection)
        self.assertEqual(self.cursor.execute.call_count, 2)

    def test_archive_binds_the_report_as_data_and_commits(self):
        archive_oracle_report("demo-id", {"status": "passed"}, connect=lambda: self.connection)

        self.cursor.execute.assert_called_once_with(INSERT_REPORT, {"run_id": "demo-id", "report_json": '{"status": "passed"}'})
        self.connection.commit.assert_called_once_with()

    def test_setup_rejects_incompatible_tables_before_creating_anything(self):
        self.cursor.fetchall.side_effect = [[("STAGE_ACCOUNTS", "ID", "VARCHAR2")], [("STAGE_ACCOUNTS", "ID")]]

        with self.assertRaisesRegex(ValueError, "STAGE_ACCOUNTS has incompatible columns"):
            ensure_oracle_schema(self.connection)

        self.assertEqual(self.cursor.execute.call_count, 2)

    def test_owner_correction_updates_one_account_and_archives_after_reconciliation(self):
        correction = Discrepancy("accounts", "A001", "customer_id", "C001", "C002")
        customers = [(row.id, row.name, datetime.fromisoformat(row.date_of_birth)) for row in self.records.customers]
        wrong_accounts = [self.records.accounts[0]._replace(customer_id="C002"), self.records.accounts[1]]
        self.cursor.fetchone.return_value = (self.stage.reference,)
        before = datetime(2027, 1, 1, 10, 30)
        after = datetime(2027, 1, 1, 10, 31)
        self.cursor.fetchall.side_effect = [
            self.timestamped(customers, before), self.timestamped(wrong_accounts, before), self.timestamped(self.records.transactions, before),
            self.timestamped(customers, before), [(*self.records.accounts[0], after), (*self.records.accounts[1], before)],
            self.timestamped(self.records.transactions, before),
        ]
        self.cursor.rowcount = 1
        stage_events = []

        staged = self.stage.apply_owner_correction(self.records, correction, "original", on_stage=stage_events.append)

        self.assertEqual(staged, self.records)
        self.assertEqual(stage_events, ["verify-owner", "apply-owner", "recheck"])
        self.cursor.execute.assert_any_call(UPDATE_OWNER, {
            "run_id": self.stage.reference, "account_id": "A001", "staged_owner": "C002", "expected_owner": "C001",
        })
        self.assertEqual(self.cursor.execute.call_args.args[0], INSERT_OWNER_CORRECTION)
        report = loads(self.cursor.execute.call_args.args[1]["report_json"])
        self.assertEqual(report["last_updated_at"], "2027-01-01T10:31:00.000000+00:00")
        self.assertEqual(self.stage.updated_at["accounts"]["A002"], "2027-01-01T10:30:00.000000+00:00")
        self.connection.commit.assert_called_once_with()

    def test_owner_correction_rejects_a_stale_approval_before_update(self):
        correction = Discrepancy("accounts", "A001", "customer_id", "C001", "C002")
        customers = [(row.id, row.name, datetime.fromisoformat(row.date_of_birth)) for row in self.records.customers]
        self.cursor.fetchone.return_value = (self.stage.reference,)
        self.cursor.fetchall.side_effect = [self.timestamped(customers), self.timestamped(self.records.accounts), self.timestamped(self.records.transactions)]

        with self.assertRaisesRegex(ValueError, "Staging has changed"):
            self.stage.apply_owner_correction(self.records, correction, "original", on_stage=lambda stage: None)

        self.assertNotIn(UPDATE_OWNER, [item.args[0] for item in self.cursor.execute.call_args_list])
        self.connection.rollback.assert_called_once_with()
        self.connection.commit.assert_not_called()


class OracleWebFlowTests(unittest.TestCase):
    @patch("nexora.review.record_run")
    @patch("nexora.review.archive_oracle_report")
    def test_web_approval_applies_custom_type_and_archives_actual_staged_row(self, archive, save):
        handler = object.__new__(ReviewHandler)
        handler.oracle_staging = True
        handler.oracle_approvals = {}
        handler.allow_oracle_request = Mock(return_value=True)
        source = read_demo_source()
        handler.configured_source = replace(
            source, customers=source.customers + (
                source.customers[0]._replace(id="C003"), source.customers[1]._replace(id="C004"),
            ),
            source_columns={"transactions": {"amount": "legacy_amount"}},
        )
        stage = SQLiteStaging()
        stage.reference = "test-oracle-run"
        handler.new_staging = Mock(return_value=stage)
        handler.start_stream = Mock()
        handler.send_update = Mock()
        handler.send_body = Mock()
        handler.send_error = Mock()
        handler.send_page = Mock()
        mappings = {
            "scenario": "wrong-owner", "reviewed_mappings": "1", "mapping_CUR": "CURRENTXYS", "mapping_SAV": "SAVINGS",
        }
        save.return_value = RunSummary("local-id", "2027-01-01T00:00:00+00:00", "wrong-owner", "blocked")

        def post(path, data):
            body = urlencode(data).encode()
            handler.path = path
            handler.headers = {"Content-Length": str(len(body)), "Accept": "application/x-ndjson"}
            handler.rfile = BytesIO(body)
            handler.do_POST()

        post("/run", mappings)
        self.assertEqual(handler.send_body.call_args.kwargs["status"], 400)
        post("/preview", mappings | {"scenario": "clean"})
        handler.send_error.assert_called_once_with(400, "Select a demo scenario")
        post("/preview", mappings)
        response, media_type = handler.send_body.call_args.args
        self.assertEqual(media_type, "application/x-ndjson; charset=utf-8")
        preview = loads(response)["html"]
        self.assertIn("Approve and stage in Oracle", preview)
        self.assertIn("CURRENTXYS", preview)
        self.assertIn('id="oracle-preview-accounts" aria-controls="oracle-preview-accounts-panel" checked', preview)
        self.assertIn('Accounts <span>2 rows</span>', preview)
        self.assertIn('aria-label="Preview of STAGE_ACCOUNTS"', preview)
        self.assertIn('data-table-dialog="oracle-preview-customers-full"', preview)
        customer_sample = preview.split('aria-label="Preview of STAGE_CUSTOMERS"', 1)[1].split("</section>", 1)[0]
        customer_full = preview.split('id="oracle-preview-customers-full"', 1)[1].split("</dialog>", 1)[0]
        self.assertNotIn("C004", customer_sample)
        self.assertIn("C004", customer_full)
        legacy = preview.split('id="legacy-tables"', 1)[1].split("</dialog>", 1)[0]
        self.assertIn("legacy_amount", legacy)
        self.assertIn("12/05/1995", legacy)
        self.assertIn('View SQL</label>', preview)
        self.assertIn('data-stage="preview" data-awaiting aria-current="step"', preview)
        self.assertEqual(preview.count('<ol class="workflow-map">'), 1)
        self.assertNotIn('id="scenario-form"', preview)
        self.assertIn('href="/?scenario=wrong-owner#scenario-form"', preview)
        handler.path = "/?scenario=wrong-owner"
        handler.do_GET()
        chooser = handler.send_page.call_args.args[0]
        self.assertIn('name="scenario" value="wrong-owner" checked', chooser)
        self.assertEqual(chooser.count('<ol class="workflow-map">'), 1)
        for step in ("load", "stage", "reconcile", "archive"):
            self.assertIn(f'data-stage="{step}" data-core>', chooser)
            self.assertIn(f'data-stage="{step}" data-core>', preview)
        self.assertNotIn('id="scenario-clean"', chooser)
        self.assertNotIn('id="oracle-preview"', chooser)
        handler.new_staging.assert_not_called()
        archive.assert_not_called()
        save.assert_not_called()

        token = re.search(r'name="oracle_approval" value="([a-f0-9]+)"', preview).group(1)
        post("/run", {"oracle_approval": token, "scenario": "missing-account", "mapping_CUR": "MODIFIED"})

        oracle_id, report = archive.call_args.args
        self.assertEqual(oracle_id, "test-oracle-run")
        self.assertEqual(report["scenario"], "wrong-owner")
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["evidence"]["approved_account_mapping"]["CUR"], "CURRENTXYS")
        self.assertEqual(report["evidence"]["staged"]["accounts"][1]["account_type"], "CURRENTXYS")
        self.assertTrue(save.call_args.kwargs["archived_in_oracle"])
        self.assertEqual(handler.send_update.call_args_list[:-1], [
            call(stage="load"), call(stage="stage"), call(stage="reconcile"), call(stage="archive"),
        ])
        page = handler.send_update.call_args.kwargs["html"]
        self.assertIn("Archive report in Oracle", page)
        self.assertIn("Run report archived in Oracle", page)
        self.assertIn("Rows read from Oracle Database", page)
        self.assertIn('data-stage="stage" data-done', page)
        self.assertIn('data-stage="archive" data-done', page)
        self.assertIn('data-stage="review" data-awaiting aria-current="step"', page)
        post("/run", {"oracle_approval": token})
        self.assertEqual(handler.send_body.call_args.kwargs["status"], 400)
        handler.new_staging.assert_called_once_with()
        archive.assert_called_once()

    def test_oracle_sql_preview_uses_the_loader_statements(self):
        page = render_page(manual_values={}, oracle_staging=True)

        self.assertIn("Oracle SQL preview", page)
        self.assertIn('action="/preview#oracle-preview"', page)
        self.assertIn(INSERT_ACCOUNT, page)

    def test_oracle_wrong_owner_shows_correction_and_bound_sql_before_approval(self):
        stage = SQLiteStaging()
        stage.reference = "test-oracle-run"
        decisions = iter((
            ToolCall("reconciliation"), ToolCall("source_relationships", "A001"),
            InvestigationSummary("Verified source owner", (1, 2), OwnerProposal("A001", "C001")),
        ))
        blocked = run_demo("wrong-owner", staging_factory=lambda: stage, investigator=lambda trace: next(decisions))
        page = render_page("wrong-owner", blocked, oracle_staging=True, run_id="local-id")

        self.assertIn("Approve correction and apply", page)
        self.assertIn('data-stage="review" data-awaiting aria-current="step"', page)
        self.assertIn('name="original_run_id" value="local-id"', page)
        self.assertIn(UPDATE_OWNER, page)

    @patch("nexora.ollama.request_ollama")
    def test_sqlite_owner_correction_uses_verified_northbridge_proposal(self, model):
        from nexora.ollama import ask_ollama

        source = read_source_profile(Path(__file__).resolve().parents[1] / "examples" / "northbridge-bank.json")
        mappings = source.account_type_mapping | {"X17": "XTREME"}

        def investigate_owner(customer_id):
            model.side_effect = [
                {"action": "reconciliation"},
                {"action": "source_relationships", "account_id": "F-014"},
                {"action": "summarize", "evidence_steps": [1, 2],
                 "owner_proposal": {"account_id": "F-014", "customer_id": customer_id}},
            ]
            return run_demo("wrong-owner", source_reader=lambda: source, approved_account_mapping=mappings, investigator=ask_ollama)

        rejected = investigate_owner("M-88")
        self.assertIsNone(rejected.investigation.owner_correction)
        self.assertNotIn("Approve correction and apply", render_page("wrong-owner", rejected, run_id="blocked-id"))
        blocked = investigate_owner("M-42")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "history.sqlite3"
            original = record_run("wrong-owner", blocked, approved_mapping=mappings, path=path)
            handler = object.__new__(ReviewHandler)
            handler.oracle_staging = False
            handler.configured_source = source
            handler.send_page = Mock()
            with (
                patch("nexora.review.read_run", side_effect=lambda run_id: read_run(run_id, path=path)),
                patch("nexora.review.record_run", side_effect=lambda *args, **kwargs: record_run(*args, **kwargs, path=path)) as save,
                patch("nexora.review.OracleStaging") as oracle,
            ):
                handler.send_owner_correction({"original_run_id": [original.id]}, streaming=False)
            oracle.assert_not_called()
            corrected = save.call_args.args[1]
            self.assertEqual(corrected.remaining, [])
            self.assertEqual(corrected.staged.accounts[0].customer_id, "M-42")
            self.assertEqual(corrected.staged.accounts[-1].account_type, "XTREME")
            self.assertIn("Owner correction verified", handler.send_page.call_args.args[0])
