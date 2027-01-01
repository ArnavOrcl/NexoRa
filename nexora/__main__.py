"""Run the first NexoRA migration demo with `python -m nexora`."""

from argparse import ArgumentParser
from dataclasses import asdict
from functools import partial
from json import dumps
from pathlib import Path
from sqlite3 import Error as SQLiteError
from sys import stderr

from nexora.demo import SCENARIOS, run_demo
from nexora.discovery import inspect_source, propose_columns
from nexora.history import record_run
from nexora.mapping import source_account_codes, target_account_types
from nexora.mysql_source import read_mysql_source
from nexora.ollama import MODEL, ask_ollama, propose_account_mappings
from nexora.oracle_staging import OracleStaging
from nexora.source import load_source_profile, read_demo_source, read_source_profile
from nexora.staging import SQLiteStaging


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
    parser.add_argument("--source-profile", type=Path, help="Read fictional records and source conventions from a JSON profile.")
    parser.add_argument("--mysql-source", action="store_true", help="Read from the configured MySQL demo database using the source profile.")
    parser.add_argument("--oracle-staging", action="store_true", help="Write to the configured Oracle demo staging schema.")
    parser.add_argument("--setup-staging", action="store_true", help="Create missing Oracle demo staging tables before loading.")
    mapping_options = parser.add_mutually_exclusive_group()
    mapping_options.add_argument("--inspect-source", action="store_true", help="Print source tables, columns, and observed types without loading records.")
    mapping_options.add_argument("--propose-columns", action="store_true", help="Ask the Mapping Agent for a draft table and column mapping.")
    mapping_options.add_argument("--propose-mapping", action="store_true", help="Ask the Mapping Agent for a reviewable proposal without loading records.")
    mapping_options.add_argument("--approve-mapping", action="append", metavar="SOURCE=TARGET", help="Apply one explicitly approved mapping per legacy account code.")
    args = parser.parse_args()
    if args.setup_staging and not args.oracle_staging:
        parser.error("--setup-staging requires --oracle-staging")
    if args.mysql_source and args.source_profile is None:
        parser.error("--mysql-source requires a --source-profile with approved table and column mappings")
    if args.inspect_source or args.propose_columns:
        if args.source_profile is None or args.scenario != "clean" or args.approve_retry or args.ai or args.mysql_source or args.oracle_staging:
            parser.error("Source inspection and column proposals require --source-profile and run separately from migration")
        try:
            tables = inspect_source(args.source_profile)
            report = {"tables": propose_columns(tables)} if args.propose_columns else {"source_tables": [asdict(table) for table in tables]}
        except (OSError, ValueError) as error:
            print(f"Could not prepare source report: {error}")
            return 1
        print(dumps(report, indent=2, ensure_ascii=False))
        if args.propose_columns:
            print("Review the proposed columns and resolve any null entries before adding them to the source profile.", file=stderr)
        return 0
    if args.approve_retry and args.scenario != "missing-account":
        parser.error("--approve-retry requires --scenario missing-account")
    try:
        if args.mysql_source:
            source = read_mysql_source(load_source_profile(args.source_profile))
        else:
            source = read_source_profile(args.source_profile) if args.source_profile else read_demo_source()
    except (OSError, ValueError) as error:
        parser.error(f"Cannot read source records: {error}")
    except Exception as error:
        if not args.mysql_source:
            raise
        parser.error(f"MySQL source read failed ({type(error).__name__}). Check access and the configured source schema.")

    if args.propose_mapping:
        if args.scenario != "clean" or args.approve_retry or args.ai or args.oracle_staging:
            parser.error("--propose-mapping runs separately from the migration and recovery options")
        try:
            proposals = propose_account_mappings(
                source_account_codes(source), target_account_types(source), source.account_type_descriptions,
            )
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
            source_reader=lambda: source,
            staging_factory=partial(OracleStaging, initialize=args.setup_staging) if args.oracle_staging else SQLiteStaging,
        )
    except ValueError as error:
        parser.error(str(error))
    except Exception as error:
        if not args.oracle_staging:
            raise
        parser.error(f"Oracle staging failed ({type(error).__name__}). Check access and the configured staging schema.")
    try:
        saved = record_run(args.scenario, result, retry_approved=args.approve_retry, approved_mapping=approved)
    except (OSError, SQLiteError):
        print("Run history could not be saved locally.")
    else:
        print(f"Run ID: {saved.id}")
    if result.staging_reference is not None:
        print(f"Oracle staging run ID: {result.staging_reference}")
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
