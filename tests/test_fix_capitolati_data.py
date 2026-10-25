"""Test dello script di manutenzione capitolati (α.172.294).

Il punto delicato è la decisione: quali contraddizioni color_space/hdr_format
si possono correggere da sole (il nome della voce dice "SDR") e quali devono
restare ferme in attesa di una scelta di dominio.
"""
import sqlite3
from pathlib import Path

import pytest

from scripts import fix_capitolati_data as fx


def _db(tmp_path: Path) -> sqlite3.Connection:
    p = tmp_path / "t.db"
    con = sqlite3.connect(p)
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE delivery_templates (
            id INTEGER PRIMARY KEY, code TEXT, name TEXT, broadcaster TEXT,
            is_active INTEGER DEFAULT 1, updated_at TEXT
        );
        CREATE TABLE delivery_items (
            id INTEGER PRIMARY KEY, delivery_template_id INTEGER, name TEXT,
            color_space TEXT, hdr_format TEXT, is_active INTEGER DEFAULT 1,
            updated_at TEXT
        );
        """
    )
    return con


def _tpl(con, tid=1, code="T1", active=1, broadcaster="Cast"):
    con.execute(
        "INSERT INTO delivery_templates (id, code, name, broadcaster, is_active)"
        " VALUES (?,?,?,?,?)", (tid, code, code, broadcaster, active))


def _item(con, iid, tid=1, name="Master", cs=None, hdr=None, active=1):
    con.execute(
        "INSERT INTO delivery_items (id, delivery_template_id, name, color_space,"
        " hdr_format, is_active) VALUES (?,?,?,?,?,?)", (iid, tid, name, cs, hdr, active))


def test_is_wide_recognises_hdr_descriptors():
    assert fx._is_wide("Rec.2020 PQ")
    assert fx._is_wide("BT.2100 HLG")
    assert fx._is_wide("rec.2020")
    assert not fx._is_wide("Rec.709")
    assert not fx._is_wide("")
    assert not fx._is_wide(None)


def test_name_saying_sdr_is_fixed_without_assume(tmp_path):
    con = _db(tmp_path)
    _tpl(con)
    _item(con, 1, name="UHD SDR Master", cs="Rec.2020 PQ", hdr="SDR")
    con.commit()
    assert fx.action_colorspace(con, apply=True, assume=None) == 1
    row = con.execute("SELECT color_space, hdr_format FROM delivery_items WHERE id=1").fetchone()
    assert row["color_space"] == "Rec.2020"
    assert row["hdr_format"] == "SDR"      # il nome dice SDR: l'HDR non si tocca


def test_ambiguous_item_is_left_alone(tmp_path):
    """Nome che non dice né SDR né HDR: la decisione è di dominio, lo script
    si ferma e la segnala."""
    con = _db(tmp_path)
    _tpl(con)
    _item(con, 1, name="UHDTV MXF/XAVC 2160p25", cs="Rec.2020 PQ", hdr="SDR")
    con.commit()
    assert fx.action_colorspace(con, apply=True, assume=None) == 0
    row = con.execute("SELECT color_space, hdr_format FROM delivery_items WHERE id=1").fetchone()
    assert row["color_space"] == "Rec.2020 PQ"
    assert row["hdr_format"] == "SDR"


def test_assume_hdr_moves_hdr_format_not_colorspace(tmp_path):
    con = _db(tmp_path)
    _tpl(con)
    _item(con, 1, name="UHDTV 2160p25", cs="Rec.2020 PQ", hdr="SDR")
    _item(con, 2, name="UHDTV HLG 2160p50", cs="BT.2020 HLG", hdr="SDR")
    con.commit()
    assert fx.action_colorspace(con, apply=True, assume="hdr") == 2
    rows = {r["id"]: r for r in con.execute(
        "SELECT id, color_space, hdr_format FROM delivery_items")}
    assert rows[1]["hdr_format"] == "HDR10" and rows[1]["color_space"] == "Rec.2020 PQ"
    assert rows[2]["hdr_format"] == "HLG"


def test_assume_sdr_rewrites_colorspace(tmp_path):
    con = _db(tmp_path)
    _tpl(con)
    _item(con, 1, name="UHDTV 2160p25", cs="Rec.2020 PQ", hdr="SDR")
    con.commit()
    assert fx.action_colorspace(con, apply=True, assume="sdr") == 1
    assert con.execute("SELECT color_space FROM delivery_items WHERE id=1").fetchone()[0] == "Rec.2020"


def test_dry_run_writes_nothing(tmp_path):
    con = _db(tmp_path)
    _tpl(con)
    _item(con, 1, name="UHD SDR Master", cs="Rec.2020 PQ", hdr="SDR")
    con.commit()
    fx.action_colorspace(con, apply=False, assume="sdr")
    assert con.execute("SELECT color_space FROM delivery_items WHERE id=1").fetchone()[0] == "Rec.2020 PQ"


def test_sdr_item_with_rec709_is_not_touched(tmp_path):
    con = _db(tmp_path)
    _tpl(con)
    _item(con, 1, name="HD SDR Master", cs="Rec.709", hdr="SDR")
    con.commit()
    assert fx.action_colorspace(con, apply=True, assume="sdr") == 0


def test_templates_action_archives_only_empty_ones(tmp_path):
    con = _db(tmp_path)
    _tpl(con, 1, "VUOTO")
    _tpl(con, 2, "PIENO")
    _item(con, 10, tid=2, name="Master")
    con.commit()
    assert fx.action_templates(con, apply=True) == 1
    rows = {r["code"]: r["is_active"] for r in con.execute(
        "SELECT code, is_active FROM delivery_templates")}
    assert rows["VUOTO"] == 0
    assert rows["PIENO"] == 1


def test_templates_ignores_items_already_soft_deleted(tmp_path):
    """Un capitolato le cui voci sono tutte cestinate è vuoto a tutti gli
    effetti: deve finire in archivio come gli altri."""
    con = _db(tmp_path)
    _tpl(con, 1, "SOLO-CESTINATE")
    _item(con, 10, tid=1, name="Master", active=0)
    con.commit()
    assert fx.action_templates(con, apply=False) == 1


def test_apply_without_backup_is_refused(tmp_path):
    con = _db(tmp_path)
    con.close()
    with pytest.raises(ValueError):
        fx._connect(tmp_path / "t.db", apply=True, backup=None, allow_real_db=False)


def test_apply_on_real_db_requires_explicit_flag(tmp_path):
    if not fx.REAL_DB.exists():
        pytest.skip("DB reale non presente")
    with pytest.raises(PermissionError):
        fx._connect(fx.REAL_DB, apply=True, backup=tmp_path / "b.db", allow_real_db=False)
