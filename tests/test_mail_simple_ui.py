"""EMAIL SIMPLE fase 2 — vista Semplice di /mail (template, JS, i18n, preferenza)."""
import pathlib
import re

from tests.test_mail_triage import client, env  # noqa: F401  (fixture)

HTML = pathlib.Path("app/templates/pages/mail.html").read_text(encoding="utf-8")
JS = pathlib.Path("app/static/js/mail_simple.js").read_text(encoding="utf-8")
MAIL_JS = pathlib.Path("app/static/js/mail.js").read_text(encoding="utf-8")
I18N = pathlib.Path("app/static/js/i18n.js").read_text(encoding="utf-8")
# una voce per riga; il corpo può contenere segnaposto {n}, quindi niente [^}]
_ENTRY = re.compile(r"^\s*'([\w.]+)'\s*:\s*\{(.*)\},?\s*$", re.MULTILINE)


def _i18n():
    out = {}
    for key, body in _ENTRY.findall(I18N):
        out[key] = set(re.findall(r"\b(it|en|fr|de|es)\s*:", body))
    return out


def test_template_ha_interruttore_e_pannello():
    assert 'data-ms-mode="simple"' in HTML and 'data-ms-mode="full"' in HTML
    assert 'id="mail-simple"' in HTML and 'id="ms-head"' in HTML and 'id="ms-body"' in HTML
    assert 'id="ms-index"' in HTML
    assert "mail_simple.js" in HTML
    assert HTML.index("mail.js?") < HTML.index("mail_simple.js?")


def test_mail_js_avvia_la_vista():
    assert "mfMsInit(_mailPrefs)" in MAIL_JS
    assert "view_mode !== 'simple'" in MAIL_JS
    assert MAIL_JS.count("mfMsIsActive()") >= 2   # niente ricarica lista in vista Semplice


def test_chiavi_i18n_in_5_lingue():
    # ogni letterale 'ms.xxx' nel JS (mfT, t, plural, ternari) + data-i18n del template
    # ('ms.st.' / 'ms.pr.' sono prefissi: chiavi complete aggiunte sotto)
    keys = {k for k in re.findall(r"'(ms\.[\w.]+)'", JS) if not k.endswith(".")}
    keys |= set(re.findall(r'data-i18n="(ms\.[\w.]+)"', HTML))
    # chiavi costruite a runtime
    keys |= {f"ms.st.{s}" for s in ("sollecito", "da_rispondere", "info")}
    keys |= {f"ms.pr.{p}" for p in ("urgente", "alta", "bassa")}
    table = _i18n()
    assert len(keys) > 30
    for k in sorted(keys):
        assert k in table, f"chiave mancante: {k}"
        assert table[k] == {"it", "en", "fr", "de", "es"}, f"{k}: {table[k]}"


def test_testo_esterno_sempre_escapato():
    """Titoli, riassunti, richieste, mittenti arrivano dalle email/AI: mai concatenati grezzi."""
    for raw in ("+ it.title", "+ it.summary", "+ it.participants", "+ it.last_from",
                "+ g.label", "+ g.client", "+ r +", "+ people"):
        assert raw not in JS, raw
    for field in ("it.title", "it.summary", "g.label", "people", "label"):
        assert f"esc({field})" in JS, field


def test_pref_view_mode(client):
    assert client.get("/mail/api/prefs").json()["prefs"]["view_mode"] == "full"
    client.post("/mail/api/prefs", data={"view_mode": "bogus"})
    assert client.get("/mail/api/prefs").json()["prefs"]["view_mode"] == "full"
    client.post("/mail/api/prefs", data={"view_mode": "simple"})
    assert client.get("/mail/api/prefs").json()["prefs"]["view_mode"] == "simple"
    # passare alla vista Semplice attiva l'analisi automatica
    assert client.get("/mail/api/triage/prefs").json()["prefs"]["triage_enabled"] is True


def test_pagina_mail_risponde(client):
    r = client.get("/mail")
    assert r.status_code == 200 and "mail_simple.js" in r.text
