"""Template tags for the Plan 1 UNS Explorer page.

Inlines the committed React IIFE bundle ``uns_explorer.js`` into the Django shell
template, matching the OES gunicorn pattern (no separate static-file server).
"""

from functools import lru_cache
from pathlib import Path

from django import template
from django.utils.safestring import mark_safe

register = template.Library()

BUNDLE_PATH = (
    Path(__file__).resolve().parent.parent.parent
    / "execution"
    / "static"
    / "execution"
    / "uns_explorer.js"
)


@lru_cache(maxsize=4)
def _bundle_source(path=BUNDLE_PATH):
    source = Path(path).read_text(encoding="utf-8")
    if "</script" in source.lower() or "<!--" in source:
        raise ValueError(f"{Path(path).name} cannot be inlined into a <script> element")
    return source


@register.simple_tag
def uns_explorer_bundle_script():
    return mark_safe(f"<script>\n{_bundle_source()}\n</script>")
