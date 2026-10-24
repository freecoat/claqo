"""Guardie path/traversal + sweep fail-closed per i capitolati."""
import os
import time

import pytest

from app.services import capitolato_storage as cs


class _BrokenQuery:
    def execution_options(self, *a, **k):
        return self

    def filter(self, *a, **k):
        return self

    def all(self):
        raise RuntimeError("DB non disponibile")


class _BrokenDB:
    def query(self, *a, **k):
        return _BrokenQuery()


class _Tpl:
    def __init__(self, path=None, name=None):
        self.source_document_path = path
        self.source_document_name = name


def test_normalize_source_reference_accepts_upload_path(tmp_path, monkeypatch):
    up = tmp_path / "uploads"
    monkeypatch.setattr(cs, "UPLOAD_DIR", up)
    inside = up / "cap.pdf"
    path, name = cs.normalize_source_reference(str(inside), "cap.pdf")
    assert path == str(inside)
    assert name == "cap.pdf"


def test_normalize_source_reference_rejects_traversal(tmp_path, monkeypatch):
    up = tmp_path / "uploads"
    monkeypatch.setattr(cs, "UPLOAD_DIR", up)
    with pytest.raises(ValueError):
        cs.normalize_source_reference(str(tmp_path / "mediaflow.db"), None)
    with pytest.raises(ValueError):
        cs.normalize_source_reference(None, "../mediaflow.db")
    with pytest.raises(ValueError):
        cs.normalize_source_reference(None, "..\\mediaflow.db")


def test_resolve_capitolato_path_blocks_outside_upload(tmp_path, monkeypatch):
    up = tmp_path / "uploads"
    up.mkdir()
    monkeypatch.setattr(cs, "UPLOAD_DIR", up)
    secret = tmp_path / "mediaflow.db"
    secret.write_bytes(b"not a capitolato")
    assert cs.resolve_capitolato_path(_Tpl(path=str(secret))) is None


def test_resolve_capitolato_path_corpus_and_rejects_traversal(tmp_path, monkeypatch):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "cap.pdf").write_bytes(b"%PDF")
    monkeypatch.setattr(cs, "CORPUS_DIR", corpus)
    assert cs.resolve_capitolato_path(_Tpl(name="cap.pdf")) == (corpus / "cap.pdf").resolve()
    assert cs.resolve_capitolato_path(_Tpl(name="../../mediaflow.db")) is None


def test_sweep_fail_closed_when_reference_query_fails(tmp_path, monkeypatch):
    up = tmp_path / "uploads"
    up.mkdir()
    old = up / "referenced.pdf"
    old.write_bytes(b"x")
    old_time = time.time() - 48 * 3600
    os.utime(old, (old_time, old_time))
    monkeypatch.setattr(cs, "UPLOAD_DIR", up)

    assert cs.sweep_capitolato_uploads(_BrokenDB(), max_age_h=1) == 0
    assert old.exists(), "il fail-closed non deve cancellare file su errore DB"


def test_sweep_keeps_referenced_and_removes_old_orphan(tmp_path, monkeypatch):
    up = tmp_path / "uploads"
    up.mkdir()
    kept = up / "kept.pdf"
    orphan = up / "orphan.pdf"
    kept.write_bytes(b"k")
    orphan.write_bytes(b"o")
    old_time = time.time() - 48 * 3600
    os.utime(kept, (old_time, old_time))
    os.utime(orphan, (old_time, old_time))
    monkeypatch.setattr(cs, "UPLOAD_DIR", up)

    class _Rows:
        def execution_options(self, *a, **k):
            return self

        def filter(self, *a, **k):
            return self

        def all(self):
            return [(str(kept),)]

    class _DB:
        def query(self, *a, **k):
            return _Rows()

    assert cs.sweep_capitolato_uploads(_DB(), max_age_h=1) == 1
    assert kept.exists()
    assert not orphan.exists()
