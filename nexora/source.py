"""Read legacy records in their source format."""

import re
from dataclasses import dataclass, field
from decimal import Decimal
from json import load
from pathlib import Path
from typing import NamedTuple, TypeVar

DEMO_ACCOUNT_TYPES = {"SAV": "SAVINGS", "CUR": "CURRENT"}
DEMO_DIRECTION_SIGNS = {"DEBIT": -1, "CREDIT": 1}
DATE_FORMATS = {"DD/MM/YYYY": "%d/%m/%Y", "MM/DD/YYYY": "%m/%d/%Y", "YYYY-MM-DD": "%Y-%m-%d"}
DECIMAL_TEXT = re.compile(r"[+-]?\d{1,40}(?:\.\d{1,40})?", flags=re.ASCII)


class LegacyCustomer(NamedTuple):
    id: str
    name: str
    date_of_birth: str


class LegacyAccount(NamedTuple):
    id: str
    customer_id: str
    balance_paise: int | str
    type_code: str


class LegacyTransaction(NamedTuple):
    id: str
    account_id: str
    amount: int | str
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
    account_type_descriptions: dict[str, str] = field(default_factory=dict)
    currency_code: str = "INR"
    minor_unit: str = "paise"
    balance_minor_units_per_unit: int = 1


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
        account_type_descriptions={"SAVINGS": "Savings deposit", "CURRENT": "Current or checking account"},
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
    legacy_date_pattern(date_format)
    account_types = require_object(profile.get("account_type_mapping"), "account_type_mapping")
    for code, target in account_types.items():
        require_text(code, "account type source code")
        require_text(target, f"staging type for {code}")
    descriptions = require_object(profile.get("account_type_descriptions", {}), "account_type_descriptions")
    for target, description in descriptions.items():
        require_text(target, "account type")
        require_text(description, f"description for {target}")

    transaction = require_object(profile.get("transaction"), "transaction")
    unit = require_text(transaction.get("source_unit"), "transaction.source_unit")
    scale = transaction.get("minor_units_per_source_unit", transaction.get("paise_per_unit"))
    if type(scale) is not int or scale < 1:
        raise ValueError("transaction.minor_units_per_source_unit must be a positive whole number")
    currency = require_object(profile.get("currency", {"code": "INR", "minor_unit": "paise"}), "currency")
    currency_code = require_text(currency.get("code"), "currency.code")
    minor_unit = require_text(currency.get("minor_unit"), "currency.minor_unit")
    balance_scale = currency.get("balance_minor_units_per_source_unit", 1)
    if type(balance_scale) is not int or balance_scale < 1:
        raise ValueError("currency.balance_minor_units_per_source_unit must be a positive whole number")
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
        account_type_descriptions=descriptions, currency_code=currency_code, minor_unit=minor_unit,
        balance_minor_units_per_unit=balance_scale,
    )


def legacy_date_pattern(date_format: str) -> str:
    pattern = DATE_FORMATS.get(date_format, date_format)
    if "%Y" not in pattern or "%d" not in pattern or not any(month in pattern for month in ("%m", "%b", "%B")):
        raise ValueError(f"Unsupported legacy date format: {date_format!r}")
    return pattern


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
        for index, (field_name, value) in enumerate(zip(row_type._fields, values, strict=True)):
            field_label = f"{label} {columns[field_name]}"
            if field_name in ("amount", "balance_paise"):
                if isinstance(value, Decimal):
                    values[index] = str(value)
                elif type(value) is not int and not (isinstance(value, str) and DECIMAL_TEXT.fullmatch(value)):
                    raise ValueError(f"{field_label} must be an integer or exact decimal")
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
