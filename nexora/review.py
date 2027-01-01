"""Serve the NexoRA review demo on the local machine."""

from argparse import ArgumentParser
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from json import dumps
from pathlib import Path
from sqlite3 import Error as SQLiteError
from urllib.parse import parse_qs

from nexora.demo import SCENARIOS, DemoResult, run_demo
from nexora.history import read_run, recent_runs, record_run
from nexora.history_view import render_history, render_saved_run
from nexora.investigation import Investigation, ToolResult
from nexora.layout import workspace_sidebar
from nexora.manual import COLUMN_RULES, RULE_LABELS, build_manual_records, default_manual_rules, legacy_value
from nexora.mapping import ACCOUNT_TYPES, MappingProposal, source_account_codes, validate_approved_mappings
from nexora.migration import Discrepancy, convert_transaction
from nexora.ollama import MODEL, ask_ollama, propose_account_mappings
from nexora.source import read_demo_source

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
    "clean": "Verify a complete load.",
    "wrong-owner": "Investigate an account linked to the wrong customer.",
    "missing-account": "Investigate missing records and approve a retry.",
}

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
    "balance_paise": "Account balance (paise)",
    "amount_paise": "Transaction amount (paise)",
    "name": "Customer name",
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
    headings = "".join(f'<th scope="col">{escape(column)}</th>' for column in columns)
    body = "".join(
        f'<tr><th scope="row"><code>{escape(str(row[0]))}</code></th>'
        + "".join(f'<td>{escape(f"{value:,}" if isinstance(value, int) else value)}</td>' for value in row[1:])
        + '</tr>'
        for row in rows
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
                legacy.id, field, legacy_value(legacy, field), getattr(actual, field, None),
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

    stage = "after the approved retry" if result.after_retry is not None else "after the initial load"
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
        heading + f'<p class="section-note">Rows read from the in-memory SQLite database {stage}.</p>'
        + '<fieldset class="staging-switcher"><legend>Choose a staging table</legend>'
        + f'<div class="staging-tabs">{"".join(tabs)}</div>'
        + staging_table("Customers", ("Customer ID", "Name", "Date of birth"), result)
        + staging_table(
            "Accounts", ("Account ID", "Customer ID", "Balance (paise)", "Account type"),
            result,
        )
        + staging_table("Transactions", ("Transaction ID", "Account ID", "Amount (paise)"), result)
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


def approved_mapping_from_form(data: dict[str, list[str]]) -> dict[str, str] | None:
    fields = {key.removeprefix("mapping_"): values for key, values in data.items() if key.startswith("mapping_")}
    if not fields and "reviewed_mappings" not in data:
        return None
    if data.get("reviewed_mappings") != ["1"] or any(len(values) != 1 for values in fields.values()):
        raise ValueError("Approve one staging type per account code")
    mapping = {code: values[0].strip().upper() for code, values in fields.items()}
    validate_approved_mappings(mapping, read_demo_source())
    return mapping


def mapping_review(scenario: str, proposals: tuple[MappingProposal, ...]) -> str:
    rows = []
    allowed_types = escape(" or ".join(ACCOUNT_TYPES))
    for proposal in proposals:
        code = escape(proposal.source_code)
        selected_type = escape(proposal.target_type or "")
        custom_input = (
            f'<label for="custom-type-{code}">Type a staging value</label>'
            f'<input type="text" id="custom-type-{code}" name="mapping_{code}" value="{selected_type}" '
            f'aria-describedby="type-hint-{code}" autocomplete="off" maxlength="30" required>'
            f'<small id="type-hint-{code}">{allowed_types}</small>'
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
    return (
        '<section class="panel mapping-review" id="mapping-review" aria-labelledby="mapping-title">'
        '<div class="agent-heading"><h2 id="mapping-title">Mapping Agent proposal</h2>'
        f'<span class="model-name">{escape(MODEL)}</span></div>'
        '<p class="section-note">Review the suggested account types. Your selections will be used for this migration.</p>'
        '<form class="mapping-form" action="/run#results" method="post">'
        f'<input type="hidden" name="scenario" value="{escape(scenario)}">'
        '<input type="hidden" name="reviewed_mappings" value="1">'
        '<div class="table-scroll"><table><thead><tr><th scope="col">Legacy code</th>'
        '<th scope="col" class="mapping-type-column">Staging type</th><th scope="col">Reason</th>'
        f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
        '<div class="form-actions"><button>Approve mappings and run</button>'
        '<span class="form-progress" role="status"></span></div></form></section>'
    )


def custom_mapping_review(scenario: str, values: dict[str, str], error: str) -> str:
    settings = default_manual_rules() | values
    tables = {}
    for table, columns in COLUMN_RULES.items():
        rows = []
        for column in columns:
            key = f"manual_{table}_{column.target}"
            label = escape(f"{table} {column.target}")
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
                f'<tr><th scope="row"><code>{escape(column.source)}</code></th><td><code>{escape(column.target)}</code></td>'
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
    return (
        '<section class="panel mapping-review" id="mapping-review" aria-labelledby="mapping-title">'
        '<h2 id="mapping-title">Custom mapping</h2>'
        '<p class="section-note">Set one transformation per attribute. Each rule applies to every row in its table. '
        'Use the same prefix for an ID and any attribute that references it.</p>'
        f'{alert}<form class="mapping-form" action="/run#results" method="post">'
        f'<input type="hidden" name="scenario" value="{escape(scenario)}">'
        '<input type="hidden" name="manual_review" value="1">'
        f'{sections}<div class="form-actions"><button>Apply rules and run</button>'
        '<span class="form-progress" role="status"></span></div></form></section>'
    )


def result_action(
    result: DemoResult, approved_mapping: dict[str, str] | None = None, manual_values: dict[str, str] | None = None,
    run_id: str | None = None,
) -> str:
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
    if result.remaining:
        return (
            '<aside class="review-action needs-review"><h3>Manual review required</h3>'
            '<p>Check the source and staging values before cutover. This discrepancy requires a manual correction.</p></aside>'
        )
    return ""


def render_page(
    scenario: str = "clean", result: DemoResult | None = None, ai_enabled: bool = False, *,
    proposals: tuple[MappingProposal, ...] | None = None, mapping_error: str = "",
    approved_mapping: dict[str, str] | None = None, manual_values: dict[str, str] | None = None,
    run_id: str | None = None, history_error: bool = False,
) -> str:
    options = "".join(
        f'<label class="scenario-option" for="scenario-{key}">'
        f'<input id="scenario-{key}" type="radio" name="scenario" value="{key}"'
        f'{" checked" if key == scenario else ""} aria-describedby="hint-{key}">'
        f'<strong>{escape(label)}</strong><span id="hint-{key}">{escape(SCENARIO_DESCRIPTIONS[key])}</span></label>'
        for key, label in SCENARIOS.items()
    )
    conversions = "".join(
        f"<tr><td>{legacy.id}</td><td>{legacy.amount_rupees} rupees</td>"
        f"<td>{legacy.direction}</td><td>{convert_transaction(legacy).amount_paise:,} paise</td></tr>"
        for legacy in read_demo_source().transactions
    )
    mapping_panel = ""
    if proposals is not None:
        mapping_panel = mapping_review(scenario, proposals)
    elif manual_values is not None and result is None:
        mapping_panel = custom_mapping_review(scenario, manual_values, mapping_error)
    elif mapping_error:
        mapping_panel = f'<p class="panel agent-message" id="mapping-review" role="alert">{escape(mapping_error)}</p>'
    reviewing = proposals is not None or (manual_values is not None and result is None)
    run_button = "" if reviewing else '<button>Run demo <span aria-hidden="true">↗</span></button>'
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
    <header class="page-header">
      <p class="context"><strong class="bank-label">HBFDI Bank</strong><span>Demo environment</span></p>
      <h1 id="page-title">Migration review</h1>
      <p class="intro">Move sample bank records from legacy to staging, check what changed, and decide whether the migration is ready for cutover.</p>
    </header>
    <div class="launch-grid">
      <form class="scenario-form panel" id="scenario-form" action="/run#results" method="post">
        <fieldset><legend>Choose a scenario</legend>{options}</fieldset>
        <div class="form-actions">
          {run_button}{mapping_button}
          <button class="secondary-action" formaction="/custom-mappings#mapping-review">Custom mapping</button>
          <span class="form-progress" role="status"></span>
        </div>
      </form>
      <section class="pipeline" aria-labelledby="pipeline-title">
        <h2 id="pipeline-title">Agent orchestration</h2>
        <ol class="pipeline-overview"{" hidden" if proposals is not None else ""}>
          <li><span class="task-icon" aria-hidden="true">⇩</span><div><strong>Load</strong><p>Stage customers, accounts, and transactions in order.</p></div></li>
          <li><span class="task-icon" aria-hidden="true">≡</span><div><strong>Reconcile</strong><p>Check staged records and account ownership against the source.</p></div></li>
          <li><span class="task-icon" aria-hidden="true">✓</span><div><strong>Review</strong><p>Inspect discrepancies, approve an eligible retry, and recheck the load.</p></div></li>
        </ol>
        <ol class="mapping-workflow"{" hidden" if proposals is None else ""}>
          <li data-stage="inspect-mappings"{" data-done" if proposals is not None else ""}><span class="task-icon" aria-hidden="true">≡</span><div><strong>Read legacy codes</strong><p>Source reader</p></div></li>
          <li data-stage="propose-mappings"{" data-done" if proposals is not None else ""}><span class="task-icon" aria-hidden="true">◇</span><div><strong>Propose mappings</strong><p>Mapping Agent · {escape(MODEL)}</p></div></li>
          <li data-stage="review-mappings"{" hidden" if proposals is None else " data-awaiting"}><span class="task-icon" aria-hidden="true">✓</span><div><strong>Await reviewer approval</strong><p>Review the proposed staging types.</p></div></li>
        </ol>
        <ol class="live-workflow" hidden>
          <li data-stage="load"><span class="task-icon" aria-hidden="true">⇩</span><div><strong>Load records</strong><p>Migration engine</p></div></li>
          <li data-stage="reconcile"><span class="task-icon" aria-hidden="true">≡</span><div><strong>Reconcile staging</strong><p>Reconciliation checks</p></div></li>
          <li data-stage="investigate"{"" if ai_enabled else " hidden"}><span class="task-icon" aria-hidden="true">🤖</span><div><strong>Investigate discrepancies</strong><p>Recovery agent · {escape(MODEL)}</p></div></li>
          <li data-stage="retry" hidden><span class="task-icon" aria-hidden="true">↻</span><div><strong>Apply approved retry</strong><p>Migration engine</p></div></li>
          <li data-stage="recheck" hidden><span class="task-icon" aria-hidden="true">✓</span><div><strong>Recheck staging</strong><p>Reconciliation checks</p></div></li>
        </ol>
        <p class="workflow-status" role="status"></p>
      </section>
    </div>
  <div class="review-content">
  {mapping_panel}
  {findings}
  {staging_preview(result)}
  <section class="panel" id="conversions" aria-label="Transaction conversion rules">
    <h2>Transaction conversion preview</h2>
    <p class="section-note">Legacy rupees become signed paise in staging. Debits are negative and credits are positive.</p>
    <div class="table-scroll"><table>
      <thead><tr><th>Transaction</th><th>Legacy amount</th><th>Direction</th><th>Expected staging amount</th></tr></thead>
      <tbody>{conversions}</tbody>
    </table></div>
  </section>
  </div>
</main>
</div>
<script>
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
    const overview = pipeline.querySelector('.pipeline-overview');
    const mappingWorkflow = pipeline.querySelector('.mapping-workflow');
    const migrationWorkflow = pipeline.querySelector('.live-workflow');
    const status = pipeline.querySelector('.workflow-status');
    let active;
    const isRetry = action.pathname === '/retry';
    const isMapping = action.pathname === '/mappings';
    const workflow = isMapping ? mappingWorkflow : migrationWorkflow;
    workflow.querySelectorAll('[data-done], [aria-current]').forEach(step => {{
      delete step.dataset.done;
      step.removeAttribute('aria-current');
    }});
    form.dataset.submitting = 'true';
    const progressText = isMapping ? 'Asking the Mapping Agent…'
      : isRetry ? 'Retrying and rechecking…' : 'Running migration and checks…';
    progress.textContent = progressText;
    overview.hidden = true;
    mappingWorkflow.hidden = !isMapping;
    migrationWorkflow.hidden = isMapping;
    mappingWorkflow.querySelector('[data-stage="review-mappings"]').hidden = true;
    status.textContent = progressText;
    if (isRetry) {{
      workflow.querySelectorAll('[data-stage="retry"], [data-stage="recheck"]').forEach(step => step.hidden = false);
      pipeline.scrollIntoView({{block: 'nearest'}});
    }}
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
          if (update.stage) {{
            const step = workflow.querySelector('[data-stage="' + update.stage + '"]');
            if (!step) continue;
            if (active) {{
              active.removeAttribute('aria-current');
              active.dataset.done = '';
            }}
            step.setAttribute('aria-current', 'step');
            active = step;
            status.textContent = step.querySelector('strong').textContent + ' in progress';
          }}
          if (update.html) {{
            const next = new DOMParser().parseFromString(update.html, 'text/html');
            document.querySelector('.workspace').replaceWith(next.querySelector('.workspace'));
            (document.getElementById('results') || document.getElementById('mapping-review'))?.scrollIntoView();
            return;
          }}
        }}
      }}
      throw new Error('Run ended without a result');
    }} catch {{
      if (active) active.removeAttribute('aria-current');
      status.textContent = isMapping ? 'No mapping proposal was returned. Try again.'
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

    def do_GET(self) -> None:
        if self.path == "/":
            self.send_page(render_page(ai_enabled=self.ai_enabled))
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
        if self.path not in ("/run", "/retry", "/mappings", "/custom-mappings"):
            self.send_error(404)
            return

        investigator = ask_ollama if self.ai_enabled else None
        approve_retry = self.path == "/retry"
        length = self.headers.get("Content-Length", "0")
        if not length.isascii() or not length.isdecimal() or len(length) > 5 or int(length) > 65536:
            self.send_error(400, "Invalid form length")
            return
        data = parse_qs(self.rfile.read(int(length)).decode("utf-8", errors="replace"), keep_blank_values=True)
        scenario = "missing-account" if approve_retry else data.get("scenario", [""])[0]
        if scenario not in SCENARIOS:
            self.send_error(400, "Select a demo scenario")
            return

        if self.path == "/custom-mappings":
            self.send_page(render_page(scenario, ai_enabled=self.ai_enabled, manual_values={}))
            return

        if self.path == "/mappings":
            if not self.ai_enabled:
                self.send_error(403, "Start the review page with --ai to use the Mapping Agent")
                return
            self.send_mapping_proposal(scenario, streaming=self.headers.get("Accept") == "application/x-ndjson")
            return

        try:
            approved_mapping = approved_mapping_from_form(data)
        except ValueError as error:
            if self.headers.get("Accept") == "application/x-ndjson":
                self.send_body(dumps({"error": str(error)}).encode("utf-8"), "application/json; charset=utf-8", status=400)
            else:
                self.send_error(400, str(error))
            return

        streaming = self.headers.get("Accept") == "application/x-ndjson"
        manual_values = None
        if any(key.startswith("manual_") for key in data):
            fields = {key: values for key, values in data.items() if key.startswith("manual_") and key != "manual_review"}
            manual_values = {key: values[0] for key, values in fields.items()}
            try:
                if data.get("manual_review") != ["1"] or any(len(values) != 1 for values in fields.values()):
                    raise ValueError("Enter one rule per staging attribute.")
                if approved_mapping is not None:
                    raise ValueError("Choose custom values or account mapping approval for this run.")
                build_manual_records(read_demo_source(), manual_values)
            except ValueError as error:
                page = render_page(
                    scenario, ai_enabled=self.ai_enabled, manual_values=manual_values, mapping_error=str(error)
                )
                if streaming:
                    self.send_body((dumps({"html": page}) + "\n").encode("utf-8"), "application/x-ndjson; charset=utf-8")
                else:
                    self.send_page(page)
                return
            investigator = None

        retry_of = None
        if approve_retry and "retry_of" in data:
            ids = data["retry_of"]
            if len(ids) != 1 or len(ids[0]) != 32:
                self.send_error(400, "Invalid original run ID")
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
            ):
                self.send_error(400, "Retry approval must match the original blocked run and its mapping rules")
                return

        if not streaming:
            result = run_demo(
                scenario, approve_retry=approve_retry, investigator=investigator,
                approved_account_mapping=approved_mapping, manual_values=manual_values,
            )
            self.send_page(self.completed_page(scenario, result, approve_retry, approved_mapping, manual_values, retry_of))
            return

        try:
            self.start_stream()
            result = run_demo(
                scenario, approve_retry=approve_retry, investigator=investigator,
                approved_account_mapping=approved_mapping, manual_values=manual_values,
                on_stage=lambda stage: self.send_update(stage=stage),
            )
            self.send_update(html=self.completed_page(scenario, result, approve_retry, approved_mapping, manual_values, retry_of))
        except (BrokenPipeError, ConnectionResetError):
            return

    def completed_page(
        self, scenario: str, result: DemoResult, retry_approved: bool,
        approved_mapping: dict[str, str] | None, manual_values: dict[str, str] | None,
        retry_of: str | None = None,
    ) -> str:
        try:
            run = record_run(
                scenario, result, retry_approved=retry_approved,
                approved_mapping=approved_mapping, manual_rules=manual_values, retry_of=retry_of,
            )
        except (OSError, SQLiteError):
            run = None
        return render_page(
            scenario, result, self.ai_enabled, approved_mapping=approved_mapping, manual_values=manual_values,
            run_id=run.id if run is not None else None, history_error=run is None,
        )

    def send_mapping_proposal(self, scenario: str, *, streaming: bool) -> None:
        try:
            if streaming:
                self.start_stream()
                self.send_update(stage="inspect-mappings")
            codes = source_account_codes(read_demo_source())
            if streaming:
                self.send_update(stage="propose-mappings")
            try:
                proposals = propose_account_mappings(codes)
            except (OSError, ValueError):
                page = render_page(
                    scenario, ai_enabled=True,
                    mapping_error="The Mapping Agent could not return a proposal. Check that Ollama is running and try again.",
                )
            else:
                page = render_page(scenario, ai_enabled=True, proposals=proposals)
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
    ReviewHandler.ai_enabled = parser.parse_args().ai
    with ThreadingHTTPServer(("127.0.0.1", 8000), ReviewHandler) as server:
        print("NexoRA review page at http://127.0.0.1:8000", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
