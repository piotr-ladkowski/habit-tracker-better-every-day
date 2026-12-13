"""Habit icons: curated Lucide presets, preset emoji, or a custom emoji.

Stored as one short string so the column stays simple:

* ``""``            no icon (a neutral dot is shown)
* ``"l:<name>"``    a Lucide icon from ``PRESET_ICONS`` (drawn from the inline SVG sprite)
* ``"e:<emoji>"``   any emoji (preset or typed by the person)

Only names in ``PRESET_ICONS`` are accepted, so a stored value can never point at an
arbitrary sprite id, and emoji are plain text that Jinja escapes like any other text.
"""

from __future__ import annotations

import unicodedata

# name -> Polish label (title/aria). Grouped for the picker; the order is the display order.
PRESET_GROUPS: dict[str, dict[str, str]] = {
    "Ciało": {
        "dumbbell": "Siłownia",
        "bike": "Rower",
        "footprints": "Spacer",
        "person-standing": "Rozciąganie",
        "activity": "Kardio",
        "heart-pulse": "Zdrowie",
        "glass-water": "Woda",
        "salad": "Zdrowe jedzenie",
        "apple": "Owoce",
        "bed": "Sen",
        "pill": "Suplementy",
        "bath": "Higiena",
    },
    "Umysł": {
        "brain": "Umysł",
        "book-open": "Czytanie",
        "notebook-pen": "Dziennik",
        "languages": "Języki",
        "graduation-cap": "Nauka",
        "lightbulb": "Pomysły",
        "timer": "Skupienie",
        "sun": "Poranek",
        "moon": "Wieczór",
        "wind": "Oddech, medytacja",
    },
    "Praca i pieniądze": {
        "briefcase": "Praca",
        "code": "Programowanie",
        "calendar-check": "Plan dnia",
        "wallet": "Wydatki",
        "piggy-bank": "Oszczędzanie",
    },
    "Pasje i relaks": {
        "music": "Muzyka",
        "guitar": "Gitara",
        "palette": "Rysowanie",
        "camera": "Zdjęcia",
        "sprout": "Rośliny",
        "trees": "Natura",
        "mountain": "Góry",
        "coffee": "Przerwa",
    },
    "Ludzie": {
        "users": "Przyjaciele",
        "heart": "Bliscy",
        "hand-heart": "Pomaganie",
        "smile": "Wdzięczność",
        "dog": "Pies",
        "baby": "Dziecko",
    },
    "Rzucam": {
        "cigarette-off": "Bez papierosów i snusa",
        "wine-off": "Bez alkoholu",
        "beer-off": "Bez piwa",
        "candy-off": "Bez słodyczy",
        "phone-off": "Bez telefonu",
        "monitor-off": "Bez ekranów",
        "ban": "Stop",
    },
    "Inne": {
        "flame": "Ogień",
        "gem": "Diament",
        "zap": "Energia",
        "shield-check": "Ochrona",
        "flag": "Cel",
        "target": "Tarcza",
    },
}
PRESET_ICONS: dict[str, str] = {k: v for g in PRESET_GROUPS.values() for k, v in g.items()}

PRESET_EMOJI = [
    "🧘",
    "🏃",
    "💪",
    "🚴",
    "📚",
    "✍️",
    "🧠",
    "💧",
    "🥗",
    "😴",
    "🌅",
    "🙏",
    "🎸",
    "🎨",
    "🌱",
    "💰",
    "🧹",
    "🐶",
    "❤️",
    "🔥",
    "💎",
    "⛏️",
    "🚭",
    "🚫",
]

MAX_EMOJI_CHARS = 16


def _is_emoji_like(text: str) -> bool:
    """Short, no letters/digits/markup: symbols, emoji and their joiners/selectors only."""
    if not text or len(text) > MAX_EMOJI_CHARS:
        return False
    has_symbol = False
    for ch in text:
        if ch in "‍️︎⃣":  # ZWJ, variation selectors, keycap
            continue
        cat = unicodedata.category(ch)
        if cat in ("So", "Sk", "Sm") and ord(ch) > 0x7F:
            has_symbol = True
            continue
        if cat == "Mn" or 0x1F3FB <= ord(ch) <= 0x1F3FF or 0xE0020 <= ord(ch) <= 0xE007F:
            continue  # combining marks, skin tones, tag sequences (flags)
        if 0x1F1E6 <= ord(ch) <= 0x1F1FF:  # regional indicators (flags)
            has_symbol = True
            continue
        return False
    return has_symbol


def normalize(choice: str, custom: str = "") -> str | None:
    """Return the value to store, ``""`` for none, or ``None`` if the input is invalid."""
    custom = (custom or "").strip()
    if custom:
        return f"e:{custom}" if _is_emoji_like(custom) else None
    choice = (choice or "").strip()
    if not choice:
        return ""
    kind, _, value = choice.partition(":")
    if kind == "l" and value in PRESET_ICONS:
        return choice
    if kind == "e" and _is_emoji_like(value):
        return choice
    return None


def parse(value: str | None) -> tuple[str, str]:
    """``("lucide", name)``, ``("emoji", text)`` or ``("", "")``. Unknown values render as none."""
    kind, _, v = (value or "").partition(":")
    if kind == "l" and v in PRESET_ICONS:
        return "lucide", v
    if kind == "e" and v:
        return "emoji", v
    return "", ""


# UI icons used by templates (not offered in the picker). The sprite builder includes both lists.
UI_ICONS = [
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
    # added with links, quit habits and the guide
    "link",
    "external-link",
    "circle-play",
    "shield-check",
    "lightbulb",
]


def sprite_names() -> list[str]:
    seen: list[str] = []
    for n in [*UI_ICONS, *PRESET_ICONS]:
        if n not in seen:
            seen.append(n)
    return seen
