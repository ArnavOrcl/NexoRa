"""Load fictional banking records and reconcile them against the source."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import NamedTuple

from nexora.mapping import validate_account_type
from nexora.source import (
    DECIMAL_TEXT, DEMO_ACCOUNT_TYPES, DEMO_DIRECTION_SIGNS, LegacyAccount, LegacyCustomer, LegacyRecords, LegacyTransaction,
    legacy_date_pattern,
)


class Customer(NamedTuple):
    id: str
    name: str
    date_of_birth: str


class Account(NamedTuple):
    id: str
    customer_id: str
    balance_paise: int
    account_type: str


class Transaction(NamedTuple):
    id: str
    account_id: str
    amount_paise: int


def convert_customer(source: LegacyCustomer, *, source_date_format: str) -> Customer:
    """Convert a legacy date using an explicitly supplied source convention."""
    pattern = legacy_date_pattern(source_date_format)
    try:
        birth_date = datetime.strptime(source.date_of_birth, pattern).date()
    except ValueError as error:
        raise ValueError(
            f"Invalid birth date for customer {source.id}: expected {source_date_format}"
        ) from error
    if birth_date.strftime(pattern) != source.date_of_birth:
        raise ValueError(f"Invalid birth date for customer {source.id}: expected {source_date_format}")
    return Customer(source.id, source.name, birth_date.isoformat())


def money_in_minor_units(value: int | str, factor: int, label: str) -> int:
    raw = str(value)
    if not DECIMAL_TEXT.fullmatch(raw):
        raise ValueError(f"{label} must be an exact decimal or whole number")
    numerator, denominator = Decimal(raw).as_integer_ratio()
    amount, remainder = divmod(numerator * factor, denominator)
    if remainder or not -(2**63) <= amount < 2**63:
        raise ValueError(f"{label} cannot be stored exactly as a staging integer")
    return amount


def convert_account(source: LegacyAccount, *, mapping: dict[str, str] | None = None, balance_factor: int = 1) -> Account:
    """Apply the approved mapping for legacy account type codes."""
    account_type = (DEMO_ACCOUNT_TYPES if mapping is None else mapping).get(source.type_code)
    if account_type is None:
        raise ValueError(f"Unknown legacy account type {source.type_code!r} for account {source.id}")
    validate_account_type(account_type)
    balance = money_in_minor_units(source.balance_paise, balance_factor, f"Account {source.id} balance")
    return Account(source.id, source.customer_id, balance, account_type)


def convert_transaction(
    source: LegacyTransaction, *, direction_signs: dict[str, int] | None = None, paise_per_unit: int = 100
) -> Transaction:
    """Convert an unsigned legacy amount to signed minor units."""
    amount = money_in_minor_units(source.amount, paise_per_unit, f"Transaction {source.id} amount")
    if amount < 0:
        raise ValueError("Legacy amount must be unsigned")
    signs = DEMO_DIRECTION_SIGNS if direction_signs is None else direction_signs
    if source.direction not in signs:
        raise ValueError(f"Unknown legacy direction: {source.direction}")
    amount *= signs[source.direction]
    if not -(2**63) <= amount < 2**63:
        raise ValueError(f"Transaction {source.id} exceeds the staging amount range")
    return Transaction(source.id, source.account_id, amount)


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


def convert_records(source: LegacyRecords, *, account_type_mapping: dict[str, str] | None = None) -> Records:
    """Transform the legacy snapshot into the expected staging records."""
    mapping = source.account_type_mapping if account_type_mapping is None else account_type_mapping
    return Records(
        customers=tuple(convert_customer(row, source_date_format=source.date_format) for row in source.customers),
        accounts=tuple(
            convert_account(row, mapping=mapping, balance_factor=source.balance_minor_units_per_unit)
            for row in source.accounts
        ),
        transactions=tuple(
            convert_transaction(row, direction_signs=source.direction_signs, paise_per_unit=source.paise_per_unit)
            for row in source.transactions
        ),
    )


def create_staging() -> sqlite3.Connection:
    """Open a staging database that exists only for the current demo run."""
    database = sqlite3.connect(":memory:")
    database.execute("PRAGMA foreign_keys = ON")
    database.executescript(
        """
        CREATE TABLE customers (
            id TEXT NOT NULL PRIMARY KEY,
            name TEXT NOT NULL,
            date_of_birth TEXT NOT NULL
        );
        CREATE TABLE accounts (
            id TEXT NOT NULL PRIMARY KEY,
            customer_id TEXT NOT NULL REFERENCES customers(id),
            balance_paise INTEGER NOT NULL,
            account_type TEXT NOT NULL CHECK (LENGTH(TRIM(account_type)) BETWEEN 1 AND 160)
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
        database.executemany(
            "INSERT INTO customers (id, name, date_of_birth) VALUES (?, ?, ?)", records.customers
        )
        database.executemany(
            "INSERT INTO accounts (id, customer_id, balance_paise, account_type) VALUES (?, ?, ?, ?)",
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
            "INSERT INTO accounts (id, customer_id, balance_paise, account_type) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
            account,
        )
        staged_account = database.execute(
            "SELECT id, customer_id, balance_paise, account_type FROM accounts WHERE id = ?",
            (account_id,),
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


def read_staging(database: sqlite3.Connection) -> Records:
    """Read the actual staged rows while the in-memory database is open."""
    return Records(
        customers=tuple(Customer(*row) for row in database.execute(
            "SELECT id, name, date_of_birth FROM customers ORDER BY id"
        )),
        accounts=tuple(Account(*row) for row in database.execute(
            "SELECT id, customer_id, balance_paise, account_type FROM accounts ORDER BY id"
        )),
        transactions=tuple(Transaction(*row) for row in database.execute(
            "SELECT id, account_id, amount_paise FROM transactions ORDER BY id"
        )),
    )


def reconcile(database: sqlite3.Connection, expected: Records) -> list[Discrepancy]:
    """Identify missing, unexpected, or changed records by their source IDs."""
    return compare_records(expected, read_staging(database))


def compare_records(expected: Records, actual: Records) -> list[Discrepancy]:
    tables = (
        ("customers", Customer, expected.customers, actual.customers),
        ("accounts", Account, expected.accounts, actual.accounts),
        ("transactions", Transaction, expected.transactions, actual.transactions),
    )
    discrepancies = []
    for table, record_type, source_rows, staged_rows in tables:
        source = {row.id: row for row in source_rows}
        staged = {row.id: row for row in staged_rows}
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
