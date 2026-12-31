"""Load fictional banking records and reconcile them against the source."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import NamedTuple


class Customer(NamedTuple):
    id: str
    name: str


class Account(NamedTuple):
    id: str
    customer_id: str
    balance_paise: int


class Transaction(NamedTuple):
    id: str
    account_id: str
    amount_paise: int


class LegacyTransaction(NamedTuple):
    id: str
    account_id: str
    amount_rupees: int
    direction: str


def convert_transaction(source: LegacyTransaction) -> Transaction:
    """Convert a whole-rupee legacy amount and its direction to signed paise."""
    if source.amount_rupees < 0:
        raise ValueError("Legacy amount must be unsigned")
    signs = {"DEBIT": -1, "CREDIT": 1}
    if source.direction not in signs:
        raise ValueError(f"Unknown legacy direction: {source.direction}")
    return Transaction(source.id, source.account_id, source.amount_rupees * 100 * signs[source.direction])


@dataclass(frozen=True)
class Records:
    customers: tuple[Customer, ...]
    accounts: tuple[Account, ...]
    transactions: tuple[Transaction, ...]


@dataclass(frozen=True)
class Discrepancy:
    table: str
    record_id: str
    field: str
    expected: str | int | None
    actual: str | int | None


LEGACY_TRANSACTIONS = (
    LegacyTransaction("T001", "A001", 300, "DEBIT"),
    LegacyTransaction("T002", "A002", 500, "CREDIT"),
)

DEMO_RECORDS = Records(
    customers=(Customer("C001", "Demo Customer One"), Customer("C002", "Demo Customer Two")),
    accounts=(Account("A001", "C001", 100_000), Account("A002", "C002", 250_000)),
    transactions=tuple(convert_transaction(row) for row in LEGACY_TRANSACTIONS),
)


def create_staging() -> sqlite3.Connection:
    """Open a staging database that exists only for the current demo run."""
    database = sqlite3.connect(":memory:")
    database.execute("PRAGMA foreign_keys = ON")
    database.executescript(
        """
        CREATE TABLE customers (
            id TEXT NOT NULL PRIMARY KEY,
            name TEXT NOT NULL
        );
        CREATE TABLE accounts (
            id TEXT NOT NULL PRIMARY KEY,
            customer_id TEXT NOT NULL REFERENCES customers(id),
            balance_paise INTEGER NOT NULL
        );
        CREATE TABLE transactions (
            id TEXT NOT NULL PRIMARY KEY,
            account_id TEXT NOT NULL REFERENCES accounts(id),
            amount_paise INTEGER NOT NULL
        );
        """
    )
    return database


def load_records(database: sqlite3.Connection, records: Records) -> None:
    """Load parents first and roll back the batch on any insert error."""
    with database:
        database.executemany("INSERT INTO customers (id, name) VALUES (?, ?)", records.customers)
        database.executemany(
            "INSERT INTO accounts (id, customer_id, balance_paise) VALUES (?, ?, ?)",
            records.accounts,
        )
        database.executemany(
            "INSERT INTO transactions (id, account_id, amount_paise) VALUES (?, ?, ?)",
            records.transactions,
        )


def retry_account(database: sqlite3.Connection, source: Records, account_id: str) -> None:
    """Restore one approved account and its transactions without replacing existing data."""
    account = next(row for row in source.accounts if row.id == account_id)
    transactions = [row for row in source.transactions if row.account_id == account_id]
    with database:
        database.execute(
            "INSERT INTO accounts VALUES (?, ?, ?) ON CONFLICT(id) DO NOTHING", account
        )
        staged_account = database.execute(
            "SELECT id, customer_id, balance_paise FROM accounts WHERE id = ?", (account_id,)
        ).fetchone()
        if staged_account != account:
            raise ValueError(f"Staged account {account_id} conflicts with the source record")

        for transaction in transactions:
            database.execute(
                "INSERT INTO transactions VALUES (?, ?, ?) ON CONFLICT(id) DO NOTHING",
                transaction,
            )
            staged_transaction = database.execute(
                "SELECT id, account_id, amount_paise FROM transactions WHERE id = ?",
                (transaction.id,),
            ).fetchone()
            if staged_transaction != transaction:
                raise ValueError(f"Staged transaction {transaction.id} conflicts with the source record")


def reconcile(database: sqlite3.Connection, expected: Records) -> list[Discrepancy]:
    """Identify missing, unexpected, or changed records by their source IDs."""
    tables = (
        ("customers", Customer, expected.customers, "SELECT id, name FROM customers"),
        ("accounts", Account, expected.accounts, "SELECT id, customer_id, balance_paise FROM accounts"),
        (
            "transactions",
            Transaction,
            expected.transactions,
            "SELECT id, account_id, amount_paise FROM transactions",
        ),
    )
    discrepancies = []
    for table, record_type, source_rows, query in tables:
        source = {row.id: row for row in source_rows}
        staged = {row[0]: record_type(*row) for row in database.execute(query)}
        for record_id in sorted(source.keys() | staged.keys()):
            original = source.get(record_id)
            copied = staged.get(record_id)
            if original is None or copied is None:
                discrepancies.append(
                    Discrepancy(table, record_id, "record", original and "present", copied and "present")
                )
                continue

            for field, before, after in zip(record_type._fields[1:], original[1:], copied[1:]):
                if before != after:
                    discrepancies.append(Discrepancy(table, record_id, field, before, after))

    return discrepancies
