"""Programma AI, fase 0 — permessi e tenant delle capability AI (v3.5.0-alpha.172.329).

Copre: ogni capability registrata e ogni strumento offerto al modello ha i
suoi permessi; utente senza permessi non vede lo strumento, non lo esegue
nel loop, non applica l'azione; contesto senza importi/prezzi per chi non ha
i permessi e senza dati di altri tenant; `propose_price_item` collegato al
gestore giusto.
"""
import json
from datetime import date

from app.context import reset_tenant_id, set_tenant_id
from app.models import Role
from app.models import models as m
from app.services import ai_permissions as ap
from app.services.auth import hash_password


def _user(db, email, perms, tid=1):
    if not db.get(m.Tenant, tid):
        db.add(m.Tenant(id=tid, name=f"T{tid}", slug=f"t{tid}", default_currency="EUR")); db.flush()
    r = Role(tenant_id=tid, code="r_" + email.split("@")[0], name=email, permissions=perms,
             is_system=True, is_active=True)
    db.add(r); db.flush()
    u = m.User(tenant_id=tid, email=email, full_name=email, hashed_password=hash_password("Segreta-123!"),
               role=m.UserRole.staff, role_id=r.id, is_active=True)
    db.add(u); db.flush()
    return u


def test_every_capability_and_tool_is_mapped():
    from app.services.ai_assistant import _ACTION_HANDLERS
    from app.services.ai_tools import to_anthropic_tools
    missing = sorted(set(_ACTION_HANDLERS) - set(ap.CAPABILITY_PERMISSIONS))
    assert not missing, f"Capability senza permessi: {missing}"
    tools = sorted({t["name"] for t in to_anthropic_tools()} - set(ap.CAPABILITY_PERMISSIONS))
    assert not tools, f"Strumenti senza permessi: {tools}"


def test_price_item_capability_points_to_real_handler():
    from app.services.ai_assistant import _ACTION_HANDLERS
    assert _ACTION_HANDLERS["propose_price_item"].__name__ == "_h_propose_price_item"


def test_allowed_and_filter_tools(db):
    ro = _user(db, "ro@x.it", ["view_planning"])
    fin = _user(db, "fin@x.it", ["view_planning", "view_finance"])
    assert ap.allowed(ro, "find_free_slots") and not ap.allowed(ro, "query_project_finance")
    assert ap.allowed(fin, "query_project_finance")
    assert not ap.allowed(ro, "inventata") and not ap.allowed(None, "web_search")
    assert ap.allowed(ro, "web_search")
    from app.services.ai_tools import to_anthropic_tools
    names = {t["name"] for t in ap.filter_tools(ro, to_anthropic_tools())}
    assert "find_free_slots" in names
    assert not names & {"query_project_finance", "propose_delete_booking", "update_setting", "propose_supplier"}


def test_apply_action_denied_without_permission(db):
    from app.services.ai_assistant import apply_action
    ro = _user(db, "ro@x.it", ["view_planning"])
    act = m.AIAction(user_id=ro.id, action_type="propose_delete_booking", payload=json.dumps({"booking_id": 1}),
                     status="proposed")
    db.add(act); db.flush()
    res = apply_action(db, act)
    assert res["ok"] is False and "Permesso negato" in res["error"] and "edit_planning_all" in res["error"]


class _FakeProvider:
    def __init__(self, tool_name, tool_input):
        self.calls = []
        self._turns = [(tool_name, tool_input), None]

    def supports_tools(self):
        return True

    def chat_with_tools(self, messages, system, tools, **kw):
        from app.services.ai_provider import ToolUse, ToolUseResponse
        self.calls.append([t["name"] for t in tools])
        nxt = self._turns.pop(0)
        if nxt is None:
            return ToolUseResponse(text="ok", raw_assistant_message={"role": "assistant", "content": "ok"})
        tu = ToolUse(id="tu1", name=nxt[0], input=nxt[1])
        return ToolUseResponse(text="", tool_uses=[tu], stop_reason="tool_use", raw_assistant_message={
            "role": "assistant", "content": [{"type": "tool_use", "id": "tu1", "name": nxt[0], "input": nxt[1]}]})


def test_loop_blocks_unpermitted_tools(db):
    from app.services.ai_loop import advance_loop
    ro = _user(db, "ro@x.it", ["view_planning"])
    conv = m.AIConversation(user_id=ro.id); db.add(conv); db.flush()
    prov = _FakeProvider("query_project_finance", {"project_id": 1})
    out = advance_loop(db, conv, prov, "sys", user_message="quanto abbiamo incassato?")
    assert "query_project_finance" not in prov.calls[0]
    assert out["done"] is True
    last_user = out["messages"][-2]
    assert last_user["content"][0]["is_error"] is True and "Permesso negato" in last_user["content"][0]["content"]
    # mutazione non permessa: nessuna AIAction proposta
    conv2 = m.AIConversation(user_id=ro.id); db.add(conv2); db.flush()
    out2 = advance_loop(db, conv2, _FakeProvider("propose_delete_booking", {"booking_id": 1}), "sys",
                        user_message="cancella")
    assert out2.get("pending") is not True
    assert db.query(m.AIAction).count() == 0


def _quote(db, tid, code):
    c = m.Client(tenant_id=tid, name="Cli" + code); db.add(c); db.flush()
    p = m.Project(tenant_id=tid, code=code, title="Titolo " + code, client_id=c.id); db.add(p); db.flush()
    q = m.Quote(tenant_id=tid, number="Q-" + code, title="Q", issue_date=date.today(), project_id=p.id,
                client_id=c.id, status=m.QuoteStatus.draft, currency="EUR", fx_rate_to_base=1.0)
    db.add(q); db.flush()
    db.add(m.QuoteLine(quote_id=q.id, section="A", position="A.1", description="Color", quantity=2.0, unit="day",
                       unit_price=777.0, allowance=0.0, line_discount_pct=0.0, total=1554.0, hardcosts=0.0,
                       sort_order=0))
    db.flush()
    return p, q


def test_context_hides_money_and_other_tenants(db):
    from app.services.ai_context import build_context
    ro = _user(db, "ro@x.it", ["view_planning"])
    qq = _user(db, "qq@x.it", ["view_planning", "view_quotes"])
    _user(db, "z@y.it", [], tid=2)
    p, q = _quote(db, 1, "MINE")
    p2, _ = _quote(db, 2, "ALTRUI")
    tok = set_tenant_id(1)
    try:
        hidden = build_context(db, project_id=p.id, quote_id=q.id, user=ro)
        shown = build_context(db, project_id=p.id, quote_id=q.id, user=qq)
        other = build_context(db, project_id=p2.id, user=qq)
    finally:
        reset_tenant_id(tok)
    assert "€777" not in hidden and "€[riservato]" in hidden
    assert "€777" in shown
    assert "ALTRUI" not in other and "Titolo ALTRUI" not in other
