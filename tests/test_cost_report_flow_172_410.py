"""Cost report leggibile: fotografia, invio con una scelta per voce, resto rimandato (α.172.410)."""
import json
from datetime import date

import pytest

from tests.test_batch_overruns_172_407 import BASE, _jcl, ctx  # noqa: F401
from tests.test_role_access_matrix import as_role, env  # noqa: F401


@pytest.fixture
def flow(ctx):  # noqa: F811
    """color 1000 quotati / 1300 fatti, extra 200, una voce a metà e una consegna."""
    from app.models import JCLBillingStatus, JobDeliverable
    s = ctx["s"]
    half = _jcl(s, ctx["job"], 800, 400)
    for ln in (ctx["color"], ctx["extra"], half):
        ln.billing_status = JCLBillingStatus.not_billed
    # fuori dal mese corrente: il periodo del lotto deve comprenderla comunque
    ctx["color"].work_date = date(2025, 3, 10)
    dcp = JobDeliverable(tenant_id=1, job_id=ctx["job"].id, name="DCP", unit="pc", quantity_planned=1,
                         quantity_delivered=1, unit_price=300, total_quoted=300, total_accrued=300)
    s.add(dcp); s.commit()
    ctx.update(k_color=f"l{ctx['color'].id}", k_extra=f"l{ctx['extra'].id}", k_half=f"l{half.id}",
               k_dcp=f"d{dcp.id}", url=f"/projects/api/{ctx['project']}/cost-report")
    return ctx


def _send(c, f, items, reason="", **kw):
    rows = [dict(key=k, bill=b, lost=lo, expected=e) for k, b, lo, e in items]
    return c.post(f["url"] + "/send", data={"items": json.dumps(rows), "reason": reason, **kw})


def _by_key(d):
    return {r["key"]: r for r in d["lines"]}


def test_overview_numbers_and_groups(flow):
    d = as_role(flow, "producer").get(flow["url"]).json()
    rows = _by_key(d)
    assert (rows[flow["k_color"]]["kind"], rows[flow["k_color"]]["within"], rows[flow["k_color"]]["beyond"]) == (
        "over", 1000, 300)
    assert (rows[flow["k_extra"]]["kind"], rows[flow["k_extra"]]["beyond"]) == ("over", 200)
    assert rows[flow["k_half"]]["kind"] == "open"
    # le consegne create a mano non hanno una riga di preventivo: valgono come fuori preventivo
    assert rows[flow["k_dcp"]]["amount"] == 300
    assert d["totals"] == {"quoted": 2100, "done": 2200, "beyond": 500}
    assert d["money"]["to_send"] == 2200 and d["steps"][0]["mine"] is True
    assert d["can_send"] is True and d["batches"] == []


def test_partial_with_rest_lost_and_rest_later(flow):
    from app.models import BillingBatch, LossEntry
    prod = as_role(flow, "producer")
    items = [(flow["k_color"], 1200, 100, 1300), (flow["k_half"], 150, 0, 400)]
    assert _send(prod, flow, items).status_code == 400  # manca il motivo del perso
    r = _send(prod, flow, items, "accordo con il cliente")
    assert r.status_code == 200, r.text
    assert (r.json()["billed"], r.json()["lost"]) == (1350, 100)
    b = as_role(flow, "admin").get(f"{BASE}/{r.json()['batch_id']}").json()
    assert (b["total_proposed"], b["total_approved"], b["total_lost"]) == (1450, 1350, 100)
    assert [e["kind"] for e in b["events"]] == ["extra_lost", "submitted"]
    batch = flow["s"].get(BillingBatch, b["id"])
    assert batch.period_start <= date(2025, 3, 10) <= batch.period_end
    assert [x.amount for x in flow["s"].query(LossEntry)] == [100]
    d = prod.get(flow["url"]).json()
    assert d["left_in_open_batch"] == 250  # il resto rimandato non sparisce
    assert flow["k_half"] not in _by_key(d)
    assert (d["money"]["to_validate"], d["money"]["lost"], d["money"]["to_send"]) == (1350, 100, 750)


def test_rest_later_comes_back_after_the_invoice(flow):
    prod, adm = as_role(flow, "producer"), as_role(flow, "admin")
    b = _send(prod, flow, [(flow["k_color"], 1000, 0, 1300)]).json()["batch_id"]
    assert adm.post(f"{BASE}/{b}/approve").status_code == 200
    r = adm.post(f"{BASE}/{b}/invoice", data={"issue_date": "2026-12-31"})
    assert r.status_code == 200 and r.json()["subtotal"] == pytest.approx(1000), r.text
    row = _by_key(prod.get(flow["url"]).json())[flow["k_color"]]
    assert (row["amount"], row["within"], row["beyond"]) == (300, 0, 300)


