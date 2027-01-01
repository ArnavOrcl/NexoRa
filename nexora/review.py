"""Serve the NexoRA review demo on the local machine."""

from argparse import ArgumentParser
from contextlib import closing
from dataclasses import dataclass, replace
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from json import dumps
from pathlib import Path
from sqlite3 import Error as SQLiteError
from threading import Lock
from time import monotonic
from urllib.parse import parse_qs, urlencode
from uuid import uuid4

from nexora.demo import SCENARIOS, DemoResult, prepare_migration, run_demo
from nexora.history import build_run_evidence, prepare_owner_correction, read_run, recent_runs, record_run
from nexora.history_view import render_history, render_saved_run
from nexora.investigation import Investigation, ToolResult
from nexora.layout import workspace_sidebar
from nexora.manual import COLUMN_RULES, RULE_LABELS, build_manual_records, default_manual_rules, legacy_value
from nexora.mapping import MAX_ACCOUNT_TYPE_LENGTH, MappingProposal, source_account_codes, target_account_types, validate_approved_mappings
from nexora.migration import Discrepancy, Records, convert_transaction
from nexora.mysql_source import read_mysql_source
from nexora.oracle_staging import ORACLE_LOAD_STATEMENTS, UPDATE_OWNER, OracleStaging, archive_oracle_report
from nexora.ollama import MODEL, ask_ollama, propose_account_mappings
from nexora.source import (
    LegacyAccount, LegacyCustomer, LegacyRecords, LegacyTransaction, load_source_profile, read_demo_source, read_source_profile,
)
from nexora.staging import SQLiteStaging, Staging

STATIC_FILES = {
    "/review.css": (Path(__file__).with_name("review.css"), "text/css; charset=utf-8"),
    "/assets/website-hero-background.png": (
        Path(__file__).resolve().parents[1] / "assets" / "website-hero-background.png", "image/png"
    ),
    "/assets/bankIcon-no-bg.png": (
        Path(__file__).resolve().parents[1] / "assets" / "bankIcon-no-bg.png", "image/png"
    ),
}
SCENARIO_DESCRIPTIONS = {
    "wrong-owner": "Investigate an account linked to the wrong customer.",
    "missing-account": "Investigate missing records and approve a retry.",
}
DEFAULT_REVIEW_SCENARIO = "wrong-owner"

@dataclass(frozen=True)
class OracleApproval:
    scenario: str
    source: LegacyRecords
    approved_mapping: dict[str, str] | None
    manual_values: dict[str, str] | None
    expires_at: float

def difference_table(issues: list[Discrepancy]) -> str:
    rows = "".join(
        f"<tr><td>{escape(issue.table.rstrip('s').title())} <code>{escape(issue.record_id)}</code></td>"
        f"<td>{escape(FIELD_LABELS.get(issue.field, issue.field))}</td>"
        f"<td>{escape(display_value(issue.expected))}</td>"
        f'<td><span class="observed-value">{escape(display_value(issue.actual))}</span></td></tr>'
        for issue in issues
    )
    return (
        '<div class="table-scroll difference-table"><table><thead><tr><th>Record</th><th>What was checked</th>'
        f'<th>Expected</th><th>In staging</th></tr></thead><tbody>{rows}</tbody></table></div>'
    )


FIELD_LABELS = {
    "record": "Whether the row exists",
    "customer_id": "Customer who owns the account",
    "account_id": "Linked account",
    "balance_paise": "Account balance (minor units)",
    "amount_paise": "Transaction amount (minor units)",
    "name": "Customer name",
}


STAGING_COLUMNS = {
    "customers": ("Customer ID", "Name", "Date of birth"),
    "accounts": ("Account ID", "Customer ID", "Balance (minor units)", "Account type"),
    "transactions": ("Transaction ID", "Account ID", "Amount (minor units)"),
}


def display_value(value: str | int | None) -> str:
    if value is None:
        return "Missing"
    if value == "present":
        return "Present"
    return str(value)


def staging_table(
    title: str, columns: tuple[str, ...], result: DemoResult
) -> str:
    table = title.lower()
    rows = getattr(result.staged, table)
    display_rows = rows
    if result.staging_reference is not None:
        timestamps = (result.staged_updated_at or {}).get(table, {})
        columns += ("Last updated (UTC)",)
        display_rows = tuple((*row, timestamps.get(row.id) or "Unknown") for row in rows)
    headings = "".join(f'<th scope="col">{escape(column)}</th>' for column in columns)
    body = "".join(
        f'<tr><th scope="row"><code>{escape(str(row[0]))}</code></th>'
        + "".join(f'<td>{escape(f"{value:,}" if isinstance(value, int) else value)}</td>' for value in row[1:])
        + '</tr>'
        for row in display_rows
    )
    if not rows:
        body = f'<tr><td colspan="{len(columns)}">No staged rows.</td></tr>'
    return (
        f'<section class="staging-table staging-page" data-table="{escape(table)}" aria-label="{escape(title)}">'
        '<div class="staging-table-tools">'
        '<label class="compare-toggle"><input type="checkbox" role="switch" '
        f'aria-label="Compare {escape(table)} with old" aria-controls="{table}-comparison"> '
        'Compare with old</label></div>'
        f'<div class="table-scroll staging-current"><table aria-label="Staged {escape(table)}">'
        f'<thead><tr>{headings}</tr></thead><tbody>{body}</tbody></table></div>'
        f'{staging_comparison(table, result)}</section>'
    )


def staging_comparison(table: str, result: DemoResult) -> str:
    legacy_rows = getattr(result.source, table)
    expected_rows = getattr(result.expected, table)
    actual_rows = {row.id: row for row in getattr(result.staged, table)}
    rows = []

    def comparison_row(
        record_id: str, field: str, old: str | int | None, new: str | int | None, *, last_field: bool
    ) -> None:
        boundary = ' class="record-end"' if last_field else ""
        changed = " is-changed" if new is not None and old != new else ""
        rows.append(
            f'<tr{boundary}><th scope="row"><code>{escape(record_id)}</code></th><td><code>{escape(field)}</code></td>'
            f'<td class="compare-old">{escape(display_value(old))}</td>'
            f'<td class="compare-new{changed}">{escape(display_value(new))}</td></tr>'
        )

    # Original and approved rows keep their order, even when a reviewer renames an ID.
    for legacy, expected in zip(legacy_rows, expected_rows, strict=True):
        actual = actual_rows.pop(expected.id, None)
        for field in expected._fields:
            comparison_row(
                legacy.id, field, legacy_value(legacy, field, unit=result.source.transaction_unit), getattr(actual, field, None),
                last_field=field == expected._fields[-1],
            )
    for actual in actual_rows.values():
        for field, value in actual._asdict().items():
            comparison_row(actual.id, field, None, value, last_field=field == actual._fields[-1])

    body = "".join(rows) or '<tr><td colspan="4">No rows to compare.</td></tr>'
    return (
        f'<div class="table-scroll staging-compare" id="{escape(table)}-comparison">'
        f'<table aria-label="Legacy and staged {escape(table)}"><thead><tr>'
        '<th scope="col">Record</th><th scope="col">Attribute</th>'
        '<th scope="col" class="compare-old">Old (legacy)</th>'
        '<th scope="col" class="compare-new">New (staging)</th>'
        f'</tr></thead><tbody>{body}</tbody></table></div>'
    )


