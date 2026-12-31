"""Read legacy records in their source format."""

from dataclasses import dataclass
from typing import NamedTuple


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
    amount_rupees: int
    direction: str


@dataclass(frozen=True)
class LegacyRecords:
    customers: tuple[LegacyCustomer, ...]
    accounts: tuple[LegacyAccount, ...]
    transactions: tuple[LegacyTransaction, ...]
    date_format: str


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
    )
