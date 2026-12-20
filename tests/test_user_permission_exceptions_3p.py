"""Diritti per singolo utente: ruolo + eccezioni (α.172.381, fase 3p).

Decisione di Matteo del 20/12: il ruolo dà la base, a ogni utente si può
aggiungere o togliere qualsiasi permesso. I controlli che guardavano il
ruolo "manager" ora guardano permessi, così le eccezioni valgono ovunque.
"""
from types import SimpleNamespace

from tests.test_role_access_matrix import as_role, env  # noqa: F401  (fixture)


def _user(env, code):
    from app.models import User
    env["s"].expire_all()
    return env["s"].get(User, env["users"][code])


def _put(c, uid, extra="", revoked=None):
    data = {"extra_permissions": extra}
    if revoked is not None:
        data["revoked_permissions"] = revoked
        data["revoked_set"] = "1"
    return c.put(f"/admin/api/users/{uid}/permissions", data=data)


# ── risoluzione ────────────────────────────────────────────

def test_revoked_permission_wins_over_role():
    from app.services.rbac import has_permission, permission_sources
    role = SimpleNamespace(permissions=["view_finance", "view_quotes"], is_active=True)
    u = SimpleNamespace(role_id=1, role_obj=role, role=None, extra_permissions=["edit_quotes"],
                        revoked_permissions=["view_finance"])
    assert not has_permission(u, "view_finance")
    assert has_permission(u, "view_quotes") and has_permission(u, "edit_quotes")
    src = permission_sources(u)
    assert (src["view_finance"], src["view_quotes"], src["edit_quotes"], src["manage_roles"]) == \
        ("revoked", "role", "added", "none")


# ── API e griglia ──────────────────────────────────────────

def test_admin_revokes_and_it_applies(env):  # noqa: F811
    admin = as_role(env, "admin")
    acc = as_role(env, "accounting")
    assert acc.get("/finance/api/invoices").status_code == 200
    r = _put(admin, env["users"]["accounting"], revoked="view_invoices")
    assert r.status_code == 200, r.text
    assert r.json()["revoked_permissions"] == ["view_invoices"]
    assert acc.get("/finance/api/invoices").status_code == 403
    # rimetterla
    assert _put(admin, env["users"]["accounting"], revoked="").status_code == 200
    assert _user(env, "accounting").revoked_permissions is None


def test_revoke_only_keeps_role_keys_and_old_clients_keep_revoked(env):  # noqa: F811
    admin = as_role(env, "admin")
    uid = env["users"]["producer"]
    assert _put(admin, uid, revoked="access_all_projects,manage_roles").status_code == 200
    assert _user(env, "producer").revoked_permissions == ["access_all_projects"]
    # client vecchio: manda solo gli extra → i tolti restano
    assert _put(admin, uid, extra="view_invoices").status_code == 200
    u = _user(env, "producer")
    assert (u.extra_permissions, u.revoked_permissions) == (["view_invoices"], ["access_all_projects"])


def test_cannot_change_own_permissions_but_resave_ok(env):  # noqa: F811
    admin = as_role(env, "admin")
    uid = env["users"]["admin"]
    assert _put(admin, uid, revoked="manage_roles").status_code == 403
    assert _put(admin, uid, revoked="").status_code == 200   # salvataggio profilo invariato


def test_cannot_manage_more_powerful_user(env):  # noqa: F811
    s = env["s"]
    # il manager riceve la gestione utenti, ma l'admin ha più diritti di lui
    mgr = _user(env, "manager")
    mgr.extra_permissions = ["manage_users"]
    s.commit()
    c = as_role(env, "manager")
    assert _put(c, env["users"]["admin"], revoked="view_finance").status_code == 403
    # sul producer (diritti tutti contenuti nei suoi) può
    r = _put(c, env["users"]["producer"], revoked="access_all_projects")
    assert r.status_code == 200, r.text
    # un permesso che il ruolo non dà non si "toglie": resta senza effetto
    assert _put(c, env["users"]["producer"], revoked="access_all_projects,manage_roles").status_code == 200
    assert _user(env, "producer").revoked_permissions == ["access_all_projects"]
    # aggiungere a chi ha più diritti resta possibile (vale la regola: solo ciò che hai)
    assert _put(c, env["users"]["admin"], revoked=None).status_code == 200


# ── controlli prima cablati sul ruolo ──────────────────────

