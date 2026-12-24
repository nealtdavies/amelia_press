"""Render the site's own pages: the front page, sign-in, projects, episodes, forms and team."""

from __future__ import annotations

from importlib import resources
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response

from .billing import price_text
from .report import _asset, _env, _length_text

# The typeface and the brand artwork: the only files served to someone who has not signed in.
ASSETS = {"mona-sans.woff2": "font/woff2", "mona-sans-ext.woff2": "font/woff2",
          "mona-sans-OFL.txt": "text/plain; charset=utf-8", "frames.webp": "image/webp", "frames.mp4": "video/mp4"}
ASSET_CACHE = "public, max-age=604800"


def render_page(template: str, *, title: str, **values: Any) -> str:
    return _env.get_template(template).render(
        title=title, css=_asset("brand.css"), page_css=_asset("site.css"), site_js=_asset("site.js"),
        price=price_text, length=_length_text, **values)


def install_assets(app: FastAPI) -> None:
    files = {name: resources.files("release_me").joinpath("assets", name).read_bytes() for name in ASSETS}

    @app.get("/assets/{name}", include_in_schema=False)
    def asset(name: str) -> Response:
        if name not in files:
            raise HTTPException(404, "Not found")
        return Response(files[name], media_type=ASSETS[name], headers={"Cache-Control": ASSET_CACHE})
