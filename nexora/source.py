"""Read legacy records in their source format."""

from dataclasses import dataclass, field
from json import load
from pathlib import Path
from typing import NamedTuple, TypeVar

DEMO_ACCOUNT_TYPES = {"SAV": "SAVINGS", "CUR": "CURRENT"}
DEMO_DIRECTION_SIGNS = {"DEBIT": -1, "CREDIT": 1}
DATE_FORMATS = {"DD/MM/YYYY": "%d/%m/%Y", "MM/DD/YYYY": "%m/%d/%Y", "YYYY-MM-DD": "%Y-%m-%d"}


class LegacyCustomer(NamedTuple):
    id: str
    name: str
    date_of_birth: str


class LegacyAccount(NamedTuple):
    id: str
    customer_id: str
    balance_paise: int
    type_code: str


class LegacyTransaction(NamedTuple):
    id: str
    account_id: str
    amount: int
    direction: str


LegacyRow = TypeVar("LegacyRow", LegacyCustomer, LegacyAccount, LegacyTransaction)


@dataclass(frozen=True)
class LegacyRecords:
    customers: tuple[LegacyCustomer, ...]
    accounts: tuple[LegacyAccount, ...]
    transactions: tuple[LegacyTransaction, ...]
    date_format: str
    bank_name: str = "Demo bank"
    account_type_mapping: dict[str, str] = field(default_factory=lambda: DEMO_ACCOUNT_TYPES.copy())
    direction_signs: dict[str, int] = field(default_factory=lambda: DEMO_DIRECTION_SIGNS.copy())
    paise_per_unit: int = 100
    transaction_unit: str = "rupees"
    source_columns: dict[str, dict[str, str]] = field(default_factory=dict)


def read_demo_source() -> LegacyRecords:
    """Return the fictional legacy snapshot without converting any values."""
    return LegacyRecords(
        customers=(
            LegacyCustomer("C001", "Demo Customer One", "12/05/1995"),
            LegacyCustomer("C002", "Demo Customer Two", "23/11/1988"),
        ),
        accounts=(
            LegacyAccount("A001", "C001", 100_000, "SAV"),
            LegacyAccount("A002", "C002", 250_000, "CUR"),
        ),
        transactions=(
            LegacyTransaction("T001", "A001", 300, "DEBIT"),
            LegacyTransaction("T002", "A002", 500, "CREDIT"),
        ),
        date_format="DD/MM/YYYY",
        bank_name="HBFDI Bank",
    )


def read_source_profile(path: Path) -> LegacyRecords:
    """Read a fictional bank's JSON profile and map its columns to the workflow inputs."""
    return records_from_profile(load_source_profile(path))


def load_source_profile(path: Path) -> dict:
    with path.open(encoding="utf-8") as profile_file:
        return require_object(load(profile_file), "source profile")


def records_from_profile(profile: dict, *, data: dict | None = None) -> LegacyRecords:
    bank_name = require_text(profile.get("bank_name"), "bank_name")
    date_format = require_text(profile.get("date_format"), "date_format")
    if date_format not in DATE_FORMATS:
        raise ValueError(f"Unsupported legacy date format: {date_format!r}")
    account_types = require_object(profile.get("account_type_mapping"), "account_type_mapping")
    for code, target in account_types.items():
        require_text(code, "account type source code")
        require_text(target, f"staging type for {code}")

    transaction = require_object(profile.get("transaction"), "transaction")
    unit = require_text(transaction.get("source_unit"), "transaction.source_unit")
    scale = transaction.get("paise_per_unit")
    if type(scale) is not int or scale < 1:
        raise ValueError("transaction.paise_per_unit must be a positive whole number")
    signs = require_object(transaction.get("direction_signs"), "transaction.direction_signs")
    if not signs or any(not code.strip() or type(sign) is not int or sign not in (-1, 1) for code, sign in signs.items()):
        raise ValueError("transaction.direction_signs must map nonempty codes to -1 or 1")

    tables = require_object(profile.get("tables"), "tables")
    data = require_object(profile.get("data") if data is None else data, "data")
    customers = read_profile_table(tables, data, "customers", LegacyCustomer)
    accounts = read_profile_table(tables, data, "accounts", LegacyAccount)
    transactions = read_profile_table(tables, data, "transactions", LegacyTransaction)
    return LegacyRecords(
        customers=customers, accounts=accounts, transactions=transactions,
        date_format=date_format, bank_name=bank_name, account_type_mapping=account_types,
        direction_signs=signs, paise_per_unit=scale, transaction_unit=unit,
        source_columns={name: tables[name]["columns"] for name in ("customers", "accounts", "transactions")},
    )


def require_object(value: object, label: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    return value


def require_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be nonempty text")
    return value


def read_profile_table(tables: dict, data: dict, entity: str, row_type: type[LegacyRow]) -> tuple[LegacyRow, ...]:
    name, columns = source_table_columns(tables, entity, row_type._fields)
    attributes = [columns[field_name] for field_name in row_type._fields]

    raw_rows = data.get(name)
    if not isinstance(raw_rows, list):
        raise ValueError(f"data.{name} must be a list of rows")
    rows = []
    for index, raw in enumerate(raw_rows, 1):
        label = f"{name} row {index}"
        raw = require_object(raw, label)
        if any(attribute not in raw for attribute in attributes):
            missing = ", ".join(attribute for attribute in attributes if attribute not in raw)
            raise ValueError(f"{label} is missing source columns: {missing}")
        values = [raw[attribute] for attribute in attributes]
        for field_name, value in zip(row_type._fields, values):
            field_label = f"{label} {columns[field_name]}"
            if field_name in ("amount", "balance_paise"):
                if type(value) is not int or not -(2**63) <= value < 2**63:
                    raise ValueError(f"{field_label} must be a signed 64-bit whole number")
            else:
                require_text(value, field_label)
        rows.append(row_type(*values))
    return tuple(rows)


def source_table_columns(tables: dict, entity: str, fields: tuple[str, ...]) -> tuple[str, dict[str, str]]:
    table = require_object(tables.get(entity), f"tables.{entity}")
    name = require_text(table.get("name"), f"tables.{entity}.name")
    columns = require_object(table.get("columns"), f"tables.{entity}.columns")
    if columns.keys() != set(fields):
        raise ValueError(f"Configure source columns for {entity}: {', '.join(fields)}")
    return name, {field: require_text(columns[field], f"{entity}.{field}") for field in fields}
