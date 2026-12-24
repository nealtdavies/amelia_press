"""Icons used by the site.

Source: lucide-static 1.94.0 (https://www.npmjs.com/package/lucide-static), ISC licence,
copyright (c) Lucide Contributors. Each value is the inner markup of the icon's 24x24
SVG (stroke 2, round caps and joins, no fill), copied unmodified from the package.
All values are constants; nothing here is built from user input.
"""

from __future__ import annotations

ICONS: dict[str, str] = {
    "chevron-left": '<path d="m15 18-6-6 6-6"/>',
    "chevron-right": '<path d="m9 18 6-6-6-6"/>',
    "check": '<path d="M20 6 9 17l-5-5"/>',
    "x": '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    "play": '<path d="M5 5a2 2 0 0 1 3.008-1.728l11.997 6.998a2 2 0 0 1 .003 3.458l-12 7A2 2 0 0 1 5 19z"/>',
    "pause": '<rect x="14" y="3" width="5" height="18" rx="1"/><rect x="5" y="3" width="5" height="18" rx="1"/>',
}


def svg(name: str, size: int = 16) -> str:
    """Inline SVG for an icon, sized in px, coloured by the surrounding text colour."""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        'viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        f"{ICONS[name]}</svg>"
    )
