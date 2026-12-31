"""Shared demo scenarios for the command line and review page."""

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, replace

from nexora.investigation import Investigation, InvestigationTools, Investigator, investigate
from nexora.migration import DEMO_RECORDS, Discrepancy, create_staging, load_records, reconcile, retry_account
from nexora.recovery import RetryRecommendation, recommend_retry

SCENARIOS = {
    "clean": "Clean migration",
    "wrong-owner": "Wrong account owner",
    "missing-account": "Missing account",
}
DEMO_ACCOUNT_ID = "A001"


@dataclass(frozen=True)
class DemoResult:
    initial: list[Discrepancy]
    recommendation: RetryRecommendation | None
    after_retry: list[Discrepancy] | None = None
    investigation: Investigation | None = None
    investigation_error: str | None = None

    @property
    def remaining(self) -> list[Discrepancy]:
        return self.initial if self.after_retry is None else self.after_retry


def run_demo(
    scenario: str,
    *,
    approve_retry: bool = False,
    investigator: Investigator | None = None,
    on_stage: Callable[[str], None] | None = None,
) -> DemoResult:
    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario: {scenario}")
    if approve_retry and scenario != "missing-account":
        raise ValueError("Retry requires the missing-account scenario")

    records = DEMO_RECORDS
    if scenario == "missing-account":
        records = replace(
            records,
            accounts=tuple(row for row in records.accounts if row.id != DEMO_ACCOUNT_ID),
            transactions=tuple(row for row in records.transactions if row.account_id != DEMO_ACCOUNT_ID),
        )

    report_stage = on_stage or (lambda stage: None)
    report_stage("load")
    with closing(create_staging()) as staging:
        load_records(staging, records)
        if scenario == "wrong-owner":
            staging.execute(
                "UPDATE accounts SET customer_id = ? WHERE id = ?", ("C002", DEMO_ACCOUNT_ID)
            )
        report_stage("reconcile")
        initial = reconcile(staging, DEMO_RECORDS)
        recommendation = recommend_retry(DEMO_RECORDS, initial)
        investigation = None
        investigation_error = None
        if initial and investigator is not None:
            report_stage("investigate")
            try:
                investigation = investigate(
                    InvestigationTools(DEMO_RECORDS, records, tuple(initial)), investigator
                )
            except OSError:
                investigation_error = "AI investigation unavailable. Check that the local model service is running."
            except ValueError as error:
                investigation_error = f"AI investigation unavailable. {error}."

        after_retry = None
        if recommendation is not None and approve_retry:
            report_stage("retry")
            retry_account(staging, DEMO_RECORDS, recommendation.account_id)
            report_stage("recheck")
            after_retry = reconcile(staging, DEMO_RECORDS)
        return DemoResult(initial, recommendation, after_retry, investigation, investigation_error)
