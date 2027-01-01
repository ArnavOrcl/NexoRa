"""Shared demo scenarios for the command line and review page."""

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, replace

from nexora.investigation import Investigation, InvestigationTools, Investigator, investigate
from nexora.manual import build_manual_records
from nexora.mapping import validate_approved_mappings
from nexora.migration import (
    Discrepancy, Records, compare_records, convert_records,
)
from nexora.recovery import RetryRecommendation, recommend_retry
from nexora.source import LegacyRecords, read_demo_source
from nexora.staging import SQLiteStaging, Staging

SCENARIOS = {
    "clean": "Clean migration",
    "wrong-owner": "Wrong account owner",
    "missing-account": "Missing account",
}


@dataclass(frozen=True)
class DemoResult:
    initial: list[Discrepancy]
    recommendation: RetryRecommendation | None
    expected: Records
    staged: Records
    source: LegacyRecords
    after_retry: list[Discrepancy] | None = None
    investigation: Investigation | None = None
    investigation_error: str | None = None
    staging_reference: str | None = None
    after_correction: list[Discrepancy] | None = None
    correction_of: str | None = None
    staged_updated_at: dict[str, dict[str, str | None]] | None = None

    @property
    def remaining(self) -> list[Discrepancy]:
        if self.after_correction is not None:
            return self.after_correction
        return self.initial if self.after_retry is None else self.after_retry


def prepare_migration(
    scenario: str,
    source: LegacyRecords,
    *,
    approved_account_mapping: dict[str, str] | None = None,
    manual_values: dict[str, str] | None = None,
) -> tuple[Records, Records, tuple[str, str] | None]:
    """Return the expected rows, initial load, and any simulated owner change."""
    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario: {scenario}")
    if approved_account_mapping is not None:
        if manual_values is not None:
            raise ValueError("Choose account mapping approval or custom values for this run.")
        validate_approved_mappings(approved_account_mapping, source)
    expected = (
        build_manual_records(source, manual_values) if manual_values is not None
        else convert_records(source, account_type_mapping=approved_account_mapping)
    )
    records = expected
    if scenario != "clean" and not expected.accounts:
        raise ValueError("A failure scenario requires at least one source account")

    if scenario == "missing-account":
        account_id = expected.accounts[0].id
        records = replace(
            records,
            accounts=tuple(row for row in records.accounts if row.id != account_id),
            transactions=tuple(row for row in records.transactions if row.account_id != account_id),
        )

    owner_change = None
    if scenario == "wrong-owner":
        account = expected.accounts[0]
        wrong_owner = next((row for row in expected.customers if row.id != account.customer_id), None)
        if wrong_owner is None:
            raise ValueError("The wrong-owner scenario requires another source customer")
        owner_change = (account.id, wrong_owner.id)
    return expected, records, owner_change


def run_demo(
    scenario: str,
    *,
    approve_retry: bool = False,
    investigator: Investigator | None = None,
    on_stage: Callable[[str], None] | None = None,
    source_reader: Callable[[], LegacyRecords] = read_demo_source,
    approved_account_mapping: dict[str, str] | None = None,
    manual_values: dict[str, str] | None = None,
    staging_factory: Callable[[], Staging] = SQLiteStaging,
) -> DemoResult:
    if approve_retry and scenario != "missing-account":
        raise ValueError("Retry requires the missing-account scenario")
    report_stage = on_stage or (lambda stage: None)
    report_stage("load")
    source = source_reader()
    expected, records, owner_change = prepare_migration(
        scenario, source, approved_account_mapping=approved_account_mapping, manual_values=manual_values,
    )
    report_stage("stage")
    with closing(staging_factory()) as staging:
        staging.load(records)
        if owner_change is not None:
            staging.change_owner(*owner_change)
        report_stage("reconcile")
        actual = staging.read()
        initial = compare_records(expected, actual)
        recommendation = recommend_retry(expected, initial)
        investigation = None
        investigation_error = None
        if initial and investigator is not None:
            report_stage("investigate")
            try:
                investigation = investigate(
                    InvestigationTools(expected, records, tuple(initial)), investigator
                )
            except OSError:
                investigation_error = "AI investigation unavailable. Check that the local model service is running."
            except ValueError as error:
                investigation_error = f"AI investigation unavailable. {error}."

        after_retry = None
        if recommendation is not None and approve_retry:
            report_stage("retry")
            staging.retry(expected, recommendation.account_id)
            report_stage("recheck")
            actual = staging.read()
            after_retry = compare_records(expected, actual)
        return DemoResult(
            initial=initial,
            recommendation=recommendation,
            expected=expected,
            staged=actual,
            source=source,
            after_retry=after_retry,
            investigation=investigation,
            investigation_error=investigation_error,
            staging_reference=staging.reference,
            staged_updated_at=staging.updated_at,
        )
