"""Interface language: English by default, Russian catalog in hf/locales/ru.po.

Messages in the code are English; `_("text {x}").format(x=...)` marks them for translation.
The catalog is a standard gettext .po file read directly (no compile step).
`python3 -m hf.i18n` lists strings missing from the catalogs, `--update` appends them.
"""

import ast
import sys
from pathlib import Path

LOCALES = Path(__file__).resolve().parent / "locales"
LANGS = ("en", "ru")

_catalog: dict[str, str] = {}
_lang = "en"


def _unquote(s: str) -> str:
    return ast.literal_eval(s)


def load_po(path: Path) -> dict[str, str]:
    """Minimal .po reader: msgid/msgstr with continuation lines; skips fuzzy and empty entries."""
    out: dict[str, str] = {}
    msgid = msgstr = None
    cur = None
    fuzzy = False

    def flush():
        if msgid and msgstr and not fuzzy:
            out[msgid] = msgstr

    for raw in path.read_text(encoding="utf-8").splitlines() + [""]:
        line = raw.strip()
        if not line:
            flush()
            msgid = msgstr = cur = None
            fuzzy = False
        elif line.startswith("#,") and "fuzzy" in line:
            fuzzy = True
        elif line.startswith("#"):
            continue
        elif line.startswith("msgid "):
            msgid, cur = _unquote(line[6:]), "id"
        elif line.startswith("msgstr "):
            msgstr, cur = _unquote(line[7:]), "str"
        elif line.startswith('"'):
            if cur == "id":
                msgid += _unquote(line)
            elif cur == "str":
                msgstr += _unquote(line)
    return out


def setup(lang: str) -> None:
    global _catalog, _lang
    _lang = lang if lang in LANGS else "en"
    po = LOCALES / f"{_lang}.po"
    _catalog = load_po(po) if _lang != "en" and po.exists() else {}


def lang() -> str:
    return _lang


def _(msg: str) -> str:
    return _catalog.get(msg, msg)


def N_(msg: str) -> str:
    """Mark a string for the catalog without translating it now (translate later with _())."""
    return msg


# ----------------------------------------------------------------------------- catalog maintenance

def extract(paths: list[Path]) -> dict[str, list[str]]:
    """All string literals passed to _() in the given files -> places where they are used."""
    found: dict[str, list[str]] = {}
    for p in paths:
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("_", "N_")
                    and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                found.setdefault(node.args[0].value, []).append(f"{p.name}:{node.lineno}")
    return found


def sources() -> list[Path]:
    root = Path(__file__).resolve().parent
    return [root.parent / "hoverflash.py", *sorted(root.glob("*.py"))]


def _po_quote(s: str) -> str:
    lines = s.split("\n")
    parts = [l + "\n" for l in lines[:-1]] + ([lines[-1]] if lines[-1] else [])
    q = lambda x: '"' + x.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t") + '"'
    if len(parts) <= 1:
        return q(s)
    return '""\n' + "\n".join(q(p) for p in parts)


def main(argv: list[str]) -> int:
    found = extract(sources())
    rc = 0
    for lang_ in LANGS[1:]:
        po = LOCALES / f"{lang_}.po"
        have = load_po(po) if po.exists() else {}
        missing = [m for m in found if m not in have]
        unused = [m for m in have if m not in found]
        print(f"{lang_}: {len(found)} strings, {len(missing)} untranslated, {len(unused)} unused")
        if "--update" in argv and missing:
            with po.open("a", encoding="utf-8") as f:
                for m in missing:
                    f.write(f"\n#: {' '.join(found[m])}\n#, fuzzy\nmsgid {_po_quote(m)}\nmsgstr \"\"\n")
            print(f"  appended {len(missing)} entries to {po} (marked fuzzy: translate and remove the flag)")
        elif missing:
            for m in missing[:20]:
                print(f"  missing: {m!r} ({found[m][0]})")
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