def staging_preview(result: DemoResult | None) -> str:
    heading = '<section class="panel staging-preview" id="staging" aria-labelledby="staging-title">'
    heading += '<h2 id="staging-title">Staging tables</h2>'
    if result is None:
        return heading + '<p class="section-note">Run a demo to inspect the loaded rows.</p></section>'

    stage = "after the approved correction" if result.after_correction is not None else (
        "after the approved retry" if result.after_retry is not None else "after the initial load"
    )
    database = "Oracle Database" if result.staging_reference else "the in-memory SQLite database"
    tabs = []
    for name in ("customers", "accounts", "transactions"):
        count = len(getattr(result.staged, name))
        checked = ' checked' if name == "accounts" else ''
        tabs.append(
            f'<input class="staging-tab-input" id="staging-tab-{name}" name="staging-table" type="radio" '
            f'value="{name}"{checked}><label for="staging-tab-{name}">'
            f'{name.title()} <span>{count} {"row" if count == 1 else "rows"}</span></label>'
        )
    return (
        heading + f'<p class="section-note">Rows read from {database} {stage}.</p>'
        + '<fieldset class="staging-switcher"><legend>Choose a staging table</legend>'
        + f'<div class="staging-tabs">{"".join(tabs)}</div>'
        + "".join(staging_table(name.title(), columns, result) for name, columns in STAGING_COLUMNS.items())
        + '</fieldset></section>'
    )


def evidence_detail(step: ToolResult) -> tuple[str, str]:
    if step.call.name == "reconciliation":
        issues = [Discrepancy(**item) for item in step.data["discrepancies"]]
        return "Compared source and staging", difference_table(issues)
    if step.call.name == "load_report":
        accounts = ", ".join(step.data["accounts_submitted"]) or "None"
        return "Checked which accounts were sent to staging", (
            '<dl class="account-links"><div><dt>Accounts sent</dt>'
            f'<dd><code>{escape(accounts)}</code></dd></div></dl>'
        )

    account = step.data["account"]
    if account is None:
        account_id = escape(step.call.account_id or "")
        return "Looked up the source account", f"<p>Source account <code>{account_id}</code> was missing.</p>"

    transactions = ", ".join(item["id"] for item in step.data["transactions"]) or "None"
    return "Traced the source relationships", (
        '<dl class="account-links">'
        f'<div><dt>Account</dt><dd><code>{escape(account["id"])}</code></dd></div>'
        f'<div><dt>Customer</dt><dd><code>{escape(account["customer_id"])}</code></dd></div>'
        f'<div><dt>Linked transactions</dt><dd><code>{escape(transactions)}</code></dd></div>'
        '</dl>'
    )


def investigation_report(investigation: Investigation) -> str:
    steps = []
    for index, step in enumerate(investigation.trace, start=1):
        title, detail = evidence_detail(step)
        cited = '<span class="evidence-used">Used in finding</span>' if index in investigation.evidence_steps else ''
        steps.append(f'<li><div class="trace-step-heading"><strong>{escape(title)}</strong>{cited}</div>{detail}</li>')

    return (
        '<section class="agent-report" aria-labelledby="investigation-title">'
        '<div class="agent-heading"><span class="agent-icon" aria-hidden="true">🤖</span>'
        '<h3 id="investigation-title">AI recovery investigation</h3>'
        f'<span class="model-name">{escape(MODEL)}</span></div>'
        f'<p class="agent-summary">{escape(investigation.explanation)}</p>'
        '<details class="agent-trace" open><summary><span>How the agent investigated</span>'
        f'<span class="trace-count">{len(steps)} checks</span></summary>'
        f'<ol>{"".join(steps)}</ol></details></section>'
    )


def mapping_inputs(mapping: dict[str, str] | None) -> str:
    if mapping is None:
        return ""
    fields = '<input type="hidden" name="reviewed_mappings" value="1">'
    return fields + "".join(
        f'<input type="hidden" name="mapping_{escape(code)}" value="{escape(target)}">'
        for code, target in mapping.items()
    )


def approved_mapping_from_form(data: dict[str, list[str]], source: LegacyRecords | None = None) -> dict[str, str] | None:
    fields = {key.removeprefix("mapping_"): values for key, values in data.items() if key.startswith("mapping_")}
    if not fields and "reviewed_mappings" not in data:
        return None
    if data.get("reviewed_mappings") != ["1"] or any(len(values) != 1 for values in fields.values()):
        raise ValueError("Approve one staging type per account code")
    mapping = {code: values[0].strip() for code, values in fields.items()}
    source = source or read_demo_source()
    target_types = target_account_types(source)
    canonical = {target.casefold(): target for target in target_types}
    mapping = {
        code: target if target in target_types else canonical.get(target.casefold(), target)
        for code, target in mapping.items()
    }
    validate_approved_mappings(mapping, source)
    return mapping


def mapping_review(scenario: str, proposals: tuple[MappingProposal, ...], *, oracle_staging: bool = False) -> str:
    rows = []
    for proposal in proposals:
        code = escape(proposal.source_code)
        selected_type = escape(proposal.target_type or "")
        custom_input = (
            f'<label for="custom-type-{code}">Type a staging value</label>'
            f'<input type="text" id="custom-type-{code}" name="mapping_{code}" value="{selected_type}" '
            f'aria-describedby="type-hint-{code}" autocomplete="off" maxlength="{MAX_ACCOUNT_TYPE_LENGTH}" required>'
            f'<small id="type-hint-{code}">Enter the account type your staging schema should use.</small>'
        )
        if proposal.target_type is None:
            type_control = f'<span class="mapping-pending">Needs review</span><div class="mapping-type-input">{custom_input}</div>'
        else:
            type_control = (
                f'<strong>{selected_type}</strong>'
                '<details class="mapping-override"><summary>Custom</summary>'
                f'<div class="mapping-type-input">{custom_input}</div></details>'
            )
        rows.append(
            f'<tr><th scope="row"><code>{code}</code></th>'
            f'<td class="mapping-type-column">{type_control}</td><td>{escape(proposal.reason)}</td></tr>'
        )
    action = "/preview#oracle-preview" if oracle_staging else "/run#results"
    button = "Preview migration" if oracle_staging else "Approve mappings and run"
    return (
        '<section class="panel mapping-review" id="mapping-review" aria-labelledby="mapping-title">'
        '<div class="agent-heading"><h2 id="mapping-title">Mapping Agent proposal</h2>'
        f'<span class="model-name">{escape(MODEL)}</span></div>'
        '<p class="section-note">Review the suggested account types. Your selections will be used for this migration.</p>'
        f'<form class="mapping-form" action="{action}" method="post">'
        f'<input type="hidden" name="scenario" value="{escape(scenario)}">'
        '<input type="hidden" name="reviewed_mappings" value="1">'
        '<div class="table-scroll"><table><thead><tr><th scope="col">Legacy code</th>'
        '<th scope="col" class="mapping-type-column">Staging type</th><th scope="col">Reason</th>'
        f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
        f'<div class="form-actions"><button>{button}</button>'
        '<span class="form-progress" role="status"></span></div></form></section>'
    )


