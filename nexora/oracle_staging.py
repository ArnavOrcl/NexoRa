"""Persistent, run-scoped staging for an approved Oracle demo schema."""

from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from json import dumps
from uuid import uuid4

from nexora.database_config import database_settings, required_setting
from nexora.migration import Account, Customer, Discrepancy, Records, Transaction, compare_records
from nexora.oracle_schema import ensure_oracle_schema
from nexora.recovery import recommend_owner_correction

INSERT_CUSTOMER = (
    "INSERT INTO stage_customers (run_id, id, name, date_of_birth, last_updated_at) VALUES (:1, :2, :3, :4, SYSTIMESTAMP)"
)
INSERT_ACCOUNT = (
    "INSERT INTO stage_accounts (run_id, id, customer_id, balance_paise, account_type, last_updated_at) "
    "VALUES (:1, :2, :3, :4, :5, SYSTIMESTAMP)"
)
INSERT_TRANSACTION = (
    "INSERT INTO stage_transactions (run_id, id, account_id, amount_paise, last_updated_at) VALUES (:1, :2, :3, :4, SYSTIMESTAMP)"
)
SELECT_CUSTOMERS = "SELECT id, name, date_of_birth FROM stage_customers WHERE run_id = :run_id"
SELECT_ACCOUNTS = "SELECT id, customer_id, balance_paise, account_type FROM stage_accounts WHERE run_id = :run_id"
SELECT_TRANSACTIONS = "SELECT id, account_id, amount_paise FROM stage_transactions WHERE run_id = :run_id"
ORACLE_LOAD_STATEMENTS = (INSERT_CUSTOMER, INSERT_ACCOUNT, INSERT_TRANSACTION)
INSERT_REPORT = (
    "INSERT INTO stage_run_reports (run_id, report_json, last_updated_at) VALUES (:run_id, :report_json, SYSTIMESTAMP)"
)
INSERT_OWNER_CORRECTION = (
    "INSERT INTO stage_owner_corrections (run_id, report_json, last_updated_at) VALUES (:run_id, :report_json, SYSTIMESTAMP)"
)
UPDATE_OWNER = (
    "UPDATE stage_accounts SET customer_id = :expected_owner, last_updated_at = SYSTIMESTAMP "
    "WHERE run_id = :run_id AND id = :account_id AND customer_id = :staged_owner"
)


def open_oracle_staging():
    try:
        import oracledb
    except ImportError as error:
        raise ValueError("Oracle staging requires oracledb in the project environment") from error
    settings = database_settings()
    return oracledb.connect(
        user=required_setting("NEXORA_ORACLE_USER", settings), password=required_setting("NEXORA_ORACLE_PASSWORD", settings),
        dsn=required_setting("NEXORA_ORACLE_DSN", settings), tcp_connect_timeout=10,
    )


def archive_oracle_report(run_id: str, report: dict, *, connect=open_oracle_staging) -> None:
    with closing(connect()) as connection, closing(connection.cursor()) as cursor:
        try:
            cursor.execute(INSERT_REPORT, {"run_id": run_id, "report_json": dumps(report, ensure_ascii=False)})
            connection.commit()
        except Exception:
            connection.rollback()
            raise


