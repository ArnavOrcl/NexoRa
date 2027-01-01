"""Read a bank profile's source tables from MySQL in one read-only snapshot."""

from contextlib import closing

from nexora.database_config import database_settings, required_setting
from nexora.source import (
    LegacyAccount, LegacyCustomer, LegacyRecords, LegacyTransaction, records_from_profile,
    require_object, source_table_columns,
)


def open_mysql_source():
    try:
        import mysql.connector
    except ImportError as error:
        raise ValueError("The MySQL source requires mysql-connector-python in the project environment") from error

    settings = database_settings()
    try:
        port = int(settings.get("NEXORA_MYSQL_PORT", "3306"))
    except ValueError as error:
        raise ValueError("NEXORA_MYSQL_PORT must be a valid TCP port") from error
    if not 1 <= port <= 65535:
        raise ValueError("NEXORA_MYSQL_PORT must be a valid TCP port")
    return mysql.connector.connect(
        host=required_setting("NEXORA_MYSQL_HOST", settings), port=port,
        database=required_setting("NEXORA_MYSQL_DATABASE", settings), user=required_setting("NEXORA_MYSQL_USER", settings),
        password=required_setting("NEXORA_MYSQL_PASSWORD", settings), connection_timeout=10,
    )


def mysql_identifier(name: str) -> str:
    if len(name) > 64 or any(ord(character) < 32 for character in name):
        raise ValueError("MySQL table and column names must be at most 64 characters without control characters")
    return "`" + name.replace("`", "``") + "`"


def read_mysql_source(profile: dict, *, connect=open_mysql_source) -> LegacyRecords:
    tables = require_object(profile.get("tables"), "tables")
    selections: dict[str, set[str]] = {}
    for entity, row_type in (("customers", LegacyCustomer), ("accounts", LegacyAccount), ("transactions", LegacyTransaction)):
        table, columns = source_table_columns(tables, entity, row_type._fields)
        selections.setdefault(table, set()).update(columns.values())
    queries = {
        table: f"SELECT {', '.join(mysql_identifier(column) for column in sorted(columns))} FROM {mysql_identifier(table)}"
        for table, columns in selections.items()
    }
    with closing(connect()) as connection:
        connection.start_transaction(isolation_level="REPEATABLE READ", consistent_snapshot=True, readonly=True)
        try:
            with closing(connection.cursor(dictionary=True)) as cursor:
                rows = {}
                for table, query in queries.items():
                    cursor.execute(query)
                    rows[table] = cursor.fetchall()
                return records_from_profile(profile, data=rows)
        finally:
            connection.rollback()