def custom_mapping_review(
    scenario: str, values: dict[str, str], error: str, source: LegacyRecords, *, oracle_staging: bool = False,
) -> str:
    settings = default_manual_rules(source) | values
    tables = {}
    for table, columns in COLUMN_RULES.items():
        rows = []
        for column in columns:
            key = f"manual_{table}_{column.target}"
            label = escape(f"{table} {column.target}")
            source_columns = source.source_columns.get(table, {})
            source_label = " + ".join(source_columns.get(name, name) for name in column.source.split(" + "))
            options = "".join(
                f'<option value="{operation}"{" selected" if settings[key] == operation else ""}>'
                f'{escape(RULE_LABELS[operation])}</option>'
                for operation in column.operations
            )
            setting = ""
            if column.setting_label:
                setting = (
                    f'<input type="text" name="{key}_setting" value="{escape(settings[f"{key}_setting"])}" '
                    f'placeholder="{escape(column.setting_label)}" aria-label="{label} rule setting" maxlength="160">'
                )
            rows.append(
                f'<tr><th scope="row"><code>{escape(source_label)}</code></th><td><code>{escape(column.target)}</code></td>'
                f'<td><select name="{key}" aria-label="{label} rule">{options}</select></td><td>{setting}</td></tr>'
            )
        tables[table] = rows
    sections = "".join(
        f'<details class="staging-table"{" open" if table == "accounts" or error else ""}>'
        f'<summary><strong>{table.title()}</strong></summary>'
        '<div class="table-scroll"><table><thead><tr><th scope="col">Legacy attribute</th><th scope="col">Staging attribute</th>'
        f'<th scope="col">Rule</th><th scope="col">Setting</th></tr></thead><tbody>{"".join(rows)}'
        '</tbody></table></div></details>'
        for table, rows in tables.items()
    )
    alert = f'<p class="agent-message" role="alert">{escape(error)}</p>' if error else ""
    action = "/preview#oracle-preview" if oracle_staging else "/run#results"
    button = "Preview migration" if oracle_staging else "Apply rules and run"
    return (
        '<section class="panel mapping-review" id="mapping-review" aria-labelledby="mapping-title">'
        '<h2 id="mapping-title">Custom mapping</h2>'
        '<p class="section-note">Set one transformation per attribute. Each rule applies to every row in its table. '
        'Use the same prefix for an ID and any attribute that references it.</p>'
        f'{alert}<form class="mapping-form" action="{action}" method="post">'
        f'<input type="hidden" name="scenario" value="{escape(scenario)}">'
        '<input type="hidden" name="manual_review" value="1">'
        f'{sections}<div class="form-actions"><button>{button}</button>'
        '<span class="form-progress" role="status"></span></div></form></section>'
    )


def record_table(title: str, columns: tuple[str, ...], rows: tuple) -> str:
    headers = "".join(f'<th scope="col">{escape(column)}</th>' for column in columns)
    body = "".join(
        f'<tr><th scope="row"><code>{escape(str(row[0]))}</code></th>'
        + "".join(f'<td>{escape(f"{value:,}" if isinstance(value, int) else str(value))}</td>' for value in row[1:])
        + "</tr>"
        for row in rows
    ) or f'<tr><td colspan="{len(columns)}">No rows.</td></tr>'
    return (
        f'<div class="table-scroll" tabindex="0" aria-label="{escape(title)}">'
        f'<table aria-label="{escape(title)}"><thead><tr>{headers}</tr></thead><tbody>{body}</tbody></table></div>'
    )


def table_dialog(dialog_id: str, title: str, content: str) -> str:
    return (
        f'<dialog class="record-dialog" id="{dialog_id}" aria-labelledby="{dialog_id}-title">'
        f'<div class="record-dialog-header"><h2 id="{dialog_id}-title">{escape(title)}</h2>'
        '<form method="dialog"><button class="table-view-button" autofocus>Close</button></form></div>'
        f'{content}</dialog>'
    )


def legacy_tables_dialog(source: LegacyRecords) -> str:
    tabs = []
    panels = []
    for name, row_type in zip(STAGING_COLUMNS, (LegacyCustomer, LegacyAccount, LegacyTransaction), strict=True):
        rows = getattr(source, name)
        mapped = source.source_columns.get(name, {})
        columns = tuple(mapped.get(field, field) for field in row_type._fields)
        tab_id = f"legacy-tab-{name}"
        checked = " checked" if name == "accounts" else ""
        tabs.append(
            f'<input class="staging-tab-input" type="radio" name="legacy-table" id="{tab_id}" '
            f'aria-controls="legacy-panel-{name}"{checked}>'
            f'<label for="{tab_id}">{name.title()} <span>{len(rows):,}</span></label>'
        )
        panels.append(
            f'<section class="legacy-table-panel" id="legacy-panel-{name}">'
            f'{record_table(f"Legacy {name}", columns, rows)}</section>'
        )
    content = (
        '<fieldset class="staging-switcher"><legend>Choose a source table</legend>'
        f'<div class="staging-tabs">{"".join(tabs)}</div>{"".join(panels)}</fieldset>'
    )
    return table_dialog("legacy-tables", f"Legacy tables · {source.bank_name}", content)


def oracle_migration_preview(
    approval: OracleApproval, records: Records, owner_change: tuple[str, str] | None, token: str,
) -> str:
    tabs = []
    panels = []
    dialogs = []
    for name, columns in STAGING_COLUMNS.items():
        rows = getattr(records, name)
        count = len(rows)
        table = f"STAGE_{name.upper()}"
        tab_id = f"oracle-preview-{name}"
        checked = " checked" if name == "accounts" else ""
        tabs.append(
            f'<input class="staging-tab-input" type="radio" name="oracle-preview-tab" id="{tab_id}" '
            f'aria-controls="{tab_id}-panel"{checked}>'
            f'<label for="{tab_id}">{name.title()} <span>{count:,} {"row" if count == 1 else "rows"}</span></label>'
        )
        if name == "accounts" and owner_change is not None:
            account_id, customer_id = owner_change
            rows = tuple(
                row._replace(customer_id=customer_id) if row.id == account_id else row for row in rows
            )
        sample = rows[:3]
        dialog_id = f"{tab_id}-full"
        dialogs.append(table_dialog(
            dialog_id, f"{table} · {count:,} {'row' if count == 1 else 'rows'}",
            record_table(f"Full preview of {table}", columns, rows),
        ))
        sample_count = f'<span>First {len(sample)} of {count:,} rows</span>' if count > len(sample) else ""
        panels.append(
            f'<section class="oracle-preview-panel" data-preview-tab="{name}" id="{tab_id}-panel">'
            f'<div class="oracle-preview-table-heading"><code>{table}</code>{sample_count}'
            f'<button class="table-view-button expand-table" type="button" data-table-dialog="{dialog_id}" '
            f'aria-haspopup="dialog" aria-label="Open full {name} preview" title="Open full {name} preview">↗</button></div>'
            f'{record_table(f"Preview of {table}", columns, sample)}</section>'
        )
    tabs.append(
        '<input class="staging-tab-input" type="radio" name="oracle-preview-tab" id="oracle-preview-sql" '
        'aria-controls="oracle-preview-sql-panel"><label for="oracle-preview-sql">View SQL</label>'
    )
    sql = escape(";\n\n".join(ORACLE_LOAD_STATEMENTS) + ";")
    panels.append(
        '<section class="oracle-preview-panel" data-preview-tab="sql" id="oracle-preview-sql-panel" aria-label="Oracle load SQL">'
        f'<pre class="history-data"><code>{sql}</code></pre></section>'
    )
    mode = "Custom rules" if approval.manual_values is not None else (
        "Reviewed account mappings" if approval.approved_mapping is not None else "Source profile defaults"
    )
    note = {
        "clean": "",
        "wrong-owner": "This demo loads one account under the wrong owner so you can review the correction.",
        "missing-account": "This demo skips one account and its linked transactions so you can review a retry.",
    }[approval.scenario]
    scenario = escape(SCENARIOS[approval.scenario])
    scenario_query = urlencode({"scenario": approval.scenario})
    return (
        '<section class="panel oracle-preview" id="oracle-preview" aria-labelledby="oracle-preview-title">'
        '<header class="oracle-preview-header">'
        '<h2 id="oracle-preview-title" tabindex="-1">Preview migration</h2>'
        '<dl class="oracle-preview-meta"><div><dt>Destination</dt><dd>Oracle staging</dd></div>'
        f'<div><dt>Currency</dt><dd>{escape(approval.source.currency_code)}</dd></div>'
        f'<div><dt>Scenario</dt><dd>{scenario}</dd></div><div><dt>Mappings</dt><dd>{mode}</dd></div></dl>'
        '</header>'
        + (f'<p class="oracle-preview-note">{note}</p>' if note else "")
        + '<fieldset class="staging-switcher oracle-preview-switcher"><legend>Preview converted rows or SQL</legend>'
        f'<div class="staging-tabs">{"".join(tabs)}</div>{"".join(panels)}</fieldset>'
        '<form class="form-actions oracle-preview-footer" action="/run#results" method="post">'
        f'<input type="hidden" name="oracle_approval" value="{escape(token)}">'
        '<p>Oracle setup and writes begin after approval.</p>'
        f'<div class="oracle-preview-actions"><a href="/?{scenario_query}#scenario-form">Change scenario or mappings</a>'
        '<button>Approve and stage in Oracle</button></div>'
        '<span class="form-progress" role="status"></span></form></section>'
        + "".join(dialogs)
    )


