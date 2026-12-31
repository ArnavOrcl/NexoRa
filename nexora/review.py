"""Serve the NexoRA review demo on the local machine."""

from argparse import ArgumentParser
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from json import dumps
from pathlib import Path
from urllib.parse import parse_qs

from nexora.demo import SCENARIOS, DemoResult, run_demo
from nexora.investigation import Investigation, ToolResult
from nexora.migration import DEMO_RECORDS, LEGACY_TRANSACTIONS, Discrepancy
from nexora.ollama import MODEL, ask_ollama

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


def result_action(result: DemoResult) -> str:
    if result.after_retry is not None:
        detail = difference_table(result.remaining) if result.remaining else "<p>No differences remain.</p>"
        return '<aside class="review-action retry-outcome"><h3>After approved retry</h3>' + detail + '</aside>'
    if result.recommendation is not None:
        return (
            '<aside class="review-action needs-review"><div><h3>Recommended retry</h3>'
            f'<p>{escape(result.recommendation.explanation)}</p></div>'
            '<form class="form-actions" action="/retry#results" method="post"><button>Approve retry in demo</button>'
            '<span class="form-progress" role="status"></span></form></aside>'
        )
    if result.remaining:
        return (
            '<aside class="review-action needs-review"><h3>Manual review required</h3>'
            '<p>Check the source and staging values before cutover. This discrepancy requires a manual correction.</p></aside>'
        )
    return ""


def render_page(scenario: str = "clean", result: DemoResult | None = None, ai_enabled: bool = False) -> str:
    options = "".join(
        f'<label class="scenario-option" for="scenario-{key}">'
        f'<input id="scenario-{key}" type="radio" name="scenario" value="{key}"'
        f'{" checked" if key == scenario else ""} aria-describedby="hint-{key}">'
        f'<strong>{escape(label)}</strong><span id="hint-{key}">{escape(SCENARIO_DESCRIPTIONS[key])}</span></label>'
        for key, label in SCENARIOS.items()
    )
    conversions = "".join(
        f"<tr><td>{legacy.id}</td><td>{legacy.amount_rupees} rupees</td>"
        f"<td>{legacy.direction}</td><td>{staged.amount_paise:,} paise</td></tr>"
        for legacy, staged in zip(LEGACY_TRANSACTIONS, DEMO_RECORDS.transactions)
    )
    findings = ""
    if result is not None:
        status = "Cutover blocked" if result.remaining else "Reconciliation passed"
        status_class = "blocked" if result.remaining else "passed"
        action = result_action(result)
        findings = (
            '<section class="results panel" id="results" aria-label="Results">'
            '<div class="results-heading"><div><p class="context">Migration result</p>'
            f'<h2>{escape(SCENARIOS[scenario])}</h2></div><span class="run-state {status_class}">{status}</span></div>'
            f'{action}<div class="result-evidence">'
        )
        if result.initial:
            count = len(result.initial)
            findings += (
                '<div class="findings-heading"><h3>Differences on initial load</h3>'
                f'<span>{count} {"difference" if count == 1 else "differences"}</span></div>'
                + difference_table(result.initial)
            )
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
<aside class="sidebar">
  <a class="brand" href="/"><span class="brand-mark" aria-hidden="true">N</span>NexoRA</a>
  <nav aria-label="Workspace">
    <a href="#review">Migration review</a>
    <a href="#conversions">Conversion rules</a>
  </nav>
  <p class="engine">{'Local AI · ' + escape(MODEL) if ai_enabled else 'Rules mode'}</p>