class OracleStaging:
    def __init__(self, *, connect=open_oracle_staging, initialize: bool = False, reference: str | None = None):
        self.connection = connect()
        self.reference = reference if reference is not None else uuid4().hex
        self.updated_at: dict[str, dict[str, str | None]] = {}
        if initialize:
            try:
                ensure_oracle_schema(self.connection)
            except BaseException:
                self.connection.close()
                raise

    @contextmanager
    def transaction(self):
        with closing(self.connection.cursor()) as cursor:
            try:
                yield cursor
                self.connection.commit()
            except BaseException:
                self.connection.rollback()
                raise

    def lock_run(self, cursor) -> None:
        cursor.execute("SELECT run_id FROM stage_runs WHERE run_id = :run_id FOR UPDATE", {"run_id": self.reference})
        if cursor.fetchone() is None:
            raise ValueError("The Oracle staging run has not been loaded")

    def load(self, records: Records) -> None:
        with self.transaction() as cursor:
            cursor.execute(
                "INSERT INTO stage_runs (run_id, last_updated_at) VALUES (:run_id, SYSTIMESTAMP)",
                {"run_id": self.reference},
            )
            if records.customers:
                cursor.executemany(INSERT_CUSTOMER, [
                    (self.reference, row.id, row.name, datetime.fromisoformat(row.date_of_birth))
                    for row in records.customers
                ])
            if records.accounts:
                cursor.executemany(INSERT_ACCOUNT, [(self.reference, *row) for row in records.accounts])
            if records.transactions:
                cursor.executemany(INSERT_TRANSACTION, [(self.reference, *row) for row in records.transactions])

    def read(self) -> Records:
        with self.transaction() as cursor:
            self.lock_run(cursor)
            return self.read_rows(cursor)

    def read_rows(self, cursor) -> Records:
        def rows_with_timestamps(table: str, query: str) -> list[tuple]:
            with_timestamp = query.replace(" FROM ", ", SYS_EXTRACT_UTC(last_updated_at) FROM ", 1)
            cursor.execute(with_timestamp + " ORDER BY id", {"run_id": self.reference})
            rows = cursor.fetchall()
            self.updated_at[table] = {
                row[0]: row[-1].replace(tzinfo=timezone.utc).isoformat(timespec="microseconds") if row[-1] is not None else None
                for row in rows
            }
            return [row[:-1] for row in rows]

        customers = tuple(Customer(row[0], row[1], row[2].date().isoformat()) for row in rows_with_timestamps("customers", SELECT_CUSTOMERS))
        accounts = tuple(Account(*row) for row in rows_with_timestamps("accounts", SELECT_ACCOUNTS))
        transactions = tuple(Transaction(*row) for row in rows_with_timestamps("transactions", SELECT_TRANSACTIONS))
        return Records(customers, accounts, transactions)

    def touch_run(self, cursor) -> None:
        cursor.execute("UPDATE stage_runs SET last_updated_at = SYSTIMESTAMP WHERE run_id = :run_id", {"run_id": self.reference})

    def apply_owner_correction(
        self, expected: Records, correction: Discrepancy, original_run_id: str,
        *, on_stage: Callable[[str], None],
    ) -> Records:
        if recommend_owner_correction([correction]) is None:
            raise ValueError("Only a single verified account owner can be corrected")
        with self.transaction() as cursor:
            self.lock_run(cursor)
            on_stage("verify-owner")
            if compare_records(expected, self.read_rows(cursor)) != [correction]:
                raise ValueError("Staging has changed since review. Run reconciliation again before applying a correction.")

            on_stage("apply-owner")
            cursor.execute(UPDATE_OWNER, {
                "run_id": self.reference, "account_id": correction.record_id,
                "staged_owner": correction.actual, "expected_owner": correction.expected,
            })
            if cursor.rowcount != 1:
                raise ValueError("The account owner changed before the update. No correction was saved.")

            on_stage("recheck")
            staged = self.read_rows(cursor)
            if compare_records(expected, staged):
                raise ValueError("Verification found differences after correction. The update was rolled back.")

            self.touch_run(cursor)
            cursor.execute(INSERT_OWNER_CORRECTION, {
                "run_id": self.reference,
                "report_json": dumps({
                    "original_run_id": original_run_id, "approved": True,
                    "correction": asdict(correction), "remaining_differences": [],
                    "status": "passed", "statement": UPDATE_OWNER,
                    "last_updated_at": self.updated_at["accounts"][correction.record_id],
                }, ensure_ascii=False),
            })
            return staged

    def change_owner(self, account_id: str, customer_id: str) -> None:
        with self.transaction() as cursor:
            self.lock_run(cursor)
            cursor.execute(
                "UPDATE stage_accounts SET customer_id = :customer_id, last_updated_at = SYSTIMESTAMP "
                "WHERE run_id = :run_id AND id = :account_id",
                {"customer_id": customer_id, "run_id": self.reference, "account_id": account_id},
            )
            self.touch_run(cursor)

    def retry(self, expected: Records, account_id: str) -> None:
        account = next(row for row in expected.accounts if row.id == account_id)
        with self.transaction() as cursor:
            self.lock_run(cursor)
            changed = self.restore_row(cursor, SELECT_ACCOUNTS, INSERT_ACCOUNT, account, "account")
            for transaction in expected.transactions:
                if transaction.account_id == account_id:
                    if self.restore_row(cursor, SELECT_TRANSACTIONS, INSERT_TRANSACTION, transaction, "transaction"):
                        changed = True
            if changed:
                self.touch_run(cursor)

    def restore_row(self, cursor, select: str, insert: str, row: Account | Transaction, label: str) -> bool:
        cursor.execute(select + " AND id = :id", {"run_id": self.reference, "id": row.id})
        existing = cursor.fetchone()
        if existing is None:
            cursor.execute(insert, (self.reference, *row))
            return True
        elif tuple(existing) != row:
            raise ValueError(f"Staged {label} {row.id} conflicts with the source record")
        return False

    def close(self) -> None:
        self.connection.close()
