"""Validate user-entered target values for the fictional migration demo."""

import re
from datetime import date
from collections.abc import Iterator

from nexora.mapping import ACCOUNT_TYPES
from nexora.migration import Account, Customer, Records, Transaction, convert_records
from nexora.source import LegacyAccount, LegacyCustomer, LegacyRecords, LegacyTransaction


def legacy_value(legacy: LegacyCustomer | LegacyAccount | LegacyTransaction, field: str) -> str | int:
    if field == "account_type":
        return legacy.type_code
    if field == "amount_paise":
        return f"{legacy.amount_rupees} rupees + {legacy.direction}"
    return getattr(legacy, field)


def staged_fields(source: LegacyRecords) -> Iterator[tuple[str, int, str, str, str, str | int, str | int]]:
    """Yield each editable field with its raw source value and default target value."""
    defaults = convert_records(source)
    for table in ("customers", "accounts", "transactions"):
        for index, (legacy, target) in enumerate(zip(getattr(source, table), getattr(defaults, table))):
            for field, value in target._asdict().items():
                before = legacy_value(legacy, field)
                yield table, index, legacy.id, field, f"manual_{table}_{index}_{field}", before, value


def build_manual_records(source: LegacyRecords, values: dict[str, str]) -> Records:
    fields = tuple(staged_fields(source))
    if values.keys() != {key for _, _, _, _, key, _, _ in fields}:
        raise ValueError("The custom mapping must include one value for every staging field.")

    rows = {}
    for table, index, record_id, field, key, _, _ in fields:
        value = values[key].strip()
        label = f"{record_id} {field}"
        if not value or len(value) > 160:
            raise ValueError(f"Enter a value of 1 to 160 characters for {label}.")
        if field in ("balance_paise", "amount_paise"):
            if not re.fullmatch(r"-?[0-9]{1,19}", value) or not -(2**63) <= int(value) < 2**63:
                raise ValueError(f"Enter a whole number of paise for {label}.")
            value = int(value)
        elif field == "date_of_birth":
            try:
                valid = date.fromisoformat(value).isoformat() == value
            except ValueError:
                valid = False
            if not valid:
                raise ValueError(f"Enter a valid date in YYYY-MM-DD format for {label}.")
        elif field == "account_type" and value not in ACCOUNT_TYPES:
            raise ValueError(f"Enter SAVINGS or CURRENT for {label}.")
        rows.setdefault((table, index), {})[field] = value

    result = Records(
        customers=tuple(Customer(**row) for (table, _), row in rows.items() if table == "customers"),
        accounts=tuple(Account(**row) for (table, _), row in rows.items() if table == "accounts"),
        transactions=tuple(Transaction(**row) for (table, _), row in rows.items() if table == "transactions"),
    )

    for table in ("customers", "accounts", "transactions"):
        records = getattr(result, table)
        if len({row.id for row in records}) != len(records):
            raise ValueError(f"Use unique IDs in the {table} table.")
    customer_ids = {row.id for row in result.customers}
    for account in result.accounts:
        if account.customer_id not in customer_ids:
            raise ValueError(f"Account {account.id} refers to customer {account.customer_id}, which is missing.")
    account_ids = {row.id for row in result.accounts}
    for transaction in result.transactions:
        if transaction.account_id not in account_ids:
            raise ValueError(f"Transaction {transaction.id} refers to account {transaction.account_id}, which is missing.")
    return result
