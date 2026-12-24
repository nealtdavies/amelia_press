"""Render the site's own pages (projects, episodes, forms, team) in the report's style."""

from __future__ import annotations

from typing import Any

from .billing import price_text
from .report import _asset, _env, _length_text


def render_page(template: str, *, title: str, **values: Any) -> str:
    return _env.get_template(template).render(
        title=title, css=_asset("report.css"), site_css=_asset("site.css"), price=price_text, length=_length_text,
        **values)
