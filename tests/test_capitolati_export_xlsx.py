"""Test export Excel capitolati — v3.5.0-alpha.172.294.

Copre il builder del workbook (6 fogli, FK tassonomia risolte in nomi,
blocchi JSON appiattiti). Il plumbing HTTP (Response/Content-Disposition)
è verificato dallo smoke sull'endpoint.
"""
from io import BytesIO

from openpyxl import load_workbook

from app.models import models as m
from app.services.capitolati_xlsx import _flatten, build_capitolati_xlsx


def _seed(db):
    """Capitolato con tassonomia completa + 1 item + 1 traccia + 1 preset."""
    pkg = m.Package(name="DCP Interop", sort_order=1)
    cont = m.Container(name="MXF OP1a", sort_order=1)
    vcod = m.VideoCodec(name="JPEG 2000 (DCP)", sort_order=1)
    reso = m.Resolution(name="2K DCI Flat", width=1998, height=1080, sort_order=1)
    frate = m.FrameRate(name="24 fps (cinema)", fps=24.0, sort_order=1)
    chcfg = m.AudioChannelConfig(name="5.1 SMPTE", sort_order=1)
    mixt = m.AudioMixType(name="Full Mix (Final Mix)", sort_order=1)
    mixstd = m.MixStandard(name="Theatrical Farfield", sort_order=1)
    acod = m.AudioCodec(name="PCM 24-bit Linear", sort_order=1)
    db.add_all([pkg, cont, vcod, reso, frate, chcfg, mixt, mixstd, acod])
    db.flush()

    t = m.DeliveryTemplate(
        tenant_id=1, code="TEST-THEATRICAL", name="Test Theatrical",
        broadcaster="TestCast", version="1.0",
        video_specs={"codec": "ProRes 4444 XQ", "resolutions": ["UHD", "HD"]},
        audio_specs={"loudness": {"target": "-24 LKFS", "tolerance": "±2"}},
        naming_convention={"pattern": "{title}_{lang}"},
        ai_generated=True, ai_confidence=0.9,
        default_tc_start="00:59:30:00",
        default_timeline_segments=[{"kind": "bars_tone", "label": "Barre", "tc_in": "00:59:30:00"}],
    )
    db.add(t)
    db.flush()

    it = m.DeliveryItem(
        tenant_id=1, delivery_template_id=t.id, name="INTEROP DCP 5.1 OV",
        sort_order=1, package_id=pkg.id, container_id=cont.id,
        video_codec_id=vcod.id, resolution_id=reso.id, frame_rate_id=frate.id,
        video_bit_depth=12, chroma_subsampling="4:4:4", scan_type="progressive",
        color_space="DCI XYZ", hdr_format="SDR", subtitle_languages=["it", "en"],
        suggested_qty=1, suggested_unit="pc", pending_review=True,
        requires_physical=True, physical_media_kind="hdd",
        timeline_segments=[{"kind": "slate", "label": "Slate", "tc_in": "00:59:50:00"}],
    )
    db.add(it)
    db.flush()

    db.add(m.AudioTrackSpec(
        delivery_item_id=it.id, sort_order=1, track_label="5.1 Full Mix",
        channel_config_id=chcfg.id, mix_type_id=mixt.id, mix_standard_id=mixstd.id,
        audio_codec_id=acod.id, sample_rate_hz=48000, bit_depth=24,
    ))
    db.add(m.AudioConfigPreset(
        tenant_id=1, delivery_template_id=t.id, code="8T07", name="8 tracce",
        track_layout=[{"track_label": "5.1 Mix", "channel_config": "5.1 SMPTE"},
                      {"track_label": "Stereo", "channel_config": "2.0"}],
    ))
    db.commit()
    return t


def _wb(db, templates):
    return load_workbook(BytesIO(build_capitolati_xlsx(db, templates)))


def test_workbook_has_six_sheets(db):
    t = _seed(db)
    wb = _wb(db, [t])
    assert wb.sheetnames == ["Capitolati", "Voci di consegna", "Tracce audio",
                             "Preset audio", "Specifiche", "Timeline TC"]
    # nessun foglio "Sheet" orfano lasciato da Workbook()
    assert "Sheet" not in wb.sheetnames


