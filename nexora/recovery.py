"""Build a retry recommendation from reconciliation evidence."""

from dataclasses import dataclass

from nexora.migration import Discrepancy, Records


def recommend_owner_correction(issues: list[Discrepancy]) -> Discrepancy | None:
    """Offer an owner correction only when it accounts for the entire discrepancy."""
    if len(issues) != 1:
        return None
    issue = issues[0]
    if (
        issue.table == "accounts" and issue.field == "customer_id"
        and isinstance(issue.expected, str) and isinstance(issue.actual, str)
        and issue.expected and issue.actual and issue.expected != issue.actual
    ):
        return issue
    return None


@dataclass(frozen=True)
class RetryRecommendation:
    account_id: str
    transaction_ids: tuple[str, ...]
    explanation: str


def recommend_retry(source: Records, issues: list[Discrepancy]) -> RetryRecommendation | None:
    """Recommend a retry when a missing account explains every discrepancy."""
    missing_accounts = [issue.record_id for issue in issues if issue.table == "accounts"]
    if len(missing_accounts) != 1:
        return None

    account_id = missing_accounts[0]
    transaction_ids = tuple(row.id for row in source.transactions if row.account_id == account_id)
    expected_issues = {Discrepancy("accounts", account_id, "record", "present", None)}
    expected_issues.update(
        Discrepancy("transactions", transaction_id, "record", "present", None)
        for transaction_id in transaction_ids
    )
    if set(issues) != expected_issues or not any(row.id == account_id for row in source.accounts):
        return None

    if transaction_ids:
        related = ", ".join(transaction_ids)
        explanation = (
            f"Account {account_id} is missing from staging. The source links "
            f"the following transactions to it: {related}. Retry the account first, "
            "then load its transactions and rerun reconciliation."
        )
    else:
        explanation = f"Account {account_id} is missing from staging. Retry it and rerun reconciliation."
    return RetryRecommendation(account_id, transaction_ids, explanation)