def result_action(
    result: DemoResult, approved_mapping: dict[str, str] | None = None, manual_values: dict[str, str] | None = None,
    run_id: str | None = None,
) -> str:
    if result.after_correction is not None:
        destination = "Oracle staging" if result.staging_reference else "The saved SQLite snapshot"
        return (
            '<aside class="review-action retry-outcome"><h3>Owner correction verified</h3>'
            f'<p class="history-links">{destination} was corrected and reconciliation found no differences. '
            f'<a href="/history/{escape(result.correction_of or "")}">Original blocked run</a></p></aside>'
        )
    if result.after_retry is not None:
        detail = difference_table(result.remaining) if result.remaining else "<p>No differences remain.</p>"
        return '<aside class="review-action retry-outcome"><h3>After approved retry</h3>' + detail + '</aside>'
    if result.recommendation is not None:
        inputs = mapping_inputs(approved_mapping)
        if run_id is not None:
            inputs += f'<input type="hidden" name="retry_of" value="{escape(run_id)}">'
        if manual_values is not None:
            inputs += '<input type="hidden" name="manual_review" value="1">' + "".join(
                f'<input type="hidden" name="{escape(key)}" value="{escape(value)}">'
                for key, value in manual_values.items()
            )
        return (
            '<aside class="review-action needs-review"><div><h3>Recommended retry</h3>'
            f'<p>{escape(result.recommendation.explanation)}</p></div>'
            '<form class="form-actions" action="/retry#results" method="post">'
            f'{inputs}<button>Approve retry in demo</button>'
            '<span class="form-progress" role="status"></span></form></aside>'
        )
    correction = result.investigation.owner_correction if result.investigation is not None else None
    if correction is not None and result.remaining == [correction] and run_id is not None:
        sql = (
            '<details><summary>Oracle SQL</summary>'
            f'<pre class="history-data"><code>{escape(UPDATE_OWNER)}</code></pre></details>'
            if result.staging_reference else ""
        )
        return (
            '<aside class="review-action needs-review"><div><h3>AI-proposed owner correction</h3>'
            f'<p>Account <code>{escape(correction.record_id)}</code> · '
            f'<code>{escape(str(correction.actual))}</code> → <code>{escape(str(correction.expected))}</code></p>'
            '<p>NexoRA verifies the staged owner before applying the change and reruns reconciliation afterward.</p>'
            f'{sql}</div>'
            '<form class="form-actions" action="/correct-owner#results" method="post">'
            f'<input type="hidden" name="original_run_id" value="{escape(run_id)}">'
            '<button>Approve correction and apply</button><span class="form-progress" role="status"></span></form></aside>'
        )
    if result.remaining:
        return (
            '<aside class="review-action needs-review"><h3>Manual review required</h3>'
            '<p>Check the source and staging values before cutover. This discrepancy requires a manual correction.</p></aside>'
        )
    return ""


def orchestration_map(
    *, oracle: bool, preview: bool, proposals: bool, custom_mapping: bool,
    result: DemoResult | None, archived: bool | None,
) -> str:
    database = "Oracle Database" if oracle else "SQLite"
    steps = {
        "scenario": ("◇", "Choose a scenario", "Select a demo."),
        "inspect-mappings": ("≡", "Read legacy codes", "Source reader"),
        "propose-mappings": ("◇", "Propose mappings", f"Mapping Agent · {MODEL}"),
        "review-mappings": ("✓", "Review proposed mappings", "Confirm or edit types."),
        "edit-mappings": ("◇", "Edit custom rules", "Set column transformations."),
        "preview": ("▤", "Preview migration", "Review and approve."),
        "load": ("⇩", "Prepare records", "Convert source values."),
        "stage": ("▤", f"Stage in {database}", "Write converted rows."),
        "reconcile": ("≡", "Reconcile staging", "Compare staged values."),
        "investigate": ("🤖", "Investigate discrepancies", f"Recovery agent · {MODEL}"),
        "retry": ("↻", "Apply approved retry", "Migration engine"),
        "verify-owner": ("≡", "Verify staged owner", f"{database} reconciliation"),
        "apply-owner": ("↻", "Apply approved correction", f"{database} staging"),
        "recheck": ("✓", "Recheck staging", "Reconciliation checks"),
        "archive": ("▤", "Archive report in Oracle", "Save the run report."),
        "review": ("!", "Review blocked run", "Check the findings and available actions."),
        "result": ("✓", "Reconciliation passed", "Review the result and staged records."),
    }
    current = "scenario"
    done = set()
    core = {"scenario", "load", "stage", "reconcile"}
    oracle_steps = {"preview", "archive"}
    if oracle:
        core.update(oracle_steps)
    visible = core.copy()
    if proposals:
        current = "review-mappings"
        done.update(("scenario", "inspect-mappings", "propose-mappings"))
        visible.update(done | {current})
    elif custom_mapping:
        current = "edit-mappings"
        done.add("scenario")
        visible.add(current)
    if preview:
        current = "preview"
        done.add("scenario")
    if result is not None:
        if result.after_correction is not None:
            done.update(("verify-owner", "apply-owner", "recheck"))
        else:
            done.update(("scenario", "load", "stage", "reconcile"))
            if oracle:
                done.add("preview")
            if result.investigation is not None or result.investigation_error is not None:
                done.add("investigate")
            if result.after_retry is not None:
                done.update(("retry", "recheck"))
            if archived:
                done.add("archive")
        current = "review" if result.remaining else "result"
        visible = done | {current}
        if archived is False:
            visible.add("archive")

    def step_html(key, step, *, shown, completed=False, active=False, awaiting=False, issue=False):
        icon, title, detail = step
        state = (" data-done" if completed else "") + (" data-awaiting" if awaiting else "")
        state += (' aria-current="step"' if active else "") + (" data-issue" if issue else "")
        state += " data-core" if key in core else ""
        if issue:
            detail = "The operation did not complete."
        return (
            f'<li data-stage="{key}"{state}{"" if shown else " hidden"}>'
            f'<span class="task-icon" aria-hidden="true">{icon}</span>'
            f'<div><strong>{escape(title)}</strong><p>{escape(detail)}</p>'
            '<span class="workflow-done">Done</span></div>'
            '<span class="workflow-wire" aria-hidden="true"><span></span></span></li>'
        )

    nodes = "".join(
        step_html(
            key, step, shown=key in visible, completed=key in done, active=key == current,
            awaiting=key == current and (preview or proposals or custom_mapping or current == "review"),
            issue=(key == "archive" and archived is False)
            or (key == "investigate" and result is not None and result.investigation_error is not None),
        )
        for key, step in steps.items() if oracle or key not in oracle_steps
    )
    return (
        '<section class="pipeline" aria-labelledby="pipeline-title"><h2 id="pipeline-title">Agent orchestration</h2>'
        f'<ol class="workflow-map">{nodes}</ol>'
        '<p class="workflow-status" role="status"></p></section>'
    )


