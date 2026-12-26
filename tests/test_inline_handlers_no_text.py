"""Nessun testo libero dentro il JavaScript degli attributi on*.

L'escape HTML non basta: il browser riconverte &#39; in apice prima di eseguire
il codice, quindi un apostrofo in un nome esce dalla stringa. Il testo passa da
un attributo data-* e si legge con this.dataset.
"""
import re
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent.parent / "app" / "templates"
QUOTED = re.compile(r"""\son\w+="[^"]*'[^"']*\{\{[^}]*\}\}[^"']*'[^"]*\"""")


def test_no_quoted_template_text_in_inline_handlers():
    bad = [f"{p.name}:{i}" for p in TEMPLATES.rglob("*.html")
           for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if QUOTED.search(line)]
    assert not bad, bad


def test_the_check_recognises_the_mistake():
    assert QUOTED.search("""<b onclick="f({{ t.id }}, '{{ t.code|e }}')">""")
    assert not QUOTED.search("""<b data-code="{{ t.code }}" onclick="f({{ t.id }}, this.dataset.code)">""")
