"""Quote da capitolato: tenant scope, link template/item e ricalcolo totali."""
import asyncio
import json

import pytest
from fastapi import HTTPException

from app.context import reset_tenant_id, set_tenant_id
from app.models.models import (
    Client, DeliveryItem, DeliveryTemplate, PriceCategory, PriceItem, Project,
    Quote, Tenant,
)
from app.routers import ai as ai_router
from app.routers import delivery_templates as dt_router
from app.routers import quotes as quotes_router


@pytest.fixture
def seeded(db):
    db.add_all([
        Tenant(id=1, name="T1", slug="t1"),
        Tenant(id=2, name="T2", slug="t2"),
    ])
    c1 = Client(tenant_id=1, name="Client 1")
    c2 = Client(tenant_id=2, name="Client 2")
    db.add_all([c1, c2]); db.flush()
    p1 = Project(tenant_id=1, code="P1", title="Project 1", client_id=c1.id)
    p2 = Project(tenant_id=2, code="P2", title="Project 2", client_id=c2.id)
    db.add_all([p1, p2]); db.flush()
    cat = PriceCategory(tenant_id=1, name="Deliveries")
    cat2 = PriceCategory(tenant_id=2, name="Altro tenant")
    db.add_all([cat, cat2]); db.flush()
    pi = PriceItem(
        tenant_id=1, category_id=cat.id, name="Master ProRes",
        unit="pc", price_list=100.0,
    )
    pi_other = PriceItem(
        tenant_id=2, category_id=cat2.id, name="Segreto",
        unit="pc", price_list=999.0,
    )
    db.add_all([pi, pi_other]); db.flush()
    tpl = DeliveryTemplate(tenant_id=1, code="TPL", name="Template")
    db.add(tpl); db.flush()
    item = DeliveryItem(
        tenant_id=1, delivery_template_id=tpl.id, name="Master HD",
    )
    db.add(item); db.commit()
    return {
        "tenant": 1, "client": c1, "project": p1, "other_project": p2,
        "cat": cat, "price_item": pi, "other_price_item": pi_other,
        "template": tpl, "item": item,
    }


def test_create_quote_from_deliverables_links_and_recalculates(seeded, db):
    s = seeded
    deliverables = [
        {
            "description": "Master ProRes",
            "quantity": 2,
            "unit": "pc",
            "section": "A",
            "price_item_id": s["price_item"].id,
            "delivery_item_id": s["item"].id,
        },
        {
            "description": "Voce libera",
            "quantity": 1,
            "unit": "pc",
            "section": "B",
            "unit_price": 50,
        },
        {
            "description": "Prezzo di altro tenant",
            "quantity": 1,
            "unit": "pc",
            "section": "B",
            "price_item_id": s["other_price_item"].id,
        },
    ]
    result = asyncio.run(dt_router.create_quote_from_deliverables(
        request=None,
        project_id=s["project"].id,
        title="Quote da capitolato",
        deliverables_json=json.dumps(deliverables),
        valid_until=None,
        notes=None,
        delivery_template_id=s["template"].id,
        source_document_name="cap.pdf",
        db=db,
    ))
    assert result["lines_created"] == 3

    quote = db.get(Quote, result["quote_id"])
    assert quote.tenant_id == 1
    assert quote.generated_from_deliverables is True
    assert quote.source_document_name == "cap.pdf"
    assert quote.subtotal_gross == 250.0
    assert quote.total_after_discount == 250.0
    assert quote.total_with_vat == 305.0

    lines = sorted(quote.lines, key=lambda x: x.sort_order or 0)
    first = lines[0]
    assert first.price_item_id == s["price_item"].id
    assert first.unit_price == 100.0
    assert first.total == 200.0
    assert first.delivery_template_id == s["template"].id
    assert first.delivery_item_id == s["item"].id

    # FK cross-tenant non deve essere persistita
    cross = [l for l in lines if l.description == "Prezzo di altro tenant"][0]
    assert cross.price_item_id is None
    assert cross.unit_price == 0.0


def test_create_quote_rejects_project_of_other_tenant(seeded, db):
    with pytest.raises(HTTPException) as exc:
        asyncio.run(dt_router.create_quote_from_deliverables(
            request=None,
            project_id=seeded["other_project"].id,
            title="Cross tenant",
            deliverables_json=json.dumps([{"description": "x"}]),
            valid_until=None,
            notes=None,
            delivery_template_id=None,
            source_document_name=None,
            db=db,
        ))
    assert exc.value.status_code == 404


def test_get_quote_is_tenant_scoped(seeded, db):
    s = seeded
    result = asyncio.run(dt_router.create_quote_from_deliverables(
        request=None,
        project_id=s["project"].id,
        title="Quote tenant 1",
        deliverables_json=json.dumps([{"description": "x", "unit_price": 10}]),
        valid_until=None,
        notes=None,
        delivery_template_id=None,
        source_document_name=None,
        db=db,
    ))
    token = set_tenant_id(2)
    try:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(quotes_router.get_quote(result["quote_id"], db))
        assert exc.value.status_code == 404
    finally:
        reset_tenant_id(token)


class _JsonRequest:
    def __init__(self, payload):
        self.payload = payload

    async def json(self):
        return self.payload


def test_ai_quote_endpoint_tenant_links_and_safe_casts(seeded, db):
    s = seeded
    payload = {
        "project_id": s["project"].id,
        "number": "Q-AI-TEST",
        "issue_date": "2026-10-24",
        "title": "AI quote",
        "delivery_template_id": s["template"].id,
        "deliverables": [{
            "description": "Master AI",
            "quantity": "2",
            "unit": "pc",
            "section": "A",
            "matched_price_item_id": s["price_item"].id,
            "delivery_item_id": s["item"].id,
        }, {
            "description": "Cross tenant",
            "quantity": "1",
            "matched_price_item_id": s["other_price_item"].id,
        }],
    }
    result = asyncio.run(ai_router.create_quote_from_deliverables(
        _JsonRequest(payload), db,
    ))
    quote = db.get(Quote, result["quote_id"])
    assert quote.tenant_id == 1
    assert quote.subtotal_gross == 200.0
    lines = sorted(quote.lines, key=lambda x: x.sort_order or 0)
    assert lines[0].delivery_template_id == s["template"].id
    assert lines[0].delivery_item_id == s["item"].id
    assert lines[0].quantity == 2.0
    assert lines[0].unit_price == 100.0
    assert lines[1].price_item_id is None
    assert lines[1].unit_price == 0.0
