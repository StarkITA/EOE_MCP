"""Interface language (Italian or English), chosen in Impostazioni.

Every interface string has an entry in a dictionary file per language,
``dashboard/locales/<lang>.json``. The key is the Italian source text written
in the templates (``{{ _("Panoramica") }}``) and in Python (``t("Panoramica")``);
the value is the text shown in that language, so ``it.json`` can reword the
Italian too without touching the code. Placeholders use str.format:
``t("{n} oggetti", n=3)``. A key missing from a dictionary falls back to the
key itself; ``scripts/i18n_extract.py`` lists/adds missing keys and a test
checks that both files cover every string used.

The language of the current request is kept in a context variable, set by the
app's middleware for each request and copied into the worker threads anyio
uses, so Python code building messages calls ``t()`` too.
"""

from __future__ import annotations

import contextvars
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

LANGUAGES = {"it": "Italiano", "en": "English"}
DEFAULT = "it"
LOCALES = Path(__file__).parent / "locales"

_lang: contextvars.ContextVar[str] = contextvars.ContextVar("lang", default=DEFAULT)


@lru_cache(maxsize=None)
def dictionary(lang: str) -> dict[str, str]:
    path = LOCALES / f"{lang}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def N_(text: str) -> str:
    """Mark a string for the dictionaries without translating it yet (module
    constants are built before any language is chosen; translate them where
    they are shown, with ``t(value)`` or ``_(value)``)."""
    return text


def set_language(lang: str) -> None:
    _lang.set(lang if lang in LANGUAGES else DEFAULT)


def language() -> str:
    return _lang.get()


def t(text: str, **kw: Any) -> str:
    """Translate a source string (Italian) to the current language."""
    text = dictionary(_lang.get()).get(text) or text
    return text.format(**kw) if kw else text


def load(db) -> str:
    row = db.one("SELECT value FROM app_settings WHERE key = 'language'")
    return row["value"] if row and row["value"] in LANGUAGES else DEFAULT


def save(db, lang: str) -> None:
    with db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO app_settings(key, value) VALUES ('language', ?)",
                     (lang if lang in LANGUAGES else DEFAULT,))
