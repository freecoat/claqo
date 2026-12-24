"""α.172.396 — il SAL rileggeva orario aziendale e festività per ogni booking
(15.000 query, server fermo per tutti). Qui: una lettura per blocco, e nessun
valore vecchio una volta usciti dal blocco."""
from datetime import date, time
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.models.models import Base, Tenant, WorkingHoursPolicy
from app.services.cost_line_sync import _default_policy, cached_default_policy
from app.services.working_hours import get_holidays


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    for tid in (1, 2):
        s.add(Tenant(id=tid, name=f"T{tid}", slug=f"t{tid}", is_active=True))
        s.flush()
        s.add(WorkingHoursPolicy(tenant_id=tid, name=f"P{tid}", is_default=True,
                                 morning_start=time(9), morning_end=time(13)))
    s.commit()
    s.queries = []
    event.listen(engine, "before_cursor_execute", lambda *a: s.queries.append(a[2]))
    yield s
    s.close()


def test_default_policy_read_once_per_tenant(db):
    with cached_default_policy(db):
        names = {_default_policy(db, t).name for _ in range(50) for t in (1, 2)}
    assert names == {"P1", "P2"}
    assert len(db.queries) == 2


def test_cache_ends_with_the_block(db):
    with cached_default_policy(db):
        assert _default_policy(db, 1).name == "P1"
    db.query(WorkingHoursPolicy).filter_by(tenant_id=1).update({"is_default": False})
    assert _default_policy(db, 1) is None


def test_cache_ends_also_on_error(db):
    with pytest.raises(ValueError):
        with cached_default_policy(db):
            raise ValueError
    assert "default_policies" not in db.info


def test_holidays_result_is_a_private_copy():
    italy = SimpleNamespace(holidays_country="it")
    first = get_holidays(italy, 2026, 2026)
    assert date(2026, 12, 25) in first
    first.clear()
    assert date(2026, 12, 25) in get_holidays(italy, 2026, 2026)
    assert get_holidays(SimpleNamespace(holidays_country=None), 2026, 2026) == set()
    assert get_holidays(SimpleNamespace(holidays_country="ZZZ"), 2026, 2026) == set()
