"""Create and verify the app-owned tables in an approved Oracle demo schema."""

import re
from contextlib import closing
from pathlib import Path

SCHEMA_FILE = Path(__file__).resolve().parents[1] / "sql" / "oracle" / "staging_schema.sql"
TIMESTAMP_COLUMN = "LAST_UPDATED_AT"
TIMESTAMP_TYPE = "TIMESTAMP WITH TIME ZONE"
REQUIRED_COLUMNS = {
    "STAGE_RUNS": {"RUN_ID": "VARCHAR2"},
    "STAGE_CUSTOMERS": {"RUN_ID": "VARCHAR2", "ID": "VARCHAR2", "NAME": "VARCHAR2", "DATE_OF_BIRTH": "DATE"},
    "STAGE_ACCOUNTS": {
        "RUN_ID": "VARCHAR2", "ID": "VARCHAR2", "CUSTOMER_ID": "VARCHAR2", "BALANCE_PAISE": "NUMBER", "ACCOUNT_TYPE": "VARCHAR2",
    },
    "STAGE_TRANSACTIONS": {"RUN_ID": "VARCHAR2", "ID": "VARCHAR2", "ACCOUNT_ID": "VARCHAR2", "AMOUNT_PAISE": "NUMBER"},
    "STAGE_RUN_REPORTS": {"RUN_ID": "VARCHAR2", "ARCHIVED_AT": "TIMESTAMP WITH TIME ZONE", "REPORT_JSON": "CLOB"},
    "STAGE_OWNER_CORRECTIONS": {"RUN_ID": "VARCHAR2", "APPLIED_AT": "TIMESTAMP WITH TIME ZONE", "REPORT_JSON": "CLOB"},
}
EXPECTED_PRIMARY_KEYS = {table: ("RUN_ID", "ID") for table in REQUIRED_COLUMNS} | {
    "STAGE_RUNS": ("RUN_ID",), "STAGE_RUN_REPORTS": ("RUN_ID",), "STAGE_OWNER_CORRECTIONS": ("RUN_ID",),
}


def schema_statements() -> dict[str, str]:
    sql = "\n".join(line for line in SCHEMA_FILE.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("--"))
    statements = {}
    for statement in sql.split(";"):
        statement = statement.strip()
        if not statement:
            continue
        match = re.match(r"CREATE TABLE\s+([A-Z_]+)\s*\(", statement, re.IGNORECASE)
        if match is None or match[1].upper() in statements:
            raise ValueError("The bundled Oracle staging script must contain one CREATE TABLE per staging table")
        statements[match[1].upper()] = statement
    if statements.keys() != REQUIRED_COLUMNS.keys():
        raise ValueError("The bundled Oracle staging script does not match the required tables")
    return statements


def inspect_schema(cursor) -> dict[str, dict[str, str]]:
    names = ", ".join(f":t{index}" for index in range(len(REQUIRED_COLUMNS)))
    parameters = {f"t{index}": name for index, name in enumerate(REQUIRED_COLUMNS)}
    cursor.execute(
        "SELECT c.table_name, c.column_name, c.data_type FROM user_tab_columns c "
        "JOIN user_tables t ON t.table_name = c.table_name "
        f"WHERE c.table_name IN ({names})",
        parameters,
    )
    existing: dict[str, dict[str, str]] = {}
    for table, column, data_type in cursor.fetchall():
        existing.setdefault(table, {})[column] = re.sub(r"\(\d+\)", "", data_type)
    cursor.execute(
        "SELECT c.table_name, k.column_name FROM user_constraints c JOIN user_cons_columns k "
        "ON c.constraint_name = k.constraint_name AND c.table_name = k.table_name "
        "WHERE c.constraint_type = 'P' AND c.status = 'ENABLED' AND c.validated = 'VALIDATED' "
        f"AND c.table_name IN ({names}) ORDER BY c.table_name, k.position",
        parameters,
    )
    primary_keys: dict[str, list[str]] = {}
    for table, column in cursor.fetchall():
        primary_keys.setdefault(table, []).append(column)

    for table, columns in existing.items():
        if any(columns.get(column) != data_type for column, data_type in REQUIRED_COLUMNS[table].items()):
            raise ValueError(f"Oracle staging table {table} has incompatible columns. Use the current staging schema.")
        if tuple(primary_keys.get(table, ())) != EXPECTED_PRIMARY_KEYS[table]:
            raise ValueError(f"Oracle staging table {table} has an incompatible primary key. Use the current staging schema.")
        if TIMESTAMP_COLUMN in columns and columns[TIMESTAMP_COLUMN] != TIMESTAMP_TYPE:
            raise ValueError(f"Oracle staging table {table} has an incompatible {TIMESTAMP_COLUMN} type.")
    return existing


def apply_schema_change(cursor, statement: str, already_exists_code: int) -> None:
    try:
        cursor.execute(statement)
    except Exception as error:
        detail = error.args[0] if error.args else None
        if getattr(detail, "code", None) != already_exists_code:
            raise


def ensure_oracle_schema(connection) -> None:
    statements = schema_statements()
    with closing(connection.cursor()) as cursor:
        existing = inspect_schema(cursor)
        changed = False
        for table, statement in statements.items():
            if table not in existing:
                apply_schema_change(cursor, statement, 955)
                changed = True
            elif TIMESTAMP_COLUMN not in existing[table]:
                # Existing rows have no reliably recorded modification time.
                apply_schema_change(cursor, f"ALTER TABLE {table} ADD ({TIMESTAMP_COLUMN} {TIMESTAMP_TYPE})", 1430)
                changed = True
        current = inspect_schema(cursor) if changed else existing
        if current.keys() != statements.keys() or any(TIMESTAMP_COLUMN not in columns for columns in current.values()):
            raise ValueError("Oracle staging setup did not produce all required tables")
