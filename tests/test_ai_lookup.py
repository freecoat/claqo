"""α.172.333 — Strumenti di ricerca dell'assistente e prompt stabile."""
from types import SimpleNamespace as NS

import pytest

from app.models.models import (
    Client, Job, JobStatus, PriceCategory, PriceItem, Project, Quote, Resource,
)
from app.services import ai_lookup as L


@pytest.fixture
def data(db):
    cat = PriceCategory(name="Color", tenant_id=1)
    db.add(cat)
    db.flush()
    db.add_all([
        PriceItem(name="Color grading HDR Dolby Vision", unit="day", price_list=2200, category_id=cat.id,
                  keywords=["grading", "hdr"], tenant_id=1, is_active=True),
        PriceItem(name="Online conform", unit="day", price_list=1000, keywords=["conforming"], category_id=cat.id,
                  tenant_id=1, is_active=True),
        PriceItem(name="Vecchia voce HDR", unit="day", price_list=1, category_id=cat.id, tenant_id=1, is_active=False),
        PriceItem(name="Color HDR altra azienda", unit="day", price_list=5, category_id=cat.id, tenant_id=2, is_active=True),
    ])
    c = Client(name="Wildside srl", tenant_id=1)
    c2 = Client(name="Wildside srl", tenant_id=2)
    db.add_all([c, c2])
    db.flush()
    p = Project(code="FUME26", title="Fuori Menù", client_id=c.id, tenant_id=1)
    p2 = Project(code="OLD20", title="Archivio", client_id=c.id, tenant_id=1)
    db.add_all([p, p2])
    db.flush()
    db.add(Job(code="FUME26-J1", title="Post", project_id=p.id, client_id=c.id, status=JobStatus.approved, tenant_id=1))
    db.add_all([Resource(name="Claudio", role="Color", type="person_internal", tenant_id=1, is_active=True),
                Resource(name="Sala Color 1", role="Color", type="studio", tenant_id=1, is_active=True),
                Resource(name="Ex", role="Color", type="person_internal", tenant_id=1, is_active=False)])
    db.flush()
    return NS(project=p, client=c)


def _admin():
    return NS(role_obj=NS(permissions=["*"]), extra_permissions=[], is_superuser=True)


def test_pricelist_search_active_tenant_and_prices(db, data, monkeypatch):
    monkeypatch.setattr(L, "_flags", lambda u: (True, True))
    r = L.search_pricelist(db, {"query": "hdr"})
    assert [i["name"] for i in r["items"]] == ["Color grading HDR Dolby Vision"]
    assert r["items"][0]["price_list"] == 2200
    monkeypatch.setattr(L, "_flags", lambda u: (False, False))
    assert L.search_pricelist(db, {"query": "hdr"})["items"][0]["price_list"] == L.HIDDEN


def test_pricelist_partial_match_and_accents(db, data, monkeypatch):
    monkeypatch.setattr(L, "_flags", lambda u: (True, True))
    r = L.search_pricelist(db, {"query": "conforming 4k"})
    assert r["partial_match"] is True and r["items"][0]["name"] == "Online conform"


def test_projects_in_lavorazione_and_clients(db, data):
    r = L.search_projects(db, {"status": "in_lavorazione"})
    assert [p["code"] for p in r["projects"]] == ["FUME26"]
    assert r["projects"][0]["client"] == "Wildside srl"
    r = L.search_projects(db, {"query": "fuori menu"})        # senza accento
    assert r["projects"][0]["code"] == "FUME26"
    c = L.search_clients(db, {"query": "wildside"})
    assert c["total_matches"] == 1 and set(c["clients"][0]["project_codes"]) == {"FUME26", "OLD20"}


def test_resources_and_jobs(db, data):
    r = L.list_resources(db, {"role": "color", "type": "person"})
    assert [x["name"] for x in r["resources"]] == ["Claudio"]
    j = L.list_jobs(db, {"query": "FUME26"})
    assert j["jobs"][0]["code"] == "FUME26-J1" and j["jobs"][0]["lavorazioni"] == []


def test_planning_overview_runs_empty(db, data):
    r = L.planning_overview(db, {"days": 7})
    assert r["days"] == 7 and "overview" in r


def test_tools_registered_with_permissions():
    from app.services import ai_assistant  # noqa: F401 — registra gli handler
    from app.services.ai_assistant import _ACTION_HANDLERS
    from app.services.ai_permissions import CAPABILITY_PERMISSIONS
    from app.services.ai_tools import get_tool, is_readonly
    for name in L.LOOKUP_TOOL_NAMES:
        assert name in _ACTION_HANDLERS and is_readonly(name) and get_tool(name)
        assert CAPABILITY_PERMISSIONS[name], name


def test_system_prompt_stable_and_page_context_in_message(db, data):
    from app.services.ai_assistant import build_system_prompt, with_page_context
    from app.services.ai_context import build_page_context
    s1 = build_system_prompt(db, use_tools=True, project_id=data.project.id, page="/projects")
    s2 = build_system_prompt(db, use_tools=True, page="/planning")
    assert s1 == s2                       # non dipende dalla pagina
    assert "Claqo" in s1 and "VOCI LISTINO ATTIVE" not in s1 and "FUME26" not in s1
    assert len(s1) < 25000
    ctx = build_page_context(db, project_id=data.project.id, page="/projects/1")
    assert "FUME26" in ctx and "search_projects" in ctx
    msg = with_page_context("ciao", ctx)
    assert msg[0]["text"].startswith("<contesto_pagina>") and msg[1] == {"type": "text", "text": "ciao"}
    assert with_page_context("ciao", "") == "ciao"
