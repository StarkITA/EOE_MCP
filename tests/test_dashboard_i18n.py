"""Interface language: dictionary files and the Impostazioni switch."""

from __future__ import annotations

import string

from dashboard import i18n, i18n_tools


def _fields(text: str) -> set[str]:
    return {f for _, f, _, _ in string.Formatter().parse(text) if f}


def test_every_string_has_a_dictionary_entry():
    used = i18n_tools.used_strings()
    assert len(used) > 300
    for lang in i18n.LANGUAGES:
        data = i18n_tools.read(lang)
        assert not used - data.keys(), f"{lang}.json lacks: {sorted(used - data.keys())[:10]}"
        assert not [k for k, v in data.items() if v.startswith("TODO:")]
        assert not data.keys() - used, f"{lang}.json has unused keys"
        for key, value in data.items():  # same placeholders, or format() would break
            assert _fields(key) == _fields(value), (lang, key, value)


def test_translate_and_fallback():
    i18n.set_language("en")
    try:
        assert i18n.t("Panoramica") == "Overview"
        assert i18n.t("{n} giorni", n=3) == "3 days"
        assert i18n.t("non nel dizionario") == "non nel dizionario"
    finally:
        i18n.set_language("it")
    assert i18n.t("Panoramica") == "Panoramica"
    i18n.set_language("xx")
    assert i18n.language() == "it"
