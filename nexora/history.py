"""Persist completed fictional migrations independently of the staging database."""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from nexora.demo import DemoResult
from nexora.migration import DEFAULT_ACCOUNT_MAPPING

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


def record_run(
    scenario: str, result: DemoResult, *, retry_approved: bool = False,
    approved_mapping: dict[str, str] | None = None, manual_rules: dict[str, str] | None = None,
    retry_of: str | None = None, path: Path = HISTORY_PATH,
) -> RunSummary:
    if retry_of is not None and (not retry_approved or result.after_retry is None):
        raise ValueError("Only an executed, approved retry can link to another run")
    summary = RunSummary(
        uuid4().hex, datetime.now(timezone.utc).isoformat(timespec="microseconds"),
        scenario, "blocked" if result.remaining else "passed", retry_of,
    )
    evidence = {
        "mapping_mode": "custom" if manual_rules is not None else "approved" if approved_mapping is not None else "default",
        "approved_account_mapping": approved_mapping,
        "custom_rules": manual_rules,
        "default_account_mapping": DEFAULT_ACCOUNT_MAPPING if approved_mapping is None and manual_rules is None else None,
        "source_date_format": result.source.date_format,
        "initial_differences": [asdict(issue) for issue in result.initial],
        "investigation": asdict(result.investigation) if result.investigation is not None else None,
        "investigation_error": result.investigation_error,
        "retry_recommendation": asdict(result.recommendation) if result.recommendation is not None else None,
        "retry_approved": retry_approved,
        "after_retry": [asdict(issue) for issue in result.after_retry] if result.after_retry is not None else None,
        "staged": {
            "customers": [row._asdict() for row in result.staged.customers],
            "accounts": [row._asdict() for row in result.staged.accounts],
            "transactions": [row._asdict() for row in result.staged.transactions],
        },
    }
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
