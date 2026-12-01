"""α.172.349 — Renderer Markdown del pannello Claqo AI (app/static/js/md_render.js):
struttura (titoli, elenchi annidati, tabelle, citazioni, codice) e sicurezza
(HTML escapato, link solo interni o http/https)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "md_render.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="node non installato")


def render(md: str) -> str:
    code = f"const m=require({json.dumps(str(JS))});process.stdout.write(m.render({json.dumps(md)}))"
    return subprocess.run([NODE, "-e", code], capture_output=True, text=True, encoding="utf-8", check=True).stdout


def test_blocks():
    out = render("## Titolo\n\nTesto **forte** e *corsivo*.\n\n- uno\n  - due\n- tre\n\n1. a\n2. b")
    assert "<h4>Titolo</h4>" in out
    assert "<strong>forte</strong>" in out and "<em>corsivo</em>" in out
    assert "<ul><li>uno<ul><li>due</li></ul></li><li>tre</li></ul>" in out
    assert "<ol><li>a</li><li>b</li></ol>" in out


def test_table_and_quote_and_code():
    out = render("| Job | Ore |\n|---|---:|\n| COLOR | 40 |\n\n> nota\n\n```\n<b>x</b>\n```")
    assert '<div class="md-table"><table>' in out and '<td style="text-align:right">40</td>' in out
    assert "<blockquote><p>nota</p></blockquote>" in out
    assert "<pre><code>&lt;b&gt;x&lt;/b&gt;</code></pre>" in out


def test_safety():
    out = render('<script>alert(1)</script> [a](javascript:alert(1)) [b](/projects/3) [c](https://x.it) '
                 '[d](//evil.com) <img src=x onerror=alert(1)>')
    assert "<script>" not in out and "<img" not in out
    assert "javascript:" not in out.replace("[a](javascript:alert(1))", "")
    assert '<a href="/projects/3">b</a>' in out
    assert 'href="https://x.it" target="_blank" rel="noopener noreferrer"' in out
    assert 'href="//evil.com"' not in out


def test_placeholder_injection():
    # i segnaposto interni (\u0001N\u0001) dentro un URL nudo non devono rompere l'attributo href
    out = render("https://x.it/\u00010\u0001 [a](/y) `c` https://z.it/\u00000\u0000")
    assert out.count('href="') == 3
    assert "\u0001" not in out and "\u0000" not in out
    assert '<a href="https://x.it/0"' in out and '<a href="/y">a</a>' in out


def test_snake_case_untouched():
    assert "<em>" not in render("campo project_id e file_name_v2")
