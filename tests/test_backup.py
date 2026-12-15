"""v3.5.0-alpha.172.375 — backup automatico di tutto Claqo.

Matteo 16/12/2026: "in ogni caso ci deve essere una routine di backup
periodica di tutto claqo".
"""
import json
import re
import sqlite3
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

from app.services import backup

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def home(monkeypatch, tmp_path):
    from app.config import settings
    dbf = tmp_path / "mediaflow.db"
    con = sqlite3.connect(dbf)
    con.execute("CREATE TABLE t (x TEXT)")
    con.execute("INSERT INTO t VALUES ('ciao')")
    con.commit()
    con.close()
    up = tmp_path / "uploads"
    (up / "a").mkdir(parents=True)
    (up / "a" / "one.txt").write_text("1")
    (up / "two.txt").write_text("2")
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{dbf.as_posix()}")
    monkeypatch.setattr(settings, "upload_dir", up)
    return tmp_path


def test_defaults_and_paths(home):
    cfg = backup.load_config()
    assert cfg["enabled"] and cfg["hour"] == 3 and cfg["keep_daily"] == 14 and cfg["include_uploads"]
    assert not cfg["include_env"]
    assert backup.dest_path(cfg) == home / "backups"


def test_save_config_validates(home):
    with pytest.raises(ValueError):
        backup.save_config(dest_dir=str(home / "uploads" / "bk"))
    with pytest.raises(ValueError):
        backup.save_config(hour=25)
    cfg = backup.save_config(dest_dir=str(home / "nas"), keep_daily=7, hour=1)
    assert backup.load_config()["keep_daily"] == 7 and cfg["hour"] == 1
    assert (home / ".claqo_backup.json").exists()


def test_dest_refuses_web_and_foreign_folders(home):
    from app.services.backup import _APP_DIR
    with pytest.raises(ValueError):
        backup.save_config(dest_dir=str(_APP_DIR / "static" / "bk"))
    with pytest.raises(ValueError):
        backup.save_config(dest_dir=str(_APP_DIR.parent))      # contiene app/
    other = home / "documenti"
    other.mkdir()
    (other / "mio.txt").write_text("non toccare")
    with pytest.raises(ValueError):
        backup.save_config(dest_dir=str(other))
    # anche se la config è stata scritta a mano, il backup non parte
    with pytest.raises(ValueError):
        backup.run_backup(dict(backup.DEFAULTS, dest_dir=str(other)))
    assert (other / "mio.txt").read_text() == "non toccare"
    assert not (other / "uploads_tolti").exists()


def test_run_backup_db_and_uploads_mirror(home):
    res = backup.run_backup(now=datetime(2026, 12, 16, 3, 0, 0), app_version="T")
    dest = home / "backups"
    z = zipfile.ZipFile(dest / res["file"])
    assert set(z.namelist()) == {"mediaflow.db", "metadata.json"}       # niente .env di base
    assert (dest / backup.MARKER).exists()
    assert json.loads(z.read("metadata.json"))["app_version"] == "T"
    # il database nello zip si apre e ha i dati
    out = home / "check.db"
    out.write_bytes(z.read("mediaflow.db"))
    assert sqlite3.connect(out).execute("SELECT x FROM t").fetchone()[0] == "ciao"
    assert (dest / "uploads" / "a" / "one.txt").read_text() == "1"
    assert res["uploads"]["copied"] == 2
    st = backup.load_status()
    assert st["last_file"] == res["file"] and st["last_error"] is None

    # file tolto da uploads: non sparisce dal backup, va nel cestino del giorno
    (home / "uploads" / "two.txt").unlink()
    res2 = backup.run_backup(now=datetime(2026, 12, 17, 3, 0, 0))
    assert res2["uploads"] == {"copied": 0, "moved": 1}
    assert not (dest / "uploads" / "two.txt").exists()
    assert (dest / "uploads_tolti" / "20261217" / "two.txt").read_text() == "2"


