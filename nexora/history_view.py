"""Render read-only run history for the local review app."""

from dataclasses import asdict
from html import escape
from json import dumps

from nexora.demo import SCENARIOS
from nexora.history import RunSummary, SavedRun
from nexora.layout import workspace_sidebar
from nexora.manual import COLUMN_RULES, RULE_LABELS


def history_page(title: str, content: str, *, ai_enabled: bool, detail: bool = False) -> str:
    back = (
        '<a href="/history">← Back to run history</a><a href="/">Dashboard</a>' if detail
        else '<a href="/">← Back to dashboard</a>'
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)} | NexoRA</title>
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;650;700&display=swap">
  <link rel="stylesheet" href="/review.css">
</head>
<body class="history-view"><div class="app-shell">
  {workspace_sidebar(in_history=True, ai_enabled=ai_enabled)}
  <main class="workspace">
    <header class="page-header"><nav class="history-return" aria-label="Return links">{back}</nav><h1>{escape(title)}</h1></header>{content}
  </main>
</div></body></html>"""


def status_label(status: str) -> str:
    return "Reconciliation passed" if status == "passed" else "Cutover blocked"


def run_link(run_id: str) -> str:
    return f'<a href="/history/{escape(run_id)}"><code>{escape(run_id[:12])}</code></a>'


def render_history(runs: list[RunSummary], *, ai_enabled: bool = False) -> str:
    rows = "".join(
        f'<tr><td>{run_link(run.id)}</td>'
        f'<td>{escape(SCENARIOS.get(run.scenario, run.scenario))}</td>'
        f'<td>{status_label(run.status)}</td><td><time datetime="{escape(run.completed_at)}">'
        f'{escape(run.completed_at[:19].replace("T", " "))} UTC</time></td>'
        f'<td>{run_link(run.retry_of) if run.retry_of else "—"}</td></tr>'
        for run in runs
    )
    content = '<p>No completed runs have been saved yet.</p>'
    if rows:
        content = (
            '<div class="table-scroll history-links"><table><thead><tr><th>Run ID</th><th>Scenario</th>'
            f'<th>Result</th><th>Completed</th><th>Retry of</th></tr></thead><tbody>{rows}</tbody></table></div>'
        )
    return history_page("Run history", '<section class="panel">' + content + '</section>', ai_enabled=ai_enabled)


def data_table(headers: tuple[str, ...], rows) -> str:
    head = "".join(f'<th scope="col">{escape(header)}</th>' for header in headers)
    body = "".join(
        "<tr>" + "".join(f'<td>{escape(str(value)) if value is not None else "—"}</td>' for value in row) + "</tr>"
        for row in rows
    )
    return f'<div class="table-scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def differences(issues: list[dict], empty_message: str) -> str:
    if not issues:
        return f'<p class="section-note">{escape(empty_message)}</p>'
    return data_table(
        ("Record", "Attribute", "Expected", "In staging"),
        ((f'{issue["table"]}/{issue["record_id"]}', issue["field"], issue["expected"],
          issue["actual"] if issue["actual"] is not None else "Missing") for issue in issues),
    )


def mapping_panel(evidence: dict) -> str:
    manual = evidence["custom_rules"]
    parts = [f'<p class="section-note">Declared source date format: {escape(evidence["source_date_format"])}</p>']
    if evidence.get("currency_code") and evidence.get("minor_unit"):
        parts.append(f'<p class="section-note">Currency {escape(evidence["currency_code"])} · {escape(evidence["minor_unit"])}</p>')
    if manual is not None:
        rows = []
        for table, columns in COLUMN_RULES.items():
            for column in columns:
                key = f"manual_{table}_{column.target}"
                if key in manual:
                    operation = manual[key]
                    setting = manual.get(f"{key}_setting") if operation in ("prefix", "scale", "map-codes") else None
                    rows.append((table, column.target, RULE_LABELS.get(operation, operation), setting))
        if rows:
            parts.append(data_table(("Table", "Staging attribute", "Rule", "Setting"), rows))
        else:
            parts.append('<p class="section-note">This run used an earlier custom mapping format. See the JSON tab for its saved values.</p>')
    else:
        account_types = evidence["approved_account_mapping"] or evidence.get("default_account_mapping")
        if account_types:
            parts.append(data_table(("Legacy account code", "Staging type"), account_types.items()))
        else:
            parts.append('<p class="section-note">This run did not save individual account-type mappings.</p>')
    return "".join(parts)


def agent_panel(evidence: dict) -> str:
    agent = evidence["investigation"]
    if agent is None:
        note = evidence["investigation_error"] or "No AI investigation was recorded for this run."
        return f'<p class="section-note">{escape(note)}</p>'

    titles = {
        "reconciliation": "Compared source and staging",
        "load_report": "Checked which accounts were sent to staging",
        "source_relationships": "Traced the source relationships",
    }
    steps = []
    for index, step in enumerate(agent["trace"], 1):
        name = step["call"]["name"]
        details = step["data"]
        cited = '<span class="evidence-used">Cited</span>' if index in agent["evidence_steps"] else ""
        description = ""
        if name == "reconciliation":
            description = differences(details["discrepancies"], "No differences.")
        elif name == "load_report":
            accounts = ", ".join(details["accounts_submitted"]) or "None"
            description = f'<p>Accounts sent: {escape(accounts)}</p>'
        elif name == "source_relationships" and details["account"] is not None:
            account = details["account"]
            transactions = ", ".join(row["id"] for row in details["transactions"]) or "None"
            description = data_table(("Account", "Source customer", "Linked transactions"), (
                (account["id"], account["customer_id"], transactions),
            ))
        steps.append(f'<li><strong>{escape(titles.get(name, name))}</strong>{cited}{description}</li>')
    return f'<p class="history-agent-summary">{escape(agent["explanation"])}</p><ol class="history-evidence">{"".join(steps)}</ol>'


def staged_panel(evidence: dict) -> str:
    parts = []
    for table, rows in evidence["staged"].items():
        content = '<p class="section-note">No staged rows.</p>'
        if rows:
            columns = tuple(rows[0])
            values = [tuple(row[field] for field in columns) for row in rows]
            if evidence.get("staging_reference"):
                timestamps = (evidence.get("staged_updated_at") or {}).get(table, {})
                values = [(*value, timestamps.get(row["id"]) or "Unknown") for row, value in zip(rows, values)]
                columns += ("Last updated (UTC)",)
            content = data_table(columns, values)
        parts.append(f'<h3>{escape(table.title())} <span class="section-note">{len(rows)}</span></h3>{content}')
    return "".join(parts)


def json_panel(data: object, panel: str) -> str:
    json_id = f"history-json-{panel}"
    formatted = escape(dumps(data, indent=2, ensure_ascii=False))
    compact = escape(dumps(data, separators=(",", ":"), ensure_ascii=False))
    return (
        '<div class="history-json"><label class="compare-toggle">'
        f'<input type="checkbox" role="switch" aria-controls="{json_id}" checked> Beautify JSON</label>'
        f'<div id="{json_id}">'
        f'<pre class="history-data json-formatted"><code>{formatted}</code></pre>'
        f'<pre class="history-data json-compact"><code>{compact}</code></pre></div></div>'
    )


def panel_with_json(panel: str, label: str, readable: str, data: object) -> str:
    return (
        '<div class="history-panel-view"><label class="compare-toggle history-json-toggle">'
        f'<input type="checkbox" role="switch" aria-label="Show JSON for {escape(label.lower())}" '
        f'aria-controls="history-payload-{panel}"> Show JSON</label>'
        f'<div class="history-readable">{readable}</div>'
        f'<div class="history-payload" id="history-payload-{panel}">{json_panel(data, panel)}</div></div>'
    )


def render_saved_run(run: SavedRun, *, ai_enabled: bool = False) -> str:
    evidence = run.evidence
    summary = run.summary
    after_retry = evidence["after_retry"]
    retry = "Approved" if evidence["retry_approved"] else "No approval recorded"
    status = escape(status_label(summary.status))
    body = (
        '<section class="panel history-summary" aria-label="Run summary">'
        f'<span class="run-state {escape(summary.status)}">{status}</span>'
        '<dl class="history-meta">'
        f'<div><dt>Run ID</dt><dd><code>{escape(summary.id)}</code></dd></div>'
        f'<div><dt>Completed</dt><dd>{escape(summary.completed_at[:19].replace("T", " "))} UTC</dd></div>'
        f'<div><dt>Mapping</dt><dd>{escape(evidence["mapping_mode"].title())}</dd></div>'
        f'<div><dt>Retry decision</dt><dd>{retry}</dd></div></dl>'
    )
    if summary.retry_of is not None:
        body += f'<p class="history-links">Retry of run {run_link(summary.retry_of)}</p>'
    if evidence.get("correction_of") is not None:
        body += f'<p class="history-links">Approved owner correction of run {run_link(evidence["correction_of"])}</p>'
    if evidence.get("staging_reference"):
        body += f'<p>Oracle staging run ID <code>{escape(evidence["staging_reference"])}</code></p>'
    if run.retries:
        links = "".join(f'<li>{run_link(item.id)} · {status_label(item.status)}</li>' for item in run.retries)
        body += f'<h3>Retries</h3><ul class="history-links">{links}</ul>'
    body += '</section>'
    results = '<h3>Initial differences</h3>' + differences(evidence["initial_differences"], "No differences on the initial load.")
    if after_retry is not None:
        results += '<h3>Reconciliation after retry</h3>' + differences(after_retry, "No differences remain.")
    if evidence.get("after_correction") is not None:
        results += '<h3>Reconciliation after owner correction</h3>' + differences(evidence["after_correction"], "No differences remain.")

    result_data = {
        "status": summary.status, "initial_differences": evidence["initial_differences"],
        "retry_approved": evidence["retry_approved"], "retry_recommendation": evidence["retry_recommendation"],
        "retry_of": summary.retry_of, "after_retry": after_retry,
        "correction_of": evidence.get("correction_of"), "after_correction": evidence.get("after_correction"),
    }
    mapping_data = {field: evidence.get(field) for field in (
        "mapping_mode", "approved_account_mapping", "default_account_mapping", "custom_rules", "source_date_format",
    )}
    agent_data = {field: evidence[field] for field in ("investigation", "investigation_error")}
    tabs = (
        ("results", "Results", panel_with_json("results", "Results", results, result_data)),
        ("mappings", "Mapping rules", panel_with_json("mappings", "Mapping rules", mapping_panel(evidence), mapping_data)),
        ("agent", "Agent evidence", panel_with_json("agent", "Agent evidence", agent_panel(evidence), agent_data)),
        ("records", "Staged records", panel_with_json("records", "Staged records", staged_panel(evidence), evidence["staged"])),
        ("json", "JSON", json_panel(asdict(run), "full-run")),
    )
    controls = "".join(
        f'<input class="staging-tab-input" id="history-tab-{key}" name="history-section" type="radio"'
        f'{" checked" if key == "results" else ""}><label for="history-tab-{key}">{label}</label>'
        for key, label, _ in tabs
    )
    panels = "".join(
        f'<section class="history-panel" data-history-panel="{key}" aria-label="{label}">{content}</section>'
        for key, label, content in tabs
    )
    body += (
        '<section class="panel history-detail"><fieldset class="staging-switcher"><legend>Run details</legend>'
        f'<div class="staging-tabs">{controls}</div>{panels}</fieldset></section>'
    )
    return history_page(SCENARIOS.get(summary.scenario, summary.scenario), body, ai_enabled=ai_enabled, detail=True)
