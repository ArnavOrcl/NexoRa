"""Apply reviewer-defined column rules to the fictional legacy snapshot."""

import re
from dataclasses import dataclass

from nexora.mapping import validate_approved_mappings
from nexora.migration import Account, Customer, Records, Transaction, convert_customer, convert_transaction, money_in_minor_units
from nexora.source import DEMO_ACCOUNT_TYPES, LegacyAccount, LegacyCustomer, LegacyRecords, LegacyTransaction


def legacy_value(legacy: LegacyCustomer | LegacyAccount | LegacyTransaction, field: str, *, unit: str = "rupees") -> str | int:
    if field == "account_type":
        return legacy.type_code
    if field == "amount_paise":
        return f"{legacy.amount} {unit} + {legacy.direction}"
    return getattr(legacy, field)


RULE_LABELS = {
    "copy": "Copy as-is",
    "prefix": "Add a prefix",
    "trim": "Trim spaces",
    "upper": "Uppercase",
    "lower": "Lowercase",
    "source-date": "Use declared date format",
    "day-first": "Read DD/MM/YYYY",
    "month-first": "Read MM/DD/YYYY",
    "scale": "Multiply by a whole number",
    "source-balance": "Use the profile balance conversion",
    "map-codes": "Map legacy codes",
    "debit-negative": "Use source units and directions",
    "credit-negative": "Reverse the declared directions",
}


@dataclass(frozen=True)
class ColumnRule:
    source: str
    target: str
    operations: tuple[str, ...]
    setting_label: str = ""
    default_setting: str = ""


ID_RULES = ("copy", "prefix")
COLUMN_RULES = {
    "customers": (
        ColumnRule("id", "id", ID_RULES, "Prefix, for example C-"),
        ColumnRule("name", "name", ("copy", "trim", "upper", "lower")),
        ColumnRule("date_of_birth", "date_of_birth", ("source-date", "day-first", "month-first")),
    ),
    "accounts": (
        ColumnRule("id", "id", ID_RULES, "Prefix, for example A-"),
        ColumnRule("customer_id", "customer_id", ID_RULES, "Use the customer ID prefix"),
        ColumnRule("balance_paise", "balance_paise", ("source-balance", "copy", "scale"), "Multiplier, for example 100", "1"),
        ColumnRule("type_code", "account_type", ("map-codes",), "Legacy=staging pairs"),
    ),
    "transactions": (
        ColumnRule("id", "id", ID_RULES, "Prefix, for example T-"),
        ColumnRule("account_id", "account_id", ID_RULES, "Use the account ID prefix"),
        ColumnRule("amount + direction", "amount_paise", ("debit-negative", "credit-negative")),
    ),
}


def default_manual_rules(source: LegacyRecords | None = None) -> dict[str, str]:
    settings = {}
    for table, columns in COLUMN_RULES.items():
        for column in columns:
            key = f"manual_{table}_{column.target}"
            settings[key] = column.operations[0]
            if column.setting_label:
                setting = column.default_setting
                if column.target == "account_type":
                    mapping = DEMO_ACCOUNT_TYPES if source is None else source.account_type_mapping
                    if source is not None:
                        observed = {account.type_code for account in source.accounts}
                        mapping = {code: target for code, target in mapping.items() if code in observed}
                    setting = ", ".join(f"{code}={target}" for code, target in mapping.items())
                settings[f"{key}_setting"] = setting
    return settings


def compile_rule(column: ColumnRule, operation: str, setting: str, source: LegacyRecords):
    if operation not in column.operations:
        raise ValueError(f"Choose a supported rule for {column.target}.")
    if operation == "map-codes":
        mapping = {}
        for pair in setting.split(",") if setting.strip() else ():
            code, separator, target = (part.strip() for part in pair.partition("="))
            if not separator or not code or not target or code in mapping:
                raise ValueError("Enter one LEGACY=TARGET mapping for each observed account code.")
            mapping[code] = target
        validate_approved_mappings(mapping, source)
        return lambda row: mapping[row.type_code]
    if operation in ("source-date", "day-first", "month-first"):
        date_format = {"source-date": source.date_format, "day-first": "DD/MM/YYYY", "month-first": "MM/DD/YYYY"}[operation]
        return lambda row: convert_customer(row, source_date_format=date_format).date_of_birth
    if operation in ("debit-negative", "credit-negative"):
        sign = 1 if operation == "debit-negative" else -1
        return lambda row: convert_transaction(
            row, direction_signs=source.direction_signs, paise_per_unit=source.paise_per_unit,
        ).amount_paise * sign
    if operation == "source-balance":
        return lambda row: money_in_minor_units(row.balance_paise, source.balance_minor_units_per_unit, f"Account {row.id} balance")
    if operation == "scale":
        if not re.fullmatch(r"[0-9]{1,18}", setting) or int(setting) == 0:
            raise ValueError(f"Enter a positive whole-number multiplier for {column.target}.")
        factor = int(setting)
        return lambda row: money_in_minor_units(getattr(row, column.source), factor, f"Account {row.id} balance")
    if operation == "prefix":
        if not setting or len(setting) > 80:
            raise ValueError(f"Enter a prefix of 1 to 80 characters for {column.target}.")
        return lambda row: setting + getattr(row, column.source)
    if operation == "copy":
        if column.target == "balance_paise":
            return lambda row: money_in_minor_units(row.balance_paise, 1, f"Account {row.id} balance")
        return lambda row: getattr(row, column.source)
    transform = {"trim": str.strip, "upper": str.upper, "lower": str.lower}[operation]
    return lambda row: transform(getattr(row, column.source))


def build_manual_records(source: LegacyRecords, values: dict[str, str]) -> Records:
    if values.keys() != default_manual_rules().keys():
        raise ValueError("The custom mapping must include one rule for every staging attribute.")

    rows = {}
    for table, record_type in (("customers", Customer), ("accounts", Account), ("transactions", Transaction)):
        rules = []
        for column in COLUMN_RULES[table]:
            key = f"manual_{table}_{column.target}"
            rules.append(compile_rule(column, values[key], values.get(f"{key}_setting", ""), source))
        rows[table] = tuple(record_type(*(apply(row) for apply in rules)) for row in getattr(source, table))
        for row in rows[table]:
            for field, value in row._asdict().items():
                if isinstance(value, str) and (not value.strip() or len(value) > 160):
                    raise ValueError(f"The rule for {table}.{field} produced an empty or oversized value.")
                if isinstance(value, int) and not -(2**63) <= value < 2**63:
                    raise ValueError(f"The rule for {table}.{field} produced an amount outside the staging range.")
    result = Records(**rows)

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