def test_lost_only_leaves_the_rest_billable_and_can_be_undone(flow):
    prod = as_role(flow, "producer")
    r = _send(prod, flow, [(flow["k_color"], 0, 300, 1300), (flow["k_extra"], 0, 200, 200)], "regalati")
    assert r.status_code == 200 and r.json()["batch_id"] is None, r.text
    d = prod.get(flow["url"]).json()
    rows = _by_key(d)
    assert rows[flow["k_color"]]["amount"] == 1000
    assert flow["k_extra"] not in rows and d["money"]["lost"] == 500
    wo = f"/projects/api/{flow['project']}/write-offs"
    h = prod.get(wo).json()["history"][0]
    assert h["total"] == 500
    assert prod.post(f"{wo}/{h['id']}/revert").status_code == 200
    rows = _by_key(prod.get(flow["url"]).json())
    assert (rows[flow["k_color"]]["amount"], rows[flow["k_extra"]]["amount"]) == (1300, 200)


def test_refused_choices_change_nothing(flow):
    from app.models import BillingBatch, LossEntry
    prod = as_role(flow, "producer")
    c, dcp = flow["k_color"], flow["k_dcp"]
    for items, code in (([(c, 1300, 0, 1200)], 409), ([(c, 1300, 1, 1300)], 400), ([(dcp, 200, 0, 300)], 400),
                        ([(c, -5, 0, 1300)], 400), ([(c, 0, 0, 1300)], 400), ([("l99999", 1, 0, 1)], 409),
                        ([(c, float("nan"), 0, 1300)], 400), ([(c, 1, 0, 1300), (c, 1, 0, 1300)], 400)):
        assert _send(prod, flow, items, "x").status_code == code, items
    for raw in ("", "{}", "[1]", "nope", '[{"key": "l1", "bill": "x"}]'):
        assert prod.post(flow["url"] + "/send", data={"items": raw}).status_code in (400, 422), raw
    assert flow["s"].query(BillingBatch).count() == 0 and flow["s"].query(LossEntry).count() == 0


def test_same_cost_report_twice_is_refused(flow):
    prod = as_role(flow, "producer")
    items = [(flow["k_color"], 1300, 0, 1300), (flow["k_dcp"], 200, 100, 300)]
    assert _send(prod, flow, items, "sconto").status_code == 200
    assert _send(prod, flow, items, "sconto").status_code == 409


def test_one_client_per_cost_report(flow):
    from app.models import Client, JCLBillingStatus, Job
    s = flow["s"]
    other = Client(tenant_id=1, name="Altro cliente"); s.add(other); s.flush()
    j2 = Job(tenant_id=1, code="J-B", title="B", project_id=flow["project"], client_id=other.id)
    s.add(j2); s.flush()
    ln = _jcl(s, j2, 0, 90, extra=True); ln.billing_status = JCLBillingStatus.not_billed
    s.commit()
    prod = as_role(flow, "producer")
    d = prod.get(flow["url"]).json()
    assert d["mixed_clients"] is True and len(d["jobs"]) == 2
    r = _send(prod, flow, [(flow["k_color"], 1300, 0, 1300), (f"l{ln.id}", 90, 0, 90)])
    assert r.status_code == 400 and "clienti diversi" in r.json()["detail"]
    one = prod.get(f"{flow['url']}?job_id={j2.id}").json()
    assert [x["key"] for x in one["lines"]] == [f"l{ln.id}"] and one["mixed_clients"] is False


def test_who_can_see_and_send(flow):
    items = [(flow["k_color"], 1300, 0, 1300)]
    for role in ("operator", "viewer"):
        c = as_role(flow, role)
        assert c.get(flow["url"]).status_code == 403 and _send(c, flow, items).status_code == 403, role
    acc = as_role(flow, "accounting")
    assert acc.get(flow["url"]).json()["can_send"] is False
    assert _send(acc, flow, items).status_code == 403
    adm = as_role(flow, "admin")
    assert adm.get("/projects/api/99999/cost-report").status_code == 404
    assert adm.get(f"{flow['url']}?job_id=99999").status_code == 404


