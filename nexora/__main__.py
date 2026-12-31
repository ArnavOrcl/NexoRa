"""Run the first NexoRA migration demo with `python -m nexora`."""

from argparse import ArgumentParser

from nexora.demo import SCENARIOS, run_demo
from nexora.migration import DEMO_RECORDS


def main() -> int:
    parser = ArgumentParser(description="Run a fictional banking migration.")
    parser.add_argument("--scenario", choices=SCENARIOS, default="clean")
    parser.add_argument("--approve-retry", action="store_true", help="Approve the missing-account retry.")
    args = parser.parse_args()
    if args.approve_retry and args.scenario != "missing-account":
        parser.error("--approve-retry requires --scenario missing-account")

    result = run_demo(args.scenario, approve_retry=args.approve_retry)
    if result.initial:
        print("Cutover blocked. Reconciliation found differences.")
        for issue in result.initial:
            print(
                f"{issue.table}/{issue.record_id} {issue.field} "
                f"expected {issue.expected!r}, found {issue.actual!r}"
            )
    if result.recommendation is not None:
        print(f"Recommended retry: {result.recommendation.explanation}")
        if result.after_retry is not None:
            print(f"Approved retry completed for account {result.recommendation.account_id}.")
    if result.remaining:
        if result.after_retry is not None:
            print("Cutover remains blocked after the retry.")
        return 1

    print(
        f"Reconciliation passed for {len(DEMO_RECORDS.customers)} customers, "
        f"{len(DEMO_RECORDS.accounts)} accounts, and "
        f"{len(DEMO_RECORDS.transactions)} transactions."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
