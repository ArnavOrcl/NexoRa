"""Persist completed fictional migrations independently of the staging database."""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from nexora.demo import DemoResult
from nexora.investigation import Investigation, ToolCall, ToolResult
from nexora.migration import Account, Customer, Discrepancy, Records, Transaction, compare_records
from nexora.recovery import recommend_owner_correction
from nexora.source import LegacyRecords

HISTORY_PATH = Path(__file__).resolve().parents[1] / ".nexora" / "run-history.sqlite3"


@dataclass(frozen=True)
class RunSummary:
    id: str
    completed_at: str
    scenario: str
    status: str
    retry_of: str | None = None


@dataclass(frozen=True)
class SavedRun:
    summary: RunSummary
    evidence: dict
    retries: tuple[RunSummary, ...] = ()


@contextmanager
def history_database(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as database, database:
        database.execute("PRAGMA foreign_keys = ON")
        database.execute(
            """
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY NOT NULL,
                completed_at TEXT NOT NULL,
                scenario TEXT NOT NULL,
                status TEXT NOT NULL,
                evidence TEXT NOT NULL
            )
            """
        )
        database.execute(
            """
            CREATE TABLE IF NOT EXISTS retry_links (
                retry_id TEXT PRIMARY KEY NOT NULL REFERENCES runs(id),
                original_id TEXT NOT NULL REFERENCES runs(id)
            )
            """
        )
        yield database


def build_run_evidence(
    result: DemoResult, *, retry_approved: bool = False,
    approved_mapping: dict[str, str] | None = None, manual_rules: dict[str, str] | None = None,
) -> dict:
    return {
        "mapping_mode": "custom" if manual_rules is not None else "approved" if approved_mapping is not None else "default",
        "approved_account_mapping": approved_mapping,
        "custom_rules": manual_rules,
        "default_account_mapping": result.source.account_type_mapping if approved_mapping is None and manual_rules is None else None,
        "bank_name": result.source.bank_name,
        "transaction_unit": result.source.transaction_unit,
        "paise_per_unit": result.source.paise_per_unit,
        "currency_code": result.source.currency_code,
        "minor_unit": result.source.minor_unit,
        "balance_minor_units_per_source_unit": result.source.balance_minor_units_per_unit,
        "direction_signs": result.source.direction_signs,
        "staging_reference": result.staging_reference,
        "source_date_format": result.source.date_format,
        "initial_differences": [asdict(issue) for issue in result.initial],
        "investigation": asdict(result.investigation) if result.investigation is not None else None,
        "investigation_error": result.investigation_error,
        "retry_recommendation": asdict(result.recommendation) if result.recommendation is not None else None,
        "retry_approved": retry_approved,
        "after_retry": [asdict(issue) for issue in result.after_retry] if result.after_retry is not None else None,
        "after_correction": [asdict(issue) for issue in result.after_correction] if result.after_correction is not None else None,
        "correction_of": result.correction_of,
        "expected": records_snapshot(result.expected),
        "staged": records_snapshot(result.staged),
        "staged_updated_at": result.staged_updated_at,
    }


def records_snapshot(records: Records) -> dict:
    return {
        "customers": [row._asdict() for row in records.customers],
        "accounts": [row._asdict() for row in records.accounts],
        "transactions": [row._asdict() for row in records.transactions],
    }


def read_snapshot(snapshot: dict) -> Records:
    return Records(
        tuple(Customer(**row) for row in snapshot["customers"]),
        tuple(Account(**row) for row in snapshot["accounts"]),
        tuple(Transaction(**row) for row in snapshot["transactions"]),
    )


def prepare_owner_correction(run: SavedRun, source: LegacyRecords) -> tuple[DemoResult, Discrepancy]:
    evidence = run.evidence
    issues = [Discrepancy(**issue) for issue in evidence["initial_differences"]]
    correction = recommend_owner_correction(issues)
    reference = evidence.get("staging_reference")
    investigation = evidence.get("investigation") or {}
    if (
        run.summary.status != "blocked" or correction is None or evidence.get("bank_name") != source.bank_name
        or investigation.get("owner_correction") != asdict(correction) or "expected" not in evidence
        or evidence.get("after_correction") is not None
    ):
        raise ValueError("This saved run has no verified AI owner correction to approve.")
    staged = read_snapshot(evidence["staged"])
    expected = read_snapshot(evidence["expected"])
    if compare_records(expected, staged) != [correction]:
        raise ValueError("The saved staging snapshot no longer matches the AI proposal.")
    if any(len(getattr(source, table)) != len(getattr(expected, table)) for table in ("customers", "accounts", "transactions")):
        raise ValueError("Load the original source profile before approving this correction.")
    restored = Investigation(
        investigation["explanation"], tuple(investigation["evidence_steps"]),
        tuple(ToolResult(ToolCall(**item["call"]), item["data"]) for item in investigation["trace"]),
        correction,
    )
    return DemoResult(issues, None, expected, staged, source, investigation=restored, staging_reference=reference), correction


def record_run(
    scenario: str, result: DemoResult, *, retry_approved: bool = False,
    approved_mapping: dict[str, str] | None = None, manual_rules: dict[str, str] | None = None,
    retry_of: str | None = None, path: Path = HISTORY_PATH, archived_in_oracle: bool | None = None,
) -> RunSummary:
    if retry_of is not None and (not retry_approved or result.after_retry is None):
        raise ValueError("Only an executed, approved retry can link to another run")
    summary = RunSummary(
        uuid4().hex, datetime.now(timezone.utc).isoformat(timespec="microseconds"),
        scenario, "blocked" if result.remaining else "passed", retry_of,
    )
    evidence = build_run_evidence(
        result, retry_approved=retry_approved, approved_mapping=approved_mapping, manual_rules=manual_rules,
    )
    if archived_in_oracle is not None:
        evidence["archived_in_oracle"] = archived_in_oracle
    with history_database(path) as database:
        database.execute(
            "INSERT INTO runs (id, completed_at, scenario, status, evidence) VALUES (?, ?, ?, ?, ?)",
            (summary.id, summary.completed_at, summary.scenario, summary.status, json.dumps(evidence)),
        )
        if retry_of is not None:
            database.execute("INSERT INTO retry_links (retry_id, original_id) VALUES (?, ?)", (summary.id, retry_of))
    return summary


def recent_runs(*, path: Path = HISTORY_PATH) -> list[RunSummary]:
    if not path.is_file():
        return []
    with history_database(path) as database:
        rows = database.execute(
            "SELECT r.id, r.completed_at, r.scenario, r.status, l.original_id "
            "FROM runs AS r LEFT JOIN retry_links AS l ON l.retry_id = r.id "
            "ORDER BY r.completed_at DESC, r.rowid DESC LIMIT 50"
        ).fetchall()
    return [RunSummary(*row) for row in rows]


def read_run(run_id: str, *, path: Path = HISTORY_PATH) -> SavedRun | None:
    if not path.is_file():
        return None
    with history_database(path) as database:
        row = database.execute(
            "SELECT r.id, r.completed_at, r.scenario, r.status, l.original_id, r.evidence "
            "FROM runs AS r LEFT JOIN retry_links AS l ON l.retry_id = r.id WHERE r.id = ?", (run_id,)
        ).fetchone()
        if row is None:
            return None
        retries = database.execute(
            "SELECT r.id, r.completed_at, r.scenario, r.status, l.original_id "
            "FROM retry_links AS l JOIN runs AS r ON r.id = l.retry_id WHERE l.original_id = ? "
            "ORDER BY r.completed_at DESC, r.rowid DESC", (run_id,)
        ).fetchall()
    return SavedRun(RunSummary(*row[:5]), json.loads(row[5]), tuple(RunSummary(*item) for item in retries))