def test_validation_can_postpone_the_rest(flow):
    from app.models import LossEntry
    prod, adm = as_role(flow, "producer"), as_role(flow, "admin")
    b = _send(prod, flow, [(flow["k_color"], 1300, 0, 1300), (flow["k_dcp"], 300, 0, 300)]).json()["batch_id"]
    lines = {ln["kind"]: ln["id"] for ln in adm.get(f"{BASE}/{b}").json()["lines"]}
    url = f"{BASE}/{b}/lines/{lines['cost_line']}"
    assert adm.patch(url, data={"total_approved": "500", "rest": "later"}).status_code == 200
    d = adm.get(f"{BASE}/{b}").json()
    assert (d["total_proposed"], d["total_approved"], d["total_lost"]) == (800, 800, 0)
    assert flow["s"].query(LossEntry).count() == 0
    assert prod.get(flow["url"]).json()["left_in_open_batch"] == 800
    # ripensamento: l'importo rimandato rientra tutto
    assert adm.patch(url, data={"total_approved": "1300"}).status_code == 200
    d = adm.get(f"{BASE}/{b}").json()
    assert (d["total_proposed"], d["total_approved"], d["total_lost"]) == (1600, 1600, 0)
    jd = f"{BASE}/{b}/lines/{lines['deliverable']}"
    assert adm.patch(jd, data={"total_approved": "100", "rest": "later"}).status_code == 400
    assert adm.patch(url, data={"total_approved": "100", "rest": "boh"}).status_code == 400


def test_list_says_how_much_is_left_to_send(flow):
    adm = as_role(flow, "admin")
    row = next(r for r in adm.get("/cost-report/api/list").json() if r["id"] == flow["job"].id)
    assert row["to_send"] == 2200
    _send(as_role(flow, "producer"), flow, [(flow["k_color"], 1300, 0, 1300)])
    row = next(r for r in adm.get("/cost-report/api/list").json() if r["id"] == flow["job"].id)
    assert row["to_send"] == 900


def _decide(client, batch, rows, **extra):
    import json
    items = [{"line_id": i, "bill": b, "lost": x, "expected": e} for i, b, x, e in rows]
    return client.post(f"{BASE}/{batch}/approve", data={"decisions": json.dumps(items), **extra})


def test_validation_applies_every_choice_at_once(flow):
    from app.models import LossEntry
    prod, adm = as_role(flow, "producer"), as_role(flow, "admin")
    b = _send(prod, flow, [(flow["k_color"], 1300, 0, 1300), (flow["k_extra"], 200, 0, 200),
                           (flow["k_dcp"], 300, 0, 300)]).json()["batch_id"]
    ids = {}
    for ln in adm.get(f"{BASE}/{b}").json()["lines"]:
        ids[ln["total_proposed"]] = ln["id"]
        assert ln["within"] == {1300: 1000, 200: 0, 300: 0}[ln["total_proposed"]]
    color, extra, dcp = ids[1300], ids[200], ids[300]
    # importi cambiati, voce non del cost report, perso e rimandato insieme, consegna divisa, tutto rimandato
    for rows, code in (([(color, 1000, 300, 1200)], 409), ([(999999, 1, 0, 1)], 409),
                       ([(color, 1000, 100, 1300)], 400), ([(dcp, 100, 0, 300)], 400),
                       ([(color, 0, 0, 1300), (extra, 0, 0, 200), (dcp, 0, 0, 300)], 400),
                       ([(color, 900, 400, 1300), (extra, 5000, 0, 200)], 400)):
        assert _decide(adm, b, rows).status_code == code, rows
        d = adm.get(f"{BASE}/{b}").json()
        assert (d["status"], d["total_approved"], len(d["lines"])) == ("draft", 1800, 3)
    assert _decide(prod, b, [(color, 1000, 300, 1300)]).status_code == 403

    r = _decide(adm, b, [(color, 1000, 0, 1300), (extra, 0, 0, 200), (dcp, 250, 50, 300)],
                loss_reason="client_complaint", notes="ritardo")
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["total_approved"], r.json()["total_lost"]) == ("approved", 1250, 50)
    loss = flow["s"].query(LossEntry).one()
    assert (loss.amount, loss.reason.value, loss.notes) == (50, "client_complaint", "ritardo")
    # l'extra rimandato torna subito da inviare
    assert _by_key(prod.get(flow["url"]).json())[flow["k_extra"]]["amount"] == 200


def test_project_access_is_required(flow, monkeypatch):
    """Senza accesso al progetto non si legge né si invia; l'amministrazione legge."""
    from app.routers import cost_report_flow as r
    prod, acc = as_role(flow, "producer"), as_role(flow, "accounting")
    assert acc.get(flow["url"]).status_code == 200
    with monkeypatch.context() as m:
        m.setattr(r, "user_can_access_project", lambda *a: False)
        assert acc.get(flow["url"]).status_code == 200
        m.setattr(r, "has_permission", lambda u, p: False)
        assert prod.get(flow["url"]).status_code == 404
        assert _send(prod, flow, [(flow["k_color"], 1300, 0, 1300)]).status_code == 404
    assert _send(prod, flow, [(flow["k_color"], 1300, 0, 1300)]).status_code == 200
