"""Inspect a fictional source's shape and suggest reviewable column mappings."""

from dataclasses import dataclass
from json import load
from pathlib import Path

from nexora.ollama import request_ollama
from nexora.source import DECIMAL_TEXT, require_object

TARGET_FIELDS = {
    "customers": {"id": "customer identifier", "name": "customer display name", "date_of_birth": "birth date as text"},
    "accounts": {
        "id": "account identifier", "customer_id": "linked customer identifier",
        "balance_paise": "account balance in the profile's legacy unit", "type_code": "legacy account type code",
    },
    "transactions": {
        "id": "transaction identifier", "account_id": "linked account identifier",
        "amount": "unsigned amount in the source unit", "direction": "legacy debit or credit code",
    },
}


@dataclass(frozen=True)
class TableShape:
    name: str
    row_count: int
    column_types: dict[str, tuple[str, ...]]


def inspect_source(path: Path) -> tuple[TableShape, ...]:
    """Observe table names, row counts, and types without returning row values."""
    with path.open(encoding="utf-8") as profile_file:
        profile = require_object(load(profile_file), "source profile")
    data = require_object(profile.get("data"), "data")
    tables = []
    for name, rows in data.items():
        if not isinstance(rows, list):
            raise ValueError(f"data.{name} must be a list of rows")
        kinds: dict[str, set[str]] = {}
        counts: dict[str, int] = {}
        for index, raw in enumerate(rows, 1):
            row = require_object(raw, f"{name} row {index}")
            for column, value in row.items():
                kind = "decimal_text" if isinstance(value, str) and DECIMAL_TEXT.fullmatch(value) else type(value).__name__
                kinds.setdefault(column, set()).add(kind)
                counts[column] = counts.get(column, 0) + 1
        for column, count in counts.items():
            if count != len(rows):
                kinds[column].add("missing")
        tables.append(TableShape(name, len(rows), {column: tuple(sorted(types)) for column, types in kinds.items()}))
    return tuple(tables)


def propose_columns(tables: tuple[TableShape, ...]) -> dict:
    by_name = {table.name: table for table in tables}
    nullable_name = {"type": ["string", "null"]}
    properties = {}
    for entity, fields in TARGET_FIELDS.items():
        properties[entity] = object_schema({
            "name": nullable_name,
            "columns": object_schema({field: nullable_name for field in fields}),
        })

    proposal = request_ollama(
        "Suggest a source table and columns for each target entity. Use only the observed names and compatible types. "
        "For a column with ambiguous meaning or no match, choose null. If no table matches, choose null for its "
        "name and every column. Do not infer date formats, amount units or record links from their names. "
        "This is a proposal for human review. Return JSON matching the schema. ",
        {"source_tables": {name: table.column_types for name, table in by_name.items()}, "target_fields": TARGET_FIELDS},
        object_schema(properties),
        token_limit=512,
        timeout=60,
    )
    return validate_column_proposal(proposal, by_name)


def object_schema(properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def validate_column_proposal(proposal: object, tables: dict[str, TableShape]) -> dict:
    if not isinstance(proposal, dict) or proposal.keys() != TARGET_FIELDS.keys():
        raise ValueError("A column proposal must address customers, accounts, and transactions")
    for entity, fields in TARGET_FIELDS.items():
        mapping = proposal[entity]
        if not isinstance(mapping, dict) or set(mapping) != {"name", "columns"}:
            raise ValueError(f"Invalid table proposal for {entity}")
        columns = mapping["columns"]
        name = mapping["name"]
        if not isinstance(columns, dict) or columns.keys() != fields.keys():
            raise ValueError(f"The proposal must address every field in {entity}")
        if name is not None and (not isinstance(name, str) or name not in tables):
            raise ValueError(f"The proposal references an unknown table for {entity}")
        used_columns = set()
        for field, column in columns.items():
            if column is None:
                continue
            if name is None or not isinstance(column, str) or column not in tables[name].column_types:
                raise ValueError(f"The proposal references an unknown column for {entity}.{field}")
            expected_types = {"int", "decimal_text"} if field in ("amount", "balance_paise") else {"str", "decimal_text"}
            if not set(tables[name].column_types[column]) <= expected_types:
                raise ValueError(f"The proposed column {name}.{column} has incompatible values for {entity}.{field}")
            if column in used_columns:
                raise ValueError(f"The proposal uses {name}.{column} more than once for {entity}")
            used_columns.add(column)
    return proposal
