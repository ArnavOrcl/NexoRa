"""Serve the NexoRA review demo on the local machine."""

from argparse import ArgumentParser
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
        f"<td>{escape(display_value(issue.actual))}</td></tr>"
        for issue in issues
    )
    return (
        '<div class="table-scroll"><table><thead><tr><th>Record</th><th>What was checked</th>'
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
        return "Checked which accounts were sent to staging", f"<p>Accounts sent: <strong>{escape(accounts)}</strong></p>"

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
        steps.append(f'<li><strong>{escape(title)}</strong>{cited}{detail}</li>')

    return (
        '<section class="agent-report" aria-labelledby="investigation-title">'
        '<div class="agent-heading"><h3 id="investigation-title">AI recovery investigation</h3>'
        f'<span class="model-name">{escape(MODEL)}</span></div>'
        f'<p class="agent-summary">{escape(investigation.explanation)}</p>'
        '<details class="agent-trace"><summary>How the agent investigated</summary>'
        f'<ol>{"".join(steps)}</ol></details></section>'
    )


def result_action(result: DemoResult) -> str:
    if result.after_retry is not None:
        detail = difference_table(result.remaining) if result.remaining else "<p>No differences remain.</p>"
        return '<aside class="review-action"><h3>After approved retry</h3>' + detail + '</aside>'
    if result.recommendation is not None:
        return (
            '<aside class="review-action"><h3>Recommended retry</h3>'
            f'<p>{escape(result.recommendation.explanation)}</p>'
            '<form action="/retry#results" method="post"><button>Approve retry in demo</button>'
            '<span class="form-progress" role="status"></span></form></aside>'
        )
    if result.remaining:
        return (
            '<aside class="review-action"><h3>Manual review required</h3>'
            '<p>Review the differences before cutover. There is no automatic retry for this discrepancy.</p></aside>'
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
        layout = "result-layout has-action" if action else "result-layout"
        findings = (
            '<section class="results panel" id="results" aria-label="Results">'
            '<div class="results-heading"><div><p class="context">Migration result</p>'
            f'<h2>{escape(SCENARIOS[scenario])}</h2></div><span class="run-state {status_class}">{status}</span></div>'
            f'<div class="{layout}"><div class="result-evidence">'
        )
        if result.initial:
            findings += "<h3>Differences on initial load</h3>" + difference_table(result.initial)
        else:
            findings += "<p>All staged customers, accounts, and transactions match the source.</p>"
        if result.investigation is not None:
            findings += investigation_report(result.investigation)
        if result.investigation_error is not None:
            findings += f'<p class="agent-message">{escape(result.investigation_error)}</p>'
        findings += f"</div>{action}</div></section>"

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
      <p class="context">HBFDI Bank <span>Demo environment</span></p>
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
        <ol>
          <li><strong>Load</strong><p>Stage customers, accounts, and transactions in order.</p></li>
          <li><strong>Reconcile</strong><p>Check staged records and account ownership against the source.</p></li>
          <li><strong>Review</strong><p>Inspect discrepancies, approve an eligible retry, and recheck the load.</p></li>
        </ol>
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
  document.querySelectorAll('form[method="post"]').forEach(form => {{
    const progress = form.querySelector('.form-progress');
    form.addEventListener('submit', event => {{
      if (form.dataset.submitting) {{
        event.preventDefault();
        return;
      }}
      form.dataset.submitting = 'true';
      progress.textContent = form.id === 'scenario-form' ? 'Running migration and checks…' : 'Retrying and rechecking…';
    }});
    window.addEventListener('pageshow', () => {{
      delete form.dataset.submitting;
      progress.textContent = '';
    }});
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
        if self.path == "/retry":
            scenario = "missing-account"
            result = run_demo(scenario, approve_retry=True, investigator=investigator)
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
            result = run_demo(scenario, investigator=investigator)
        else:
            self.send_error(404)
            return
        self.send_page(render_page(scenario, result, self.ai_enabled))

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
