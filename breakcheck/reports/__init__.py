"""Report writers: terminal text, JSON, Markdown, SARIF 2.1.0 and HTML."""

from .html import render_html
from .json_out import render_json
from .markdown import render_markdown
from .sarif import render_sarif
from .text import render_text

RENDERERS = {
    "text": render_text,
    "json": render_json,
    "markdown": render_markdown,
    "sarif": render_sarif,
    "html": render_html,
}

__all__ = ["RENDERERS", "render_html", "render_json", "render_markdown", "render_sarif", "render_text"]