</aside>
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
          <button>Run demo <span aria-hidden="true">↗</span></button>
          <span class="form-progress" role="status"></span>
        </div>
      </form>
      <section class="pipeline" aria-labelledby="pipeline-title">
        <h2 id="pipeline-title">What the demo checks</h2>
        <ol class="pipeline-overview">
          <li><span class="task-icon" aria-hidden="true">⇩</span><div><strong>Load</strong><p>Stage customers, accounts, and transactions in order.</p></div></li>
          <li><span class="task-icon" aria-hidden="true">≡</span><div><strong>Reconcile</strong><p>Check staged records and account ownership against the source.</p></div></li>
          <li><span class="task-icon" aria-hidden="true">✓</span><div><strong>Review</strong><p>Inspect discrepancies, approve an eligible retry, and recheck the load.</p></div></li>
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
  {findings}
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
  document.addEventListener('submit', async event => {{
    const form = event.target;
    if (!form.matches('form[method="post"]') || !window.TextDecoderStream) return;
    event.preventDefault();
    if (document.querySelector('form[data-submitting]')) return;
    const progress = form.querySelector('.form-progress');
    const pipeline = document.querySelector('.pipeline');
    const title = pipeline.querySelector('h2');
    const overview = pipeline.querySelector('.pipeline-overview');
    const workflow = pipeline.querySelector('.live-workflow');
    const status = pipeline.querySelector('.workflow-status');
    let active;
    workflow.querySelectorAll('[data-done]').forEach(step => delete step.dataset.done);
    form.dataset.submitting = 'true';
    progress.textContent = form.id === 'scenario-form' ? 'Running migration and checks…' : 'Retrying and rechecking…';
    title.textContent = 'Live migration workflow';
    overview.hidden = true;
    workflow.hidden = false;
    status.textContent = 'Waiting for the migration to start…';
    if (form.id !== 'scenario-form') {{
      workflow.querySelectorAll('[data-stage="retry"], [data-stage="recheck"]').forEach(step => step.hidden = false);
      pipeline.scrollIntoView({{block: 'nearest'}});
    }}
    try {{
      const response = await fetch(form.action, {{
        method: 'POST',
        headers: {{Accept: 'application/x-ndjson'}},
        body: new URLSearchParams(new FormData(form)),
      }});
      if (!response.ok || !response.body) throw new Error('Run request failed');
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
            document.getElementById('results').scrollIntoView();
            return;
          }}
        }}
      }}
      throw new Error('Run ended without a result');
    }} catch {{
      if (active) active.removeAttribute('aria-current');
      status.textContent = 'The run did not return a result. Submit again to retry.';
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
        elif self.path in STATIC_FILES:
            path, media_type = STATIC_FILES[self.path]
            try:
                self.send_body(path.read_bytes(), media_type)
            except FileNotFoundError:
                self.send_error(404)
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        investigator = ask_ollama if self.ai_enabled else None
        approve_retry = self.path == "/retry"
        if approve_retry:
            scenario = "missing-account"
        elif self.path == "/run":
            length = self.headers.get("Content-Length", "")
            if not length.isascii() or not length.isdecimal() or len(length) > 4 or int(length) > 1024:
                self.send_error(400, "Invalid form length")
                return
            data = parse_qs(self.rfile.read(int(length)).decode("utf-8", errors="replace"))
            scenario = data.get("scenario", [""])[0]
            if scenario not in SCENARIOS:
                self.send_error(400, "Select a demo scenario")
                return
        else:
            self.send_error(404)
            return
        if self.headers.get("Accept") != "application/x-ndjson":
            result = run_demo(scenario, approve_retry=approve_retry, investigator=investigator)
            self.send_page(render_page(scenario, result, self.ai_enabled))
            return

        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

        def send_update(**update: str) -> None:
            self.wfile.write((dumps(update) + "\n").encode("utf-8"))
            self.wfile.flush()

        try:
            result = run_demo(
                scenario, approve_retry=approve_retry, investigator=investigator,
                on_stage=lambda stage: send_update(stage=stage),
            )
            send_update(html=render_page(scenario, result, self.ai_enabled))
        except (BrokenPipeError, ConnectionResetError):
            return

    def send_page(self, page: str) -> None:
        self.send_body(page.encode("utf-8"), "text/html; charset=utf-8")

    def send_body(self, body: bytes, media_type: str) -> None:
        self.send_response(200)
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
