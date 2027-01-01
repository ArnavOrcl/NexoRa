"""The staging operations used by the migration workflow."""

from collections.abc import Callable
from typing import Protocol

from nexora.migration import Discrepancy, Records, compare_records, create_staging, load_records, read_staging, retry_account
from nexora.recovery import recommend_owner_correction


class Staging(Protocol):
    reference: str | None
    updated_at: dict[str, dict[str, str | None]] | None

    def load(self, records: Records) -> None: ...
    def read(self) -> Records: ...
    def change_owner(self, account_id: str, customer_id: str) -> None: ...
    def retry(self, expected: Records, account_id: str) -> None: ...
    def close(self) -> None: ...


class SQLiteStaging:
    reference = None
    updated_at = None

    def __init__(self):
        self.database = create_staging()

    def load(self, records: Records) -> None:
        load_records(self.database, records)

    def read(self) -> Records:
        return read_staging(self.database)

    def change_owner(self, account_id: str, customer_id: str) -> None:
        self.database.execute("UPDATE accounts SET customer_id = ? WHERE id = ?", (customer_id, account_id))

    def apply_owner_correction(
        self, expected: Records, correction: Discrepancy, *, on_stage: Callable[[str], None],
    ) -> Records:
        with self.database:
            on_stage("verify-owner")
            if recommend_owner_correction([correction]) is None or compare_records(expected, self.read()) != [correction]:
                raise ValueError("The staged owner no longer matches the reviewed correction.")
            on_stage("apply-owner")
            update = self.database.execute(
                "UPDATE accounts SET customer_id = ? WHERE id = ? AND customer_id = ?",
                (correction.expected, correction.record_id, correction.actual),
            )
            if update.rowcount != 1:
                raise ValueError("The account owner changed before the update.")
            on_stage("recheck")
            staged = self.read()
            if compare_records(expected, staged):
                raise ValueError("Verification found differences after the correction.")
            return staged

    def retry(self, expected: Records, account_id: str) -> None:
        retry_account(self.database, expected, account_id)

    def close(self) -> None:
        self.database.close()
