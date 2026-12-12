"""Build the inline SVG sprite (app/templates/_icons.html) from Lucide static icons.

Usage: python scripts/build_icons.py /path/to/node_modules/lucide-static/icons
Only the icons listed below are included, so the page stays small.
"""

import re
import sys
from pathlib import Path

ICONS = [
    "check",
    "minus",
    "undo-2",
    "ellipsis",
    "plus",
    "chevron-left",
    "chevron-right",
    "pause",
    "target",
    "calendar",
    "chart-line",
    "sun",
    "moon",
    "monitor",
    "trash-2",
    "pencil",
    "flag",
    "users",
    "trophy",
    "award",
    "x",
    "circle-alert",
    "download",
    "house",
    "list-checks",
    "book-open",
    "settings",
    "triangle-alert",
    "refresh-cw",
    "circle-check",
    "circle",
    "lock",
    "archive",
]
src = Path(sys.argv[1])
out = [
    '<svg xmlns="http://www.w3.org/2000/svg" class="sprite" aria-hidden="true" focusable="false">'
]
for name in ICONS:
    svg = (src / f"{name}.svg").read_text()
    inner = re.search(r"<svg[^>]*>(.*)</svg>", svg, re.S).group(1).strip()
    inner = re.sub(r"\s+", " ", inner)
    out.append(
        f'<symbol id="i-{name}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">{inner}</symbol>'
    )
out.append("</svg>")
Path(__file__).resolve().parent.parent.joinpath("app/templates/_icons.html").write_text(
    "\n".join(out) + "\n"
)
