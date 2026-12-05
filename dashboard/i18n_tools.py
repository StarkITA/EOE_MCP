"""Keep the dictionary files in step with the code.

``python -m dashboard.i18n_tools`` collects every string literal passed to
``_()`` in the templates and to ``t()``/``N_()`` in the dashboard's Python
code, then adds the missing keys to ``locales/*.json`` (Italian: the key
itself; other languages: the key prefixed with ``TODO:`` so it is easy to
find and translate) and removes keys no longer used. ``--check`` only reports
and exits 1 when something is missing (the test suite runs the same check).
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from jinja2.ext import extract_from_ast

from dashboard.i18n import LANGUAGES, LOCALES

HERE = Path(__file__).parent
PY_FUNCS = {"t", "N_"}


def template_strings() -> set[str]:
    env = Environment(loader=FileSystemLoader(HERE / "templates"))
    out: set[str] = set()
    for name in env.list_templates(extensions=["html"]):
        src = env.loader.get_source(env, name)[0]
        for _line, _func, msg in extract_from_ast(env.parse(src), gettext_functions=("_",)):
            msg = msg[0] if isinstance(msg, tuple) else msg
            if msg:
                out.add(msg)
    return out


def python_strings() -> set[str]:
    out: set[str] = set()
    for path in sorted(HERE.glob("*.py")):
        if path.name in ("i18n.py", "i18n_tools.py"):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id in PY_FUNCS and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                out.add(node.args[0].value)
    return out


def used_strings() -> set[str]:
    return template_strings() | python_strings()


def read(lang: str) -> dict[str, str]:
    path = LOCALES / f"{lang}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def write(lang: str, data: dict[str, str]) -> None:
    LOCALES.mkdir(exist_ok=True)
    text = json.dumps(dict(sorted(data.items(), key=lambda kv: kv[0].lower())),
                      ensure_ascii=False, indent=2)
    (LOCALES / f"{lang}.json").write_text(text + "\n", encoding="utf-8")


def main(argv: list[str]) -> int:
    check = "--check" in argv
    used = used_strings()
    bad = False
    for lang in LANGUAGES:
        data = read(lang)
        missing = sorted(used - data.keys())
        unused = sorted(data.keys() - used)
        todo = [k for k, v in data.items() if v.startswith("TODO:")]
        print(f"{lang}: {len(data)} keys, {len(missing)} missing, {len(todo)} to translate, "
              f"{len(unused)} unused")
        for k in missing:
            print(f"  + {k}")
        for k in unused:
            print(f"  - unused: {k}")
        bad |= bool(missing or todo)
        if not check and (missing or unused):
            for k in missing:
                data[k] = k if lang == "it" else f"TODO: {k}"
            for k in unused:
                del data[k]
            write(lang, data)
    return 1 if check and bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
