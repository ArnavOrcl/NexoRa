"""Shared navigation for the migration workspace."""

from html import escape

from nexora.ollama import MODEL


def workspace_sidebar(*, in_history: bool = False, ai_enabled: bool = False) -> str:
    base = "/" if in_history else ""
    review_current = '' if in_history else ' aria-current="page"'
    history_current = ' aria-current="page"' if in_history else ''
    engine = f"Local AI · {escape(MODEL)}" if ai_enabled else "Rules mode"
    return f"""<aside class="sidebar">
  <a class="brand" href="/" aria-label="NexoRA dashboard"><span class="brand-mark" aria-hidden="true">N</span>NexoRA</a>
  <nav aria-label="Workspace">
    <a href="{base}#review"{review_current}>Migration review</a>
    <a href="{base}#staging">Staging tables</a>
    <a href="{base}#conversions">Conversion rules</a>
    <a href="/history"{history_current}>Run history</a>
  </nav>
  <p class="engine">{engine}</p>
</aside>"""