def test_run_backup_error_recorded(home, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{(home / 'missing.db').as_posix()}")
    with pytest.raises(RuntimeError):
        backup.run_backup(now=datetime(2026, 12, 16, 3))
    assert "non trovato" in backup.load_status()["last_error"]


def test_include_env(home, monkeypatch):
    monkeypatch.chdir(home)
    (home / ".env").write_text("SECRET=1")
    cfg = backup.save_config(include_env=True)
    res = backup.run_backup(cfg, now=datetime(2026, 12, 16, 3))
    assert ".env" in zipfile.ZipFile(home / "backups" / res["file"]).namelist()


def test_rotation_daily_plus_monthly(tmp_path):
    for d in ["20260115", "20260201", "20260215", "20261101", "20261210", "20261214",
              "20261215", "20261216"]:
        (tmp_path / f"claqo-backup-{d}-030000.zip").write_bytes(b"x")
    (tmp_path / "uploads_tolti" / "20261101").mkdir(parents=True)
    (tmp_path / "uploads_tolti" / "20261215").mkdir(parents=True)
    gone = backup.rotate(tmp_path, keep_daily=3, keep_monthly=12, now=datetime(2026, 12, 16, 4))
    left = sorted(p.name[13:21] for p in tmp_path.glob("claqo-backup-*.zip"))
    # ultimi 3 + primo di ogni mese degli ultimi 12 mesi (da gennaio a dicembre 2026)
    assert left == ["20260115", "20260201", "20261101", "20261210", "20261214", "20261215", "20261216"]
    assert gone == ["claqo-backup-20260215-030000.zip"]
    assert not (tmp_path / "uploads_tolti" / "20261101").exists()
    assert (tmp_path / "uploads_tolti" / "20261215").exists()


def test_is_due():
    cfg = dict(backup.DEFAULTS)
    now = datetime(2026, 12, 16, 4, 0)
    assert backup.is_due(cfg, {}, now)
    assert not backup.is_due(cfg, {}, datetime(2026, 12, 16, 2, 59))
    assert not backup.is_due(cfg, {"last_ok": "2026-12-16T03:00:00"}, now)
    assert backup.is_due(cfg, {"last_ok": "2026-12-15T03:00:00"}, now)
    assert not backup.is_due(cfg, {"last_error_at": "2026-12-16T03:30:00"}, now)
    assert not backup.is_due(dict(cfg, enabled=False), {}, now)


def test_api_admin_only(home, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    import app.database as database
    import app.main as main_mod
    from app.database import get_db
    from app.models import Role
    from app.models.models import Base, Tenant, User, UserRole
    from app.services.auth import create_access_token

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool, future=True)
    Base.metadata.create_all(engine)
    S = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", S)
    db = S()
    db.add(Tenant(id=1, name="T1", slug="t1", is_active=True))
    db.flush()
    ra = Role(tenant_id=1, code="admin", name="Admin", is_system=True, is_active=True,
              permissions=["manage_roles"])
    rv = Role(tenant_id=1, code="viewer", name="Viewer", is_system=True, is_active=True, permissions=[])
    db.add_all([ra, rv])
    db.flush()
    db.add_all([
        User(tenant_id=1, email="ad@t1.it", full_name="Ada", hashed_password="x",
             role=UserRole.admin, role_id=ra.id, is_active=True),
        User(tenant_id=1, email="vi@t1.it", full_name="Vi", hashed_password="x",
             role=UserRole.viewer, role_id=rv.id, is_active=True),
    ])
    db.commit()

    def _override():
        yield db
    main_mod.app.dependency_overrides[get_db] = _override
    try:
        def cl(email):
            tok = create_access_token({"sub": email, "tid": 1})
            return TestClient(main_mod.app, headers={"Cookie": f"access_token={tok}"}, follow_redirects=False)
        with cl("ad@t1.it") as c:
            d = c.get("/settings/admin/data/backup").json()
            assert d["config"]["hour"] == 3 and d["backups"] == []
            r = c.post("/settings/admin/data/backup", data={
                "enabled": "true", "dest_dir": str(home / "nas"), "hour": "2", "keep_daily": "5",
                "keep_monthly": "6", "include_uploads": "true", "include_env": "false"})
            assert r.status_code == 200 and r.json()["config"]["keep_daily"] == 5
            assert c.post("/settings/admin/data/backup", data={
                "dest_dir": str(home / "uploads" / "x")}).status_code == 400
            r = c.post("/settings/admin/data/backup/run")
            assert r.status_code == 200, r.text
            assert r.json()["backups"][0]["name"] == r.json()["result"]["file"]
            assert (home / "nas" / r.json()["result"]["file"]).exists()
        with cl("vi@t1.it") as c:
            assert c.get("/settings/admin/data/backup").status_code == 403
            assert c.post("/settings/admin/data/backup/run").status_code == 403
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)
        db.close()
        engine.dispose()


def test_i18n_five_languages():
    src = (ROOT / "app/static/js/i18n.js").read_text(encoding="utf-8")
    used = set(re.findall(r"sdata\.bk\.[A-Za-z]+",
                          (ROOT / "app/static/js/settings_data.js").read_text(encoding="utf-8")
                          + (ROOT / "app/templates/pages/settings.html").read_text(encoding="utf-8")))
    assert len(used) > 15
    for k in used:
        m = re.search(r"^\s*'" + re.escape(k) + r"':\s*\{([^\n]*)\}", src, re.M)
        assert m, k
        for lang in ("it", "en", "fr", "de", "es"):
            assert re.search(r"\b" + lang + r":\s*['\"]", m.group(1)), (k, lang)