def test_header_on_row_4_and_data_starts_at_row_5(db):
    """La riga 5 deve contenere dati, non una riga vuota: freeze_panes via
    ws.cell() materializzava una riga fantasma (bug colto nello smoke)."""
    t = _seed(db)
    ws = _wb(db, [t])["Voci di consegna"]
    assert ws.cell(row=4, column=1).value == "Capitolato"
    assert ws.cell(row=5, column=1).value == "TEST-THEATRICAL"
    assert ws.freeze_panes == "A5"


def test_item_row_resolves_taxonomy_names(db):
    t = _seed(db)
    ws = _wb(db, [t])["Voci di consegna"]
    row = {ws.cell(row=4, column=c).value: ws.cell(row=5, column=c).value
           for c in range(1, ws.max_column + 1)}
    assert row["Voce"] == "INTEROP DCP 5.1 OV"
    assert row["Package"] == "DCP Interop"
    assert row["Container"] == "MXF OP1a"
    assert row["Codec video"] == "JPEG 2000 (DCP)"
    assert row["Risoluzione"] == "2K DCI Flat"
    assert row["Frame rate"] == "24 fps (cinema)"
    assert row["Lingue sub"] == "it, en"
    assert row["Tracce audio"] == 1
    assert row["Supporto fisico"] == "hdd"
    assert row["Da rivedere"] == "sì"


def test_audio_track_row_resolves_names(db):
    t = _seed(db)
    ws = _wb(db, [t])["Tracce audio"]
    vals = [ws.cell(row=5, column=c).value for c in range(1, 11)]
    assert vals[:5] == ["TEST-THEATRICAL", "INTEROP DCP 5.1 OV", 1,
                        "5.1 Full Mix", "5.1 SMPTE"]
    assert vals[7] == "PCM 24-bit Linear"
    assert vals[8] == 48000


def test_preset_layout_is_one_row_per_track(db):
    t = _seed(db)
    ws = _wb(db, [t])["Preset audio"]
    labels = [ws.cell(row=r, column=5).value for r in (5, 6)]
    assert labels == ["5.1 Mix", "Stereo"]


def test_specs_sheet_flattens_nested_json(db):
    t = _seed(db)
    ws = _wb(db, [t])["Specifiche"]
    pairs = {(r[1], r[2]): r[3]
             for r in ws.iter_rows(min_row=5, values_only=True)}
    assert pairs[("Video", "codec")] == "ProRes 4444 XQ"
    # lista di scalari su una riga sola
    assert pairs[("Video", "resolutions")] == "UHD, HD"
    # dict annidato → chiave puntata
    assert pairs[("Audio", "loudness.target")] == "-24 LKFS"
    assert pairs[("Naming", "pattern")] == "{title}_{lang}"


def test_timeline_sheet_has_template_default_and_item_segments(db):
    t = _seed(db)
    ws = _wb(db, [t])["Timeline TC"]
    rows = [(r[1], r[3]) for r in ws.iter_rows(min_row=5, values_only=True)]
    assert ("(default capitolato)", "bars_tone") in rows
    assert ("INTEROP DCP 5.1 OV", "slate") in rows


def test_template_sheet_counts_items_and_blocks(db):
    t = _seed(db)
    ws = _wb(db, [t])["Capitolati"]
    row = {ws.cell(row=4, column=c).value: ws.cell(row=5, column=c).value
           for c in range(1, ws.max_column + 1)}
    assert row["Codice"] == "TEST-THEATRICAL"
    assert row["Voci"] == 1
    assert row["Da rivedere"] == 1
    assert row["Blocchi compilati"] == "3/8"
    assert row["Origine AI"] == "sì"


def test_template_without_items_still_exports(db):
    t = m.DeliveryTemplate(tenant_id=1, code="VUOTO", name="Vuoto")
    db.add(t)
    db.commit()
    wb = _wb(db, [t])
    assert wb["Capitolati"].cell(row=5, column=1).value == "VUOTO"
    # fogli di dettaglio presenti ma senza righe dati
    assert wb["Voci di consegna"].max_row == 4


def test_flatten_handles_list_of_objects_and_booleans():
    out = dict(_flatten({"tracks": [{"id": 1}, {"id": 2}], "hdr": True}))
    assert out["tracks[1].id"] == "1"
    assert out["tracks[2].id"] == "2"
    assert out["hdr"] == "sì"


def test_flatten_skips_empty_values():
    assert _flatten(None) == []
    assert _flatten({}) == []
    assert _flatten({"a": None, "b": []}) == []