def test_billing_rights_follow_permissions(env):  # noqa: F811
    from app.services.rbac import has_permission
    assert has_permission(_user(env, "accounting"), "emit_invoices")
    # α.172.385: approvare un lotto è validare il cost report
    from app.services.rbac import ALL_PERMISSION_KEYS
    assert "approve_billing" not in ALL_PERMISSION_KEYS
    assert not has_permission(_user(env, "accounting"), "validate_cost_report")
    # la contabilità non approva un lotto
    acc = as_role(env, "accounting")
    r = acc.post("/finance/api/billing/999999/approve")
    assert r.status_code == 403


def test_manager_without_internal_queue(env):  # noqa: F811
    from app.services.project_access import sees_all_projects, sees_internal_queue
    s = env["s"]
    mgr = _user(env, "manager")
    assert sees_internal_queue(mgr) and sees_all_projects(mgr)
    mgr.revoked_permissions = ["access_internal_queue", "access_all_projects"]
    s.commit()
    mgr = _user(env, "manager")
    assert not sees_internal_queue(mgr) and not sees_all_projects(mgr)


def test_overtime_self_approval_is_a_permission(env):  # noqa: F811
    from app.services.rbac import has_permission
    assert has_permission(_user(env, "manager"), "approve_overtime_self")
    assert not has_permission(_user(env, "producer"), "approve_overtime_self")
    assert has_permission(_user(env, "producer"), "approve_overtime")


# ── ruoli esistenti: permessi nuovi aggiunti una volta ─────

def test_existing_roles_get_new_permissions_once(env):  # noqa: F811
    from app.models import Role
    from app.services.rbac import PERMISSIONS_ADDED_381, ensure_built_in_roles
    s = env["s"]
    mgr = s.query(Role).filter_by(code="manager").first()
    mgr.permissions = sorted(set(mgr.permissions) - PERMISSIONS_ADDED_381)
    mgr.permissions_seen = None              # ruolo nato prima della 3p
    s.commit()
    ensure_built_in_roles(s)
    s.expire_all()
    mgr = s.query(Role).filter_by(code="manager").first()
    assert {"emit_invoices", "access_internal_queue",
            "approve_overtime_self"} <= set(mgr.permissions)
    # l'admin glielo toglie: alla sincronizzazione dopo resta tolto
    mgr.permissions = sorted(set(mgr.permissions) - {"emit_invoices"})
    s.commit()
    ensure_built_in_roles(s)
    s.expire_all()
    assert "emit_invoices" not in s.query(Role).filter_by(code="manager").first().permissions
    # il producer non riceve permessi che il suo preset non prevede
    prod = s.query(Role).filter_by(code="producer").first()
    assert "approve_billing" not in prod.permissions


def test_migration_adds_columns(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, inspect, text
    import app.database as database
    from app.main import _auto_migrate_user_permission_exceptions
    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}", future=True)
    with eng.begin() as c:
        c.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, extra_permissions JSON)"))
        c.execute(text("CREATE TABLE roles (id INTEGER PRIMARY KEY, permissions JSON)"))
    monkeypatch.setattr(database, "engine", eng)
    _auto_migrate_user_permission_exceptions()
    _auto_migrate_user_permission_exceptions()
    ins = inspect(eng)
    assert "revoked_permissions" in {c["name"] for c in ins.get_columns("users")}
    assert "permissions_seen" in {c["name"] for c in ins.get_columns("roles")}


def test_cannot_remove_added_permission_from_more_powerful_user(env):  # noqa: F811
    # il responsabile utenti non può togliere un permesso AGGIUNTO a chi ha più diritti
    s = env["s"]
    mgr = _user(env, "manager")
    mgr.extra_permissions = ["manage_users"]
    acc = _user(env, "accounting")
    acc.extra_permissions = ["manage_roles"]   # ora ha un diritto che il manager non ha
    s.commit()
    c = as_role(env, "manager")
    assert _put(c, env["users"]["accounting"], extra="").status_code == 403
    assert _user(env, "accounting").extra_permissions == ["manage_roles"]
    # l'admin invece può
    assert _put(as_role(env, "admin"), env["users"]["accounting"], extra="").status_code == 200


def test_cannot_restore_revoked_permission_you_do_not_have(env):  # noqa: F811
    s = env["s"]
    mgr = _user(env, "manager")
    mgr.extra_permissions = ["manage_users"]
    mgr.revoked_permissions = ["emit_invoices"]       # il manager non emette fatture
    acc = _user(env, "accounting")
    acc.revoked_permissions = ["emit_invoices"]       # e alla contabilità è stato tolto
    s.commit()
    c = as_role(env, "manager")
    r = _put(c, env["users"]["accounting"], revoked="")
    assert r.status_code == 403
    assert _user(env, "accounting").revoked_permissions == ["emit_invoices"]