def render_page(
    scenario: str = DEFAULT_REVIEW_SCENARIO, result: DemoResult | None = None, ai_enabled: bool = False, *,
    proposals: tuple[MappingProposal, ...] | None = None, mapping_error: str = "",
    approved_mapping: dict[str, str] | None = None, manual_values: dict[str, str] | None = None,
    run_id: str | None = None, history_error: bool = False,
    source: LegacyRecords | None = None,
    oracle_staging: bool = False, archived_in_oracle: bool | None = None,
    oracle_preview: str = "",
) -> str:
    source = result.source if result is not None else source or read_demo_source()
    options = "".join(
        f'<label class="scenario-option" for="scenario-{key}">'
        f'<input id="scenario-{key}" type="radio" name="scenario" value="{key}"'
        f'{" checked" if key == scenario else ""} aria-describedby="hint-{key}">'
        f'<strong>{escape(SCENARIOS[key])}</strong><span id="hint-{key}">{escape(description)}</span></label>'
        for key, description in SCENARIO_DESCRIPTIONS.items()
    )
    previews = []
    for legacy in source.transactions[:20]:
        try:
            converted = convert_transaction(
                legacy, direction_signs=source.direction_signs, paise_per_unit=source.paise_per_unit,
            )
            amount = f"{converted.amount_paise:,} {source.minor_unit}"
        except ValueError:
            amount = "Needs review"
        legacy_amount = f"{legacy.amount:,}" if isinstance(legacy.amount, int) else escape(legacy.amount)
        previews.append(
            f'<tr><td>{escape(legacy.id)}</td><td>{legacy_amount} {escape(source.transaction_unit)}</td>'
            f'<td>{escape(legacy.direction)}</td><td>{amount}</td></tr>'
        )
    conversions = "".join(previews) or '<tr><td colspan="4">No source transactions.</td></tr>'
    mapping_panel = ""
    if proposals is not None:
        mapping_panel = mapping_review(scenario, proposals, oracle_staging=oracle_staging)
    elif manual_values is not None and result is None:
        mapping_panel = custom_mapping_review(scenario, manual_values, mapping_error, source, oracle_staging=oracle_staging)
    elif mapping_error:
        mapping_panel = f'<p class="panel agent-message" id="mapping-review" role="alert">{escape(mapping_error)}</p>'
    reviewing = proposals is not None or (manual_values is not None and result is None)
    if oracle_staging and reviewing:
        sql = escape(";\n\n".join(ORACLE_LOAD_STATEMENTS) + ";")
        mapping_panel += (
            '<section class="panel" aria-label="Oracle SQL preview"><h2>Oracle SQL preview</h2>'
            '<p class="section-note">The loader binds values from your approved mapping to these statements.</p>'
            f'<pre class="history-data"><code>{sql}</code></pre></section>'
        )
    scenario_action = "/preview#oracle-preview" if oracle_staging else "/run#results"
    scenario_button = "Preview migration" if oracle_staging else "Run demo"
    run_button = "" if reviewing else f'<button>{scenario_button} <span aria-hidden="true">↗</span></button>'
    mapping_button = (
        '<button class="secondary-action" formaction="/mappings#mapping-review">Suggest account mappings</button>'
        if ai_enabled else ""
    )
    findings = ""
    if result is not None:
        status = "Cutover blocked" if result.remaining else "Reconciliation passed"
        status_class = "blocked" if result.remaining else "passed"
        action = result_action(result, approved_mapping, manual_values, run_id)
        findings = (
            '<section class="results panel" id="results" aria-label="Results">'
            '<div class="results-heading"><div><p class="context">Migration result</p>'
            f'<h2>{escape(SCENARIOS[scenario])}</h2></div><span class="run-state {status_class}">{status}</span></div>'
            f'{action}<div class="result-evidence">'
        )
        if approved_mapping is not None:
            summary = ", ".join(f"{code} → {target}" for code, target in approved_mapping.items())
            findings += f'<p class="section-note"><strong>Approved account mappings</strong> {escape(summary)}</p>'
        if manual_values is not None:
            findings += '<p class="section-note">This run applied your custom attribute rules.</p>'
        if run_id is not None:
            findings += f'<p class="section-note history-links"><a href="/history/{escape(run_id)}">Saved run <code>{escape(run_id[:12])}</code></a></p>'
        elif history_error:
            findings += '<p class="agent-message" role="status">Run history could not be saved locally.</p>'
        if result.staging_reference is not None:
            findings += f'<p class="section-note"><strong>Oracle staging run ID</strong> <code>{escape(result.staging_reference)}</code></p>'
        if archived_in_oracle is True:
            findings += '<p class="section-note" role="status">Run report archived in Oracle.</p>'
        elif archived_in_oracle is False:
            findings += '<p class="agent-message" role="status">Oracle staged the rows, but could not archive the run report.</p>'
        if result.initial:
            count = len(result.initial)
            findings += (
                '<div class="findings-heading"><h3>Differences on initial load</h3>'
                f'<span>{count} {"difference" if count == 1 else "differences"}</span></div>'
                + difference_table(result.initial)
            )
        elif manual_values is not None:
            findings += "<p>All staged records match your custom values.</p>"
        else:
            findings += "<p>All staged customers, accounts, and transactions match the source.</p>"
        if result.investigation is not None:
            findings += investigation_report(result.investigation)
        if result.investigation_error is not None:
            findings += f'<p class="agent-message">{escape(result.investigation_error)}</p>'
        findings += "</div></section>"

    scenario_form = (
        f'<form class="scenario-form panel" id="scenario-form" action="{scenario_action}" method="post">'
        f'<fieldset><legend>Choose a scenario</legend>{options}</fieldset>'
        f'<div class="form-actions">{run_button}{mapping_button}'
        '<button class="secondary-action" formaction="/custom-mappings#mapping-review">Custom mapping</button>'
        '<span class="form-progress" role="status"></span></div></form>'
    )
    workflow = orchestration_map(
        oracle=oracle_staging, preview=bool(oracle_preview), proposals=proposals is not None,
        custom_mapping=manual_values is not None and result is None, result=result, archived=archived_in_oracle,
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
  <title>NexoRA migration review</title>
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;650;700&display=swap">
  <link rel="stylesheet" href="/review.css">
</head>
<body>
<div class="app-shell">
{workspace_sidebar(ai_enabled=ai_enabled)}
<main class="workspace" id="review">
    <header class="page-header migration-header">
      <button type="button" class="table-view-button" data-table-dialog="legacy-tables" aria-haspopup="dialog">View old tables <span aria-hidden="true">↗</span></button>
      <p class="context"><strong class="bank-label">{escape(source.bank_name)}</strong><span>{"Oracle staging" if oracle_staging else "SQLite staging"}</span></p>
      <h1 id="page-title">Migration review</h1>
      <p class="intro">Move sample bank records from legacy to staging, check what changed, and decide whether the migration is ready for cutover.</p>
    </header>
    <div class="launch-grid">
      {oracle_preview or scenario_form}
      {workflow}
    </div>
  <div class="review-content">
  {mapping_panel}
  {findings}
  {staging_preview(result)}
  <section class="panel" id="conversions" aria-label="Transaction conversion rules">
    <h2>Transaction conversion preview</h2>
    <p class="section-note">Staging currency {escape(source.currency_code)}. Amounts use {escape(source.minor_unit)}.</p>
    <div class="table-scroll"><table>
      <thead><tr><th>Transaction</th><th>Legacy amount</th><th>Direction</th><th>Expected staging amount</th></tr></thead>
      <tbody>{conversions}</tbody>
    </table></div>
  </section>
  </div>
  {legacy_tables_dialog(source)}
</main>
</div>
<script>
  document.addEventListener('click', event => {{
    const trigger = event.target.closest('[data-table-dialog]');
    if (trigger) document.getElementById(trigger.dataset.tableDialog)?.showModal();
  }});
  window.addEventListener('pageshow', event => {{
    if (!event.persisted) return;
    document.querySelectorAll('form[data-submitting]').forEach(form => {{
      delete form.dataset.submitting;
      form.querySelector('.form-progress').textContent = '';
    }});
  }});
  document.addEventListener('submit', async event => {{
    const form = event.target;
    if (!form.matches('form[method="post"]') || !window.TextDecoderStream) return;
    const action = new URL(event.submitter?.getAttribute('formaction') || form.action, document.baseURI);
    if (action.pathname === '/custom-mappings') {{
      form.querySelector('.form-progress').textContent = 'Opening custom mapping…';
      form.dataset.submitting = 'true';
      return;
    }}
    event.preventDefault();
    if (document.querySelector('form[data-submitting]')) return;
    const progress = form.querySelector('.form-progress');
    const pipeline = document.querySelector('.pipeline');
    const workflow = pipeline.querySelector('.workflow-map');
    const status = pipeline.querySelector('.workflow-status');
    let active;
    let highlightUntil = 0;
    const isRetry = action.pathname === '/retry';
    const isCorrection = action.pathname === '/correct-owner';
    const isMapping = action.pathname === '/mappings';
    const isPreview = action.pathname === '/preview';
    workflow.querySelectorAll('[data-stage]').forEach(step => {{
      if (isPreview) return;
      delete step.dataset.done;
      delete step.dataset.awaiting;
      delete step.dataset.issue;
      delete step.dataset.running;
      step.removeAttribute('aria-current');
    }});
    form.dataset.submitting = 'true';
    const progressText = isPreview ? 'Preparing preview…' : isMapping ? 'Asking the Mapping Agent…'
      : isCorrection ? 'Verifying and applying correction…'
      : isRetry ? 'Retrying and rechecking…' : 'Running migration and checks…';
    progress.textContent = progressText;
    if (!isPreview) status.textContent = progressText;
    const phases = isMapping ? ['inspect-mappings', 'propose-mappings']
      : isCorrection ? ['verify-owner', 'apply-owner', 'recheck'] : [];
    const approvedPreview = form.elements.namedItem('oracle_approval');
    const completed = approvedPreview || isRetry ? ['scenario', 'preview'] : ['scenario'];
    workflow.querySelectorAll('[data-stage]').forEach(step => {{
      if (isPreview) return;
      const done = completed.includes(step.dataset.stage);
      step.hidden = !(done || phases.includes(step.dataset.stage) || (step.hasAttribute('data-core') && !isCorrection));
      if (done) step.dataset.done = '';
    }});
    if (isCorrection || isRetry || approvedPreview) pipeline.scrollIntoView({{block: 'nearest'}});
    try {{
      const response = await fetch(action, {{
        method: 'POST',
        headers: {{Accept: 'application/x-ndjson'}},
        body: new URLSearchParams(new FormData(form)),
      }});
      if (!response.ok) {{
        const problem = await response.json().catch(() => null);
        if (problem?.error) {{
          status.textContent = problem.error;
          return;
        }}
        throw new Error('Run request failed');
      }}
      if (!response.body) throw new Error('Run request failed');
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let pending = '';
      while (true) {{
        const {{value, done}} = await reader.read();
        if (done) break;
        pending += value;
        const lines = pending.split('\\n');
        pending = lines.pop();
        for (const line of lines) {{
          const update = JSON.parse(line);
          if (update.error) {{
            if (active) {{
              active.removeAttribute('aria-current');
              delete active.dataset.running;
              active.dataset.issue = '';
            }}
            status.textContent = update.error;
            return;
          }}
          const remainingHighlight = highlightUntil - performance.now();
          if ((update.stage || update.html) && remainingHighlight > 0) {{
            await new Promise(resolve => setTimeout(resolve, remainingHighlight));
          }}
          if (update.stage) {{
            const step = workflow.querySelector('[data-stage="' + update.stage + '"]');
            if (!step) continue;
            if (active) {{
              active.removeAttribute('aria-current');
              delete active.dataset.running;
              active.dataset.done = '';
            }}
            step.hidden = false;
            step.setAttribute('aria-current', 'step');
            step.dataset.running = '';
            active = step;
            highlightUntil = performance.now() + (['stage', 'archive'].includes(update.stage) ? 3000 : 600);
            status.textContent = step.querySelector('strong').textContent + ' in progress';
            step.scrollIntoView({{block: 'nearest'}});
          }}
          if (update.html) {{
            const next = new DOMParser().parseFromString(update.html, 'text/html');
            const workspace = document.querySelector('.workspace');
            const nextWorkspace = next.querySelector('.workspace');
            const nextGrid = nextWorkspace.querySelector('.launch-grid');
            const preview = nextWorkspace.querySelector('#oracle-preview-title');
            const previousHeight = workspace.querySelector('.launch-grid').offsetHeight;
            workspace.replaceWith(nextWorkspace);
            if (preview) {{
              const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;
              const nextHeight = nextGrid.offsetHeight;
              if (!reducedMotion && matchMedia('(min-width: 621px)').matches && previousHeight !== nextHeight) {{
                nextGrid.classList.add('is-resizing');
                const resize = nextGrid.animate(
                  [{{height: previousHeight + 'px'}}, {{height: nextHeight + 'px'}}],
                  {{duration: 260, easing: 'ease-out'}},
                );
                resize.onfinish = resize.oncancel = () => nextGrid.classList.remove('is-resizing');
              }}
              preview.focus({{preventScroll: true}});
              nextGrid.scrollIntoView({{block: 'nearest', behavior: reducedMotion ? 'instant' : 'smooth'}});
            }} else {{
              (document.getElementById('results') || document.getElementById('mapping-review'))?.scrollIntoView();
            }}
            return;
          }}
        }}
      }}
      throw new Error('Run ended without a result');
    }} catch {{
      if (active) {{
        active.removeAttribute('aria-current');
        delete active.dataset.running;
        active.dataset.issue = '';
      }}
      status.textContent = isPreview ? 'Could not open the preview. Try again.'
        : isMapping ? 'No mapping proposal was returned. Try again.'
        : 'The run did not return a result. Submit again to retry.';
    }} finally {{
      delete form.dataset.submitting;
      progress.textContent = '';
    }}
  }});
</script>
</body>
</html>"""


class ReviewHandler(BaseHTTPRequestHandler):
    ai_enabled = False
    oracle_approvals: dict[str, OracleApproval] = {}
    oracle_approvals_lock = Lock()
    configured_source: LegacyRecords | None = None
    oracle_staging = False
    setup_staging = False

    def source_records(self) -> LegacyRecords:
        return self.configured_source or read_demo_source()

    def new_staging(self) -> Staging:
        return OracleStaging(initialize=self.setup_staging) if self.oracle_staging else SQLiteStaging()

    def allow_oracle_request(self) -> bool:
        if not self.oracle_staging:
            return True
        port = self.server.server_port
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        if host in (f"127.0.0.1:{port}", f"localhost:{port}") and origin in (None, f"http://{host}"):
            return self.headers.get("Sec-Fetch-Site") not in ("cross-site", "same-site") or self.command == "GET"
        return False

    def do_GET(self) -> None:
        if not self.allow_oracle_request():
            self.send_error(403, "Open the Oracle review page from its local address")
            return
        path, _, query = self.path.partition("?")
        if path == "/":
            scenario = parse_qs(query).get("scenario", [DEFAULT_REVIEW_SCENARIO])[0]
            self.send_page(render_page(
                scenario if scenario in SCENARIO_DESCRIPTIONS else DEFAULT_REVIEW_SCENARIO,
                ai_enabled=self.ai_enabled, source=self.source_records(), oracle_staging=self.oracle_staging,
            ))
        elif self.path == "/history" or self.path.startswith("/history/"):
            try:
                if self.path == "/history":
                    self.send_page(render_history(recent_runs(), ai_enabled=self.ai_enabled))
                else:
                    saved = read_run(self.path.removeprefix("/history/"))
                    if saved is None:
                        self.send_error(404, "Run not found")
                    else:
                        self.send_page(render_saved_run(saved, ai_enabled=self.ai_enabled))
            except (OSError, SQLiteError):
                self.send_error(500, "Run history is unavailable")
        elif self.path in STATIC_FILES:
            path, media_type = STATIC_FILES[self.path]
            try:
                self.send_body(path.read_bytes(), media_type)
            except FileNotFoundError:
                self.send_error(404)
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        if not self.allow_oracle_request():
            self.send_error(403, "Submit Oracle migrations from the local review page")
            return
        if self.path not in ("/run", "/preview", "/retry", "/mappings", "/custom-mappings", "/correct-owner"):
            self.send_error(404)
            return

        approve_retry = self.path == "/retry"
        streaming = self.headers.get("Accept") == "application/x-ndjson"
        length = self.headers.get("Content-Length", "0")
        if not length.isascii() or not length.isdecimal() or len(length) > 5 or int(length) > 65536:
            self.send_error(400, "Invalid form length")
            return
        data = parse_qs(self.rfile.read(int(length)).decode("utf-8", errors="replace"), keep_blank_values=True)
        if self.path == "/correct-owner":
            self.send_owner_correction(data, streaming=streaming)
            return
        if self.oracle_staging and self.path == "/run":
            tokens = data.get("oracle_approval", [])
            with self.oracle_approvals_lock:
                approval = self.oracle_approvals.pop(tokens[0], None) if len(tokens) == 1 else None
            if approval is None or approval.expires_at <= monotonic():
                self.send_form_error("Open a new migration preview and approve it before writing to Oracle.", streaming)
                return
            self.execute_migration(
                approval.scenario, approval.source, approval.approved_mapping, approval.manual_values, streaming=streaming,
            )
            return
        if self.path == "/preview" and not self.oracle_staging:
            self.send_error(404)
            return
        scenario = "missing-account" if approve_retry else data.get("scenario", [""])[0]
        if scenario not in SCENARIO_DESCRIPTIONS:
            self.send_error(400, "Select a demo scenario")
            return

        if self.path == "/custom-mappings":
            self.send_page(render_page(
                scenario, ai_enabled=self.ai_enabled, manual_values={}, source=self.source_records(),
                oracle_staging=self.oracle_staging,
            ))
            return

        if self.path == "/mappings":
            if not self.ai_enabled:
                self.send_error(403, "Start the review page with --ai to use the Mapping Agent")
                return
            self.send_mapping_proposal(scenario, streaming=streaming)
            return

        source = self.source_records()
        try:
            approved_mapping = approved_mapping_from_form(data, source)
        except ValueError as error:
            self.send_form_error(str(error), streaming)
            return

        manual_values = None
        if any(key.startswith("manual_") for key in data):
            fields = {key: values for key, values in data.items() if key.startswith("manual_") and key != "manual_review"}
            manual_values = {key: values[0] for key, values in fields.items()}
            try:
                if data.get("manual_review") != ["1"] or any(len(values) != 1 for values in fields.values()):
                    raise ValueError("Enter one rule per staging attribute.")
                if approved_mapping is not None:
                    raise ValueError("Choose custom values or account mapping approval for this run.")
                build_manual_records(source, manual_values)
            except ValueError as error:
                page = render_page(
                    scenario, ai_enabled=self.ai_enabled, manual_values=manual_values, mapping_error=str(error), source=source,
                    oracle_staging=self.oracle_staging,
                )
                if streaming:
                    self.send_body((dumps({"html": page}) + "\n").encode("utf-8"), "application/x-ndjson; charset=utf-8")
                else:
                    self.send_page(page)
                return

        if self.path == "/preview":
            try:
                _, records, owner_change = prepare_migration(
                    scenario, source, approved_account_mapping=approved_mapping, manual_values=manual_values,
                )
            except ValueError as error:
                self.send_form_error(str(error), streaming)
                return
            now = monotonic()
            token = uuid4().hex
            approval = OracleApproval(scenario, source, approved_mapping, manual_values, now + 900)
            with self.oracle_approvals_lock:
                for key, pending in tuple(self.oracle_approvals.items()):
                    if pending.expires_at <= now:
                        del self.oracle_approvals[key]
                if len(self.oracle_approvals) >= 64:
                    del self.oracle_approvals[next(iter(self.oracle_approvals))]
                self.oracle_approvals[token] = approval
            page = render_page(
                scenario, ai_enabled=self.ai_enabled, source=source, oracle_staging=True,
                oracle_preview=oracle_migration_preview(approval, records, owner_change, token),
            )
            if streaming:
                self.send_body((dumps({"html": page}) + "\n").encode("utf-8"), "application/x-ndjson; charset=utf-8")
            else:
                self.send_page(page)
            return

        retry_of = None
        if approve_retry and (self.oracle_staging or "retry_of" in data):
            ids = data.get("retry_of", [])
            if len(ids) != 1 or len(ids[0]) != 32:
                self.send_form_error("Approve a retry from its saved blocked run.", streaming)
                return
            retry_of = ids[0]
            try:
                original = read_run(retry_of)
            except (OSError, SQLiteError):
                self.send_error(500, "Could not read the original run")
                return
            if (
                original is None or original.summary.scenario != scenario or original.summary.status != "blocked"
                or original.evidence["retry_recommendation"] is None or original.evidence["after_retry"] is not None
                or original.evidence["approved_account_mapping"] != approved_mapping
                or original.evidence["custom_rules"] != manual_values
                or original.evidence.get("bank_name", read_demo_source().bank_name) != source.bank_name
                or (self.oracle_staging and not original.evidence.get("staging_reference"))
            ):
                self.send_error(400, "Retry approval must match the original blocked run and its mapping rules")
                return

        self.execute_migration(
            scenario, source, approved_mapping, manual_values, approve_retry=approve_retry, retry_of=retry_of, streaming=streaming,
        )

    def send_form_error(self, message: str, streaming: bool) -> None:
        if streaming:
            self.send_body(dumps({"error": message}).encode("utf-8"), "application/json; charset=utf-8", status=400)
        else:
            self.send_error(400, message)

    def execute_migration(
        self, scenario: str, source: LegacyRecords, approved_mapping: dict[str, str] | None,
        manual_values: dict[str, str] | None, *, streaming: bool, approve_retry: bool = False, retry_of: str | None = None,
    ) -> None:
        investigator = ask_ollama if self.ai_enabled else None
        try:
            if streaming:
                self.start_stream()
            try:
                result = run_demo(
                    scenario, approve_retry=approve_retry, investigator=investigator,
                    approved_account_mapping=approved_mapping, manual_values=manual_values,
                    source_reader=lambda: source, staging_factory=self.new_staging,
                    on_stage=(lambda stage: self.send_update(stage=stage)) if streaming else None,
                )
            except (BrokenPipeError, ConnectionResetError):
                return
            except ValueError as error:
                self.send_run_error(str(error), streaming)
                return
            except Exception:
                if not self.oracle_staging:
                    raise
                self.send_run_error("Oracle staging failed. Check the connection and staging schema, then try again.", streaming)
                return
            page = self.completed_page(
                scenario, result, approve_retry, approved_mapping, manual_values, retry_of, streaming=streaming,
            )
            if streaming:
                self.send_update(html=page)
            else:
                self.send_page(page)
        except (BrokenPipeError, ConnectionResetError):
            return

    def send_run_error(self, message: str, streaming: bool) -> None:
        if streaming:
            self.send_update(error=message)
        else:
            self.send_error(400, message)

    def send_owner_correction(self, data: dict[str, list[str]], *, streaming: bool) -> None:
        ids = data.get("original_run_id", [])
        if len(ids) != 1 or len(ids[0]) != 32:
            self.send_form_error("Select a saved run to approve an owner correction.", streaming)
            return
        try:
            if streaming:
                self.start_stream()
            try:
                original = read_run(ids[0])
                if original is None:
                    raise ValueError("The original saved run is unavailable")
                result, correction = prepare_owner_correction(original, self.source_records())
                if bool(result.staging_reference) != self.oracle_staging:
                    raise ValueError("Open this run in its original staging mode before applying the correction.")
                on_stage = (lambda stage: self.send_update(stage=stage)) if streaming else (lambda stage: None)
                if result.staging_reference is not None:
                    with closing(OracleStaging(initialize=self.setup_staging, reference=result.staging_reference)) as staging:
                        staged = staging.apply_owner_correction(result.expected, correction, original.summary.id, on_stage=on_stage)
                        updated_at = staging.updated_at
                else:
                    with closing(SQLiteStaging()) as staging:
                        staging.load(result.staged)
                        staged = staging.apply_owner_correction(result.expected, correction, on_stage=on_stage)
                    updated_at = None
            except (BrokenPipeError, ConnectionResetError):
                return
            except ValueError as error:
                self.send_run_error(str(error), streaming)
                return
            except Exception:
                self.send_run_error("Staging could not apply and verify the owner correction.", streaming)
                return
            corrected = replace(
                result, staged=staged, after_correction=[], correction_of=original.summary.id, staged_updated_at=updated_at,
            )
            page = self.completed_page(
                original.summary.scenario, corrected, False,
                original.evidence["approved_account_mapping"], original.evidence["custom_rules"],
            )
            if streaming:
                self.send_update(html=page)
            else:
                self.send_page(page)
        except (BrokenPipeError, ConnectionResetError):
            return

    def completed_page(
        self, scenario: str, result: DemoResult, retry_approved: bool,
        approved_mapping: dict[str, str] | None, manual_values: dict[str, str] | None,
        retry_of: str | None = None, *, streaming: bool = False,
    ) -> str:
        archived_in_oracle = None
        if result.after_correction is not None:
            if result.staging_reference is not None:
                archived_in_oracle = True
        elif result.staging_reference is not None:
            if streaming:
                self.send_update(stage="archive")
            evidence = build_run_evidence(
                result, retry_approved=retry_approved, approved_mapping=approved_mapping, manual_rules=manual_values,
            )
            try:
                archive_oracle_report(result.staging_reference, {
                    "scenario": scenario, "status": "blocked" if result.remaining else "passed",
                    "retry_of": retry_of, "evidence": evidence,
                })
            except Exception:
                archived_in_oracle = False
            else:
                archived_in_oracle = True
        try:
            run = record_run(
                scenario, result, retry_approved=retry_approved,
                approved_mapping=approved_mapping, manual_rules=manual_values, retry_of=retry_of,
                archived_in_oracle=archived_in_oracle,
            )
        except (OSError, SQLiteError):
            run = None
        return render_page(
            scenario, result, self.ai_enabled, approved_mapping=approved_mapping, manual_values=manual_values,
            run_id=run.id if run is not None else None, history_error=run is None,
            oracle_staging=self.oracle_staging, archived_in_oracle=archived_in_oracle,
        )

    def send_mapping_proposal(self, scenario: str, *, streaming: bool) -> None:
        try:
            if streaming:
                self.start_stream()
                self.send_update(stage="inspect-mappings")
            source = self.source_records()
            codes = source_account_codes(source)
            if streaming:
                self.send_update(stage="propose-mappings")
            try:
                proposals = propose_account_mappings(codes, target_account_types(source), source.account_type_descriptions)
            except (OSError, ValueError):
                page = render_page(
                    scenario, ai_enabled=True,
                    mapping_error="The Mapping Agent could not return a proposal. Check that Ollama is running and try again.",
                    source=source,
                    oracle_staging=self.oracle_staging,
                )
            else:
                page = render_page(scenario, ai_enabled=True, proposals=proposals, source=source, oracle_staging=self.oracle_staging)
            if streaming:
                self.send_update(html=page)
            else:
                self.send_page(page)
        except (BrokenPipeError, ConnectionResetError):
            return

    def start_stream(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def send_update(self, **update: str) -> None:
        self.wfile.write((dumps(update) + "\n").encode("utf-8"))
        self.wfile.flush()

    def send_page(self, page: str) -> None:
        self.send_body(page.encode("utf-8"), "text/html; charset=utf-8")

    def send_body(self, body: bytes, media_type: str, *, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    parser = ArgumentParser(description="Serve the local NexoRA review page.")
    parser.add_argument("--ai", action="store_true", help=f"Investigate with local Ollama model {MODEL}.")
    parser.add_argument("--source-profile", type=Path, help="Read fictional records and source conventions from a JSON profile.")
    parser.add_argument("--mysql-source", action="store_true", help="Read the configured MySQL demo source at startup.")
    parser.add_argument("--oracle-staging", action="store_true", help="Run browser-approved migrations against Oracle demo staging.")
    parser.add_argument("--setup-staging", action="store_true", help="Create missing Oracle demo tables before the first run.")
    args = parser.parse_args()
    if args.mysql_source and args.source_profile is None:
        parser.error("--mysql-source requires --source-profile")
    if args.setup_staging and not args.oracle_staging:
        parser.error("--setup-staging requires --oracle-staging")
    ReviewHandler.ai_enabled = args.ai
    ReviewHandler.oracle_staging = args.oracle_staging
    ReviewHandler.setup_staging = args.setup_staging
    if args.source_profile:
        try:
            ReviewHandler.configured_source = (
                read_mysql_source(load_source_profile(args.source_profile)) if args.mysql_source
                else read_source_profile(args.source_profile)
            )
        except (OSError, ValueError) as error:
            parser.error(f"Cannot read source profile: {error}")
        except Exception as error:
            if not args.mysql_source:
                raise
            parser.error(f"MySQL source read failed ({type(error).__name__}). Check access and the configured source schema.")
    with ThreadingHTTPServer(("127.0.0.1", 8000), ReviewHandler) as server:
        print("NexoRA review page at http://127.0.0.1:8000", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
