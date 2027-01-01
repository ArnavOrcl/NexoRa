import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from nexora.demo import run_demo
from nexora.history import read_run, recent_runs, record_run
from nexora.history_view import render_history, render_saved_run
from nexora.investigation import InvestigationSummary, ToolCall
from nexora.review import render_page


class RunHistoryTests(unittest.TestCase):
    def test_reopens_blocked_run_and_approved_retry(self):
        def investigator(trace):
            if not trace:
                return ToolCall("reconciliation")
            return InvestigationSummary("The reconciliation found a missing account.", (1,))

        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as directory:
            path = Path(directory) / "history.sqlite3"
            self.assertEqual(recent_runs(path=path), [])
            self.assertFalse(path.exists())

            approved = {"SAV": "SAVINGS", "CUR": "CURRENT"}
            blocked_result = run_demo("missing-account", investigator=investigator, approved_account_mapping=approved)
            blocked = record_run("missing-account", blocked_result, approved_mapping=approved, path=path)
            retry = record_run(
                "missing-account",
                run_demo("missing-account", approve_retry=True, approved_account_mapping=approved),
                retry_approved=True, approved_mapping=approved, retry_of=blocked.id, path=path,
            )

            self.assertEqual([run.id for run in recent_runs(path=path)], [retry.id, blocked.id])
            saved_block = read_run(blocked.id, path=path)
            saved_retry = read_run(retry.id, path=path)
            self.assertEqual(saved_block.summary.status, "blocked")
            self.assertEqual(saved_block.evidence["investigation"]["evidence_steps"], [1])
            self.assertEqual(saved_block.evidence["initial_differences"][0]["record_id"], "A001")
            self.assertFalse(saved_block.evidence["retry_approved"])
            self.assertEqual([run.id for run in saved_block.retries], [retry.id])
            self.assertEqual(saved_retry.summary.status, "passed")
            self.assertEqual(saved_retry.summary.retry_of, blocked.id)
            self.assertEqual(saved_retry.evidence["approved_account_mapping"], approved)
            self.assertEqual(saved_retry.evidence["after_retry"], [])
            self.assertEqual(saved_retry.evidence["staged"]["accounts"][0]["balance_paise"], 100000)
            self.assertEqual(saved_retry.evidence["staged"]["transactions"][0]["id"], "T001")
            self.assertIn(f'/history/{blocked.id}', render_history(recent_runs(path=path)))
            retry_page = render_saved_run(saved_retry)
            self.assertIn("Reconciliation after retry", retry_page)
            self.assertIn("No differences remain.", retry_page)
            self.assertIn('<a href="/history">← Back to run history</a><a href="/">Dashboard</a>', retry_page)
            self.assertIn('<a href="/#staging">Staging tables</a>', retry_page)
            self.assertIn('<a href="/history" aria-current="page">Run history</a>', retry_page)
            self.assertIn('id="history-tab-results" name="history-section" type="radio" checked', retry_page)
            for key in ("results", "mappings", "agent", "records"):
                self.assertIn(f'aria-controls="history-payload-{key}"> Show JSON', retry_page)
                self.assertIn(f'aria-controls="history-json-{key}" checked', retry_page)
            self.assertIn('aria-controls="history-json-full-run" checked', retry_page)
            self.assertIn('class="history-data json-formatted"', retry_page)
            self.assertIn('class="history-data json-compact"', retry_page)
            self.assertNotIn("<details", retry_page)
            self.assertIn(f'/history/{retry.id}', render_saved_run(saved_block))
            self.assertIn(f'/history/{blocked.id}', retry_page)
            self.assertIn(
                f'name="retry_of" value="{blocked.id}"',
                render_page("missing-account", blocked_result, approved_mapping=approved, run_id=blocked.id),
            )
            self.assertIsNone(read_run("unknown", path=path))
