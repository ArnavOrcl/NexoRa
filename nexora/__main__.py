"""Run the first NexoRA migration demo with `python -m nexora`."""

from argparse import ArgumentParser
from sqlite3 import Error as SQLiteError

from nexora.demo import SCENARIOS, run_demo
from nexora.history import record_run
from nexora.mapping import source_account_codes
from nexora.ollama import MODEL, ask_ollama, propose_account_mappings
from nexora.source import read_demo_source


def parse_mapping_approvals(entries: list[str]) -> dict[str, str]:
    mapping = {}
    for entry in entries:
        code, separator, target = entry.partition("=")
        if not separator or not code or not target or code in mapping:
            raise ValueError("Use one --approve-mapping SOURCE=TARGET per source code")
        mapping[code] = target
    return mapping


def main() -> int:
    parser = ArgumentParser(description="Run a fictional banking migration.")
    parser.add_argument("--scenario", choices=SCENARIOS, default="clean")
    parser.add_argument("--approve-retry", action="store_true", help="Approve the missing-account retry.")
    parser.add_argument("--ai", action="store_true", help=f"Investigate with local Ollama model {MODEL}.")
    mapping_options = parser.add_mutually_exclusive_group()
    mapping_options.add_argument("--propose-mapping", action="store_true", help="Ask the Mapping Agent for a reviewable proposal without loading records.")
    mapping_options.add_argument("--approve-mapping", action="append", metavar="SOURCE=TARGET", help="Apply one explicitly approved mapping per legacy account code.")
    args = parser.parse_args()
    if args.approve_retry and args.scenario != "missing-account":
        parser.error("--approve-retry requires --scenario missing-account")

    if args.propose_mapping:
        if args.scenario != "clean" or args.approve_retry or args.ai:
            parser.error("--propose-mapping runs separately from the migration and recovery options")
        try:
            proposals = propose_account_mappings(source_account_codes(read_demo_source()))
        except (OSError, ValueError) as error:
            print(f"Mapping Agent unavailable: {error}")
            return 1
        print(f"Mapping Agent ({MODEL}) — proposals for review")
        for proposal in proposals:
            target = proposal.target_type or "Needs review"
            print(f"{proposal.source_code} -> {target}: {proposal.reason}")
        print("No migration was run. Apply reviewed rules with --approve-mapping SOURCE=TARGET.")
        return 0

    try:
        approved = parse_mapping_approvals(args.approve_mapping) if args.approve_mapping else None
        result = run_demo(
            args.scenario,
            approve_retry=args.approve_retry,
            investigator=ask_ollama if args.ai else None,
            approved_account_mapping=approved,
        )
    except ValueError as error:
        parser.error(str(error))
    try:
        saved = record_run(args.scenario, result, retry_approved=args.approve_retry, approved_mapping=approved)
    except (OSError, SQLiteError):
        print("Run history could not be saved locally.")
    else:
        print(f"Run ID: {saved.id}")
    if result.initial:
        print("Cutover blocked. Reconciliation found differences.")
        for issue in result.initial:
            print(
                f"{issue.table}/{issue.record_id} {issue.field} "
                f"expected {issue.expected!r}, found {issue.actual!r}"
            )
    if result.investigation is not None:
        print(f"AI investigation ({MODEL}): {result.investigation.explanation}")
        print(f"Evidence steps cited: {result.investigation.evidence_steps}")
        for index, step in enumerate(result.investigation.trace, 1):
            print(f"  {index}. {step.call.name}: {step.data}")
    if result.investigation_error is not None:
        print(result.investigation_error)
    if result.recommendation is not None:
        print(f"Recommended retry: {result.recommendation.explanation}")
        if result.after_retry is not None:
            print(f"Approved retry completed for account {result.recommendation.account_id}.")
    if result.remaining:
        if result.after_retry is not None:
            print("Cutover remains blocked after the retry.")
        return 1

    print(
        f"Reconciliation passed for {len(result.expected.customers)} customers, "
        f"{len(result.expected.accounts)} accounts, and "
        f"{len(result.expected.transactions)} transactions."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
