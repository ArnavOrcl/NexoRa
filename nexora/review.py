"""Serve the NexoRA review demo on the local machine."""

from argparse import ArgumentParser
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from nexora.demo import SCENARIOS, DemoResult, run_demo
from nexora.migration import DEMO_RECORDS, LEGACY_TRANSACTIONS, Discrepancy
from nexora.ollama import MODEL, ask_ollama


def difference_table(issues: list[Discrepancy]) -> str:
    rows = "".join(
        f"<tr><td>{escape(f'{issue.table}/{issue.record_id}')}</td>"
        f"<td>{escape(issue.field)}</td><td>{escape(str(issue.expected))}</td>"
        f"<td>{escape(str(issue.actual) if issue.actual is not None else 'Missing')}</td></tr>"
        for issue in issues
    )
    return (
        '<table><thead><tr><th>Record</th><th>Field</th><th>Expected</th>'
        f'<th>Staged</th></tr></thead><tbody>{rows}</tbody></table>'
    )


def render_page(scenario: str = "clean", result: DemoResult | None = None, ai_enabled: bool = False) -> str:
    options = "".join(
        f'<option value="{key}"{" selected" if key == scenario else ""}>{label}</option>'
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
        findings = f'<section aria-label="Results"><h2>{status}</h2>'
        if result.initial:
            findings += "<h3>Differences on initial load</h3>" + difference_table(result.initial)
        if result.investigation is not None:
            investigation = result.investigation
            citations = ", ".join(str(step) for step in investigation.evidence_steps)
            findings += (
                f"<h3>AI investigation</h3><p>{escape(investigation.explanation)}</p>"
                f"<p>Evidence steps cited: {citations}</p><ol>"
            )
            findings += "".join(
                f"<li>{escape(step.call.name)}: {escape(str(step.data))}</li>"
                for step in investigation.trace
            )
            findings += "</ol>"
        if result.investigation_error is not None:
            findings += f"<p>{escape(result.investigation_error)}</p>"
        if result.recommendation is not None:
            findings += "<h3>Recommended retry</h3>"
            findings += f"<p>{escape(result.recommendation.explanation)}</p>"
        if result.after_retry is not None:
            findings += "<h3>After approved retry</h3>"
            findings += difference_table(result.remaining) if result.remaining else "<p>No differences.</p>"
        elif result.recommendation is not None:
            findings += (
                '<form action="/retry" method="post">'
                '<button>Approve retry in demo</button></form>'
            )
        findings += "</section>"

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
  <title>NexoRA migration review</title>
  <style>
    body {{ font: 1rem/1.5 system-ui, sans-serif; color: #182735; background: #f5f7fa; margin: 0; }}
    main {{ max-width: 48rem; padding: 2rem 1rem; margin: auto; }}
    section {{ padding: 1rem; margin: 1.5rem 0; border: 1px solid #cbd6e1; background: white; overflow-x: auto; }}
    label {{ display: block; font-weight: 600; margin-bottom: .4rem; }}
    select, button {{ font: inherit; padding: .45rem .65rem; margin: 0 .4rem .4rem 0; }}
    button {{ background: #15446a; color: white; border: 1px solid #15446a; cursor: pointer; }}
    table {{ width: 100%; border-collapse: collapse; }}
    th, td {{ text-align: left; padding: .55rem; border-bottom: 1px solid #cbd6e1; }}
    form[action="/retry"] {{ margin-top: 1rem; }}
  </style>
</head>
<body>
<main>
  <h1>NexoRA migration review</h1>
  <p>HBFDI Bank demo using fictional records.{' Recovery model: ' + MODEL + '.' if ai_enabled else ''}</p>
  <form action="/run" method="post">
    <label for="scenario">Demo scenario</label>
    <select name="scenario" id="scenario">{options}</select>
    <button>Run demo</button>
  </form>
  {findings}
  <section aria-label="Transaction conversion rules">
    <h2>Transaction conversion preview</h2>
    <table>
      <thead><tr><th>Transaction</th><th>Legacy amount</th><th>Direction</th><th>Expected staging amount</th></tr></thead>
      <tbody>{conversions}</tbody>
    </table>
  </section>
</main>
</body>
</html>"""


class ReviewHandler(BaseHTTPRequestHandler):
    ai_enabled = False

    def do_GET(self) -> None:
        if self.path == "/":
            self.send_page(render_page(ai_enabled=self.ai_enabled))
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
        body = page.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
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
