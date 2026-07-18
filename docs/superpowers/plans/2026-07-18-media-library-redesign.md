# Media Library — Redesign (Fase 1+2+3) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Riorganizzare la barra filtri di `/media` con filtri consegna (`section_label`/`broadcaster`), aggiungere viste raggruppate (Progetto/Cliente/Consegna/Broadcaster), e allargare i modal dettaglio/associa a ≥720px — senza toccare Fase 4 (ingest filesystem, rinviata).

**Architecture:** Riuso totale del confine servizi esistente: `app/services/media_library.py` (read-only, tenant+TPN scoped) resta l'unica fonte per liste/filtri/dettaglio; `app/routers/media.py` resta l'unico router `/media/*`. Fase 1 estende `_digital_query`/`filter_options`/i filtri derivati con `section_label`/`broadcaster` (pattern best-effort identico a `department_id`, via `_delivery_info`). Fase 2 aggiunge un parametro opzionale `group_by` a `list_assets` che produce `groups` aggregati sull'intero filtro (non sulla pagina). Fase 3 estende `asset_detail`/`_deliverables_list` e sostituisce il pannello laterale 360px con un modal a sezioni, allargando anche il modal Associa. Nessuna migrazione (tutte le colonne usate esistono già).

**Tech Stack:** FastAPI + SQLAlchemy 2.0 (`Mapped`/`mapped_column`) + Jinja2 + SQLite, vanilla JS (`app/static/js/media_library.js`), pytest.

## Global Constraints

- **Tenant filter**: ogni query parte da `tenant_id == current_tenant_id()` (`app.context`).
- **Visibilità TPN**: solo progetti accessibili (`accessible_project_ids`/`is_admin`), pattern già in `media_library.py`.
- **RBAC**: gate `requires_manage_assets()` (`app/services/media_gate.py`) su tutte le route `/media/*`, read incluso. Nessun nuovo permesso nelle fasi 1-3.
- **Form-based API**: i POST accettano `Form(...)`, non JSON puro. Le fasi 1-3 non aggiungono nuovi POST (solo estensioni a GET esistenti), quindi questo vincolo non introduce nuovo codice ma va rispettato se si toccano gli endpoint POST esistenti.
- **Soft-delete / storico**: nessun DELETE fisico introdotto da questa spec.
- **i18n**: ogni stringa UI nuova in 5 lingue (`it/en/fr/de/es`) in `app/static/js/i18n.js` con `data-i18n`, **stesso commit** della fase che la introduce.
- **Cache-buster**: bump `app.version` in `app/main.py` (si riflette in `?v={{ app_version }}` su `base.html`/`media_library.html`) a fine di ogni fase che tocca `media_library.js`/`media_library.html`.
- **Migrazioni**: nessuna in questo piano — tutte le colonne usate (`JobDeliverable.section_label`, `DeliveryTemplate.broadcaster`, `JobDeliverable.delivery_template_id`) esistono già in `app/models/models.py`.
- **Riuso obbligatorio**: nessuna logica nuova di join/pivot — si riusa `DeliverableAsset → JobDeliverable → DeliveryTemplate` e il pattern `_delivery_info` già presente.
- **Python compatibility**: 3.11+ con priorità a 3.14. Nessuna nuova dipendenza.
- **Template reload**: Jinja su OneDrive non ricarica a runtime — riavviare uvicorn (senza `reload=True`, `127.0.0.1`) prima di ogni smoke Playwright.

---

## File Structure

| File | Ruolo |
|---|---|
| `app/services/media_library.py` | MODIFICA (tutte le fasi): join `DeliveryTemplate`, filtri `section_label`/`broadcaster`, `group_by`+`groups`, estensione `_deliverables_list` |
| `app/routers/media.py` | MODIFICA (F1+F2): `_FILTER_KEYS` esteso, param `group_by` su `GET /media/api/assets` |
| `app/templates/pages/media_library.html` | MODIFICA (tutte le fasi): barra filtri riorganizzata, dropdown raggruppamento, modal dettaglio allargato, modal associa allargato |
| `app/static/js/media_library.js` | MODIFICA (tutte le fasi): stato filtri avanzati + URL persistence, render raggruppato, modal dettaglio a sezioni, tabella selezione nel modal associa |
| `app/static/js/i18n.js` | MODIFICA (tutte le fasi): chiavi `media.filter.*`, `media.group.*`, `media.detail.*`, `media.assoc.*` |
| `app/main.py` | MODIFICA (tutte le fasi): bump `app.version` a fine fase |
| `tests/test_media_library.py` | MODIFICA (F1+F2+F3): fixture `ctx` estesa con `DeliveryTemplate`, nuovi test filtri/gruppi/dettaglio |
| `tests/test_media_api.py` | MODIFICA (F1+F2): nuovi test router per i filtri passati e `group_by` |

Nessun file nuovo: tutte le modifiche sono estensioni di file esistenti, coerente col vincolo "riuso, non reinvenzione" della spec.

---

## Fase 1 — Barra filtri riorganizzata + categoria consegna/broadcaster

### Task 1: Backend — `section_label`/`broadcaster` in `list_assets` + `_FILTER_KEYS`

**Files:**
- Modify: `app/services/media_library.py:13-17` (import), `:135-159` (`_delivery_info`), `:215-284` (`list_assets`)
- Modify: `app/routers/media.py:21-25` (`_FILTER_KEYS`)
- Test: `tests/test_media_library.py` (estende fixture `ctx` + nuovi test)
- Test: `tests/test_media_api.py` (nuovo test router)

**Interfaces:**
- Consumes: `DeliveryTemplate` (`app/models/models.py:783-819`, colonna `broadcaster` riga 791), `JobDeliverable.section_label` (riga 3701), `JobDeliverable.delivery_template_id` (riga 3680-3682).
- Produces: `_delivery_info(db, *, asset_id=None, physical_asset_id=None) -> (linked: bool, status: str|None, department: dict|None, section_label: str|None, broadcaster: str|None)` (5-tupla, era 3-tupla) — consumata anche da Task 12 (Fase 3).
  `list_assets(...)` accetta ora i filtri `"section_label"` e `"broadcaster"` dentro `filters` (stesso dict di sempre, nessun nuovo parametro posizionale).

- [ ] **Step 1: Scrivi i test falliti — estendi la fixture `ctx` con un `DeliveryTemplate` linkato**

Modifica `tests/test_media_library.py`: aggiungi `DeliveryTemplate` all'import in testa al file:

```python
from app.models.models import (
    Base, Tenant, Client, Project, Asset, AssetType, AssetProposedState, User, UserRole,
    PhysicalAsset, PhysicalAssetKind,
    Department, PriceCategory, PriceItem, JobDeliverable, DeliverableAsset,
    DeliverableStatus, DeliverableNature, DeliveryTemplate,
)
```

Nella fixture `ctx`, subito dopo il blocco che crea `da` (riga 127-129, `db.add(da); db.commit()`), inserisci prima del `db.commit()` finale:

```python
    tmpl = DeliveryTemplate(tenant_id=1, code="SKY-ORIG", name="Sky Original", broadcaster="Sky")
    db.add(tmpl)
    db.flush()
    jd.section_label = "SKY"
    jd.delivery_template_id = tmpl.id
    db.commit()
```

Aggiungi `"delivery_template": tmpl` al `return` finale della fixture (dopo `"job_deliverable": jd,`).

Aggiungi i nuovi test in coda al file (dopo `test_tech_codec_filter`, prima della sezione Task 5):

```python
# ── Fase 1 (redesign) — filtri section_label/broadcaster ───────────────────

def test_section_label_filter(ctx):
    db, admin = ctx["db"], ctx["admin"]
    out = media_library.list_assets(db, admin, {"section_label": "SKY"})
    assert "a.mov" in {r["name"] for r in out["rows"]}
    assert "b.wav" not in {r["name"] for r in out["rows"]}


def test_broadcaster_filter(ctx):
    db, admin = ctx["db"], ctx["admin"]
    out = media_library.list_assets(db, admin, {"broadcaster": "Sky"})
    assert "a.mov" in {r["name"] for r in out["rows"]}
    assert "b.wav" not in {r["name"] for r in out["rows"]}


def test_section_label_and_broadcaster_and(ctx):
    db, admin = ctx["db"], ctx["admin"]
    out = media_library.list_assets(db, admin, {"section_label": "SKY", "broadcaster": "Sky"})
    assert {r["name"] for r in out["rows"]} == {"a.mov"}
    out2 = media_library.list_assets(db, admin, {"section_label": "SKY", "broadcaster": "Netflix"})
    assert out2["rows"] == []


def test_broadcaster_filter_excludes_asset_without_template(ctx):
    db, admin, jd = ctx["db"], ctx["admin"], ctx["job_deliverable"]
    # b.wav non ha alcun DeliverableAsset: deve restare escluso anche se
    # esiste un template nel tenant.
    out = media_library.list_assets(db, admin, {"broadcaster": "Sky"})
    assert "b.wav" not in {r["name"] for r in out["rows"]}
```

- [ ] **Step 2: Esegui i test e verifica che falliscano**

Run: `pytest tests/test_media_library.py -k "section_label_filter or broadcaster_filter or and_broadcaster or without_template" -v`
Expected: FAIL — `list_assets` ignora silenziosamente `section_label`/`broadcaster` (nessun filtro applicato), quindi `test_section_label_filter` e `test_broadcaster_filter` falliscono su `assert "b.wav" not in ...` (b.wav resta in lista perché nessun filtro la esclude).

- [ ] **Step 3: Implementa — import `DeliveryTemplate` + estendi `_delivery_info` + filtri derivati**

In `app/services/media_library.py`, estendi l'import (riga 13-17):

```python
from app.models.models import (
    Asset, AssetType, AssetProposedState, PhysicalAsset, PhysicalAssetKind,
    Project, Client, Job,
    DeliverableAsset, JobDeliverable, DeliverableStatus, PriceItem, Department,
    DeliveryTemplate,
)
```

Sostituisci `_delivery_info` (righe 135-159) con la versione a 5 valori:

```python
def _delivery_info(db, *, asset_id=None, physical_asset_id=None):
    """Interroga il pivot DeliverableAsset → JobDeliverable per capire se
    l'asset è linkato a una consegna, qual è lo stato (o "multi" se
    divergono), a quale reparto appartiene (via PriceItem.department_id),
    e — Fase 1 redesign — quale section_label/broadcaster ha la consegna
    (best-effort: se più link divergono, si prende il primo trovato, stesso
    criterio già usato per department).
    Ritorna (linked: bool, status: str|None, department: dict|None,
             section_label: str|None, broadcaster: str|None)."""
    col = (DeliverableAsset.asset_id == asset_id) if asset_id \
        else (DeliverableAsset.physical_asset_id == physical_asset_id)
    links = db.query(DeliverableAsset).filter(col).all()
    if not links:
        return False, None, None, None, None
    statuses, dept, section_label, broadcaster = set(), None, None, None
    for ln in links:
        jd = db.get(JobDeliverable, ln.job_deliverable_id)
        if not jd:
            continue
        statuses.add(getattr(jd.status, "value", None) or (jd.status and str(jd.status)))
        if dept is None and jd.price_item_id:
            pi = db.get(PriceItem, jd.price_item_id)
            if pi and getattr(pi, "department_id", None):
                d = db.get(Department, pi.department_id)
                if d:
                    dept = {"id": d.id, "name": d.name}
        if section_label is None and jd.section_label:
            section_label = jd.section_label
        if broadcaster is None and jd.delivery_template_id:
            tmpl = db.get(DeliveryTemplate, jd.delivery_template_id)
            if tmpl and tmpl.broadcaster:
                broadcaster = tmpl.broadcaster
    statuses.discard(None)
    status = next(iter(statuses)) if len(statuses) == 1 else ("multi" if statuses else None)
    return True, status, dept, section_label, broadcaster
```

Aggiorna tutti e 4 i call-site (2 in `list_assets`, 2 in `asset_detail`) da 3 a 5 variabili, e aggiungi i due campi alla riga:

Nel loop digitale di `list_assets` (righe 244-250):

```python
        for a in aq.all():
            project = db.get(Project, a.project_id) if a.project_id else None
            client = db.get(Client, project.client_id) if (project and project.client_id) else None
            row = row_from_asset(a, project=project, client=client)
            (row["linked_to_delivery"], row["delivery_status"], row["department"],
             row["section_label"], row["broadcaster"]) = _delivery_info(db, asset_id=a.id)
            built.append((a.created_at, row))
```

Nel loop fisico di `list_assets` (righe 258-264):

```python
        for pa in pqq.all():
            project = db.get(Project, pa.project_id) if pa.project_id else None
            client = db.get(Client, project.client_id) if (project and project.client_id) else None
            row = row_from_physical(pa, project=project, client=client)
            (row["linked_to_delivery"], row["delivery_status"], row["department"],
             row["section_label"], row["broadcaster"]) = _delivery_info(db, physical_asset_id=pa.id)
            built.append((pa.created_at, row))
```

Estendi il filtro `derived` (riga 235) e la funzione `_keep` (righe 266-279):

```python
    derived = any(f.get(k) for k in
                  ("linked_to_delivery", "delivery_status", "department_id",
                   "section_label", "broadcaster"))
```

```python
    if derived:
        def _keep(r):
            ld = f.get("linked_to_delivery")
            if ld == "yes" and not r["linked_to_delivery"]:
                return False
            if ld == "no" and r["linked_to_delivery"]:
                return False
            if f.get("delivery_status") and r["delivery_status"] != f["delivery_status"]:
                return False
            if f.get("department_id") and (
                    not r["department"] or r["department"]["id"] != int(f["department_id"])):
                return False
            if f.get("section_label") and r.get("section_label") != f["section_label"]:
                return False
            if f.get("broadcaster") and r.get("broadcaster") != f["broadcaster"]:
                return False
            return True
        built = [(ts, r) for ts, r in built if _keep(r)]
```

Aggiorna anche `row_from_asset`/`row_from_physical` per inizializzare le due nuove chiavi (coerenza con `department`/`delivery_status` già presenti come placeholder `# Task 4`), righe 60-62 e 170-172:

In `row_from_asset` (riga 60-62), sostituisci:
```python
        "department": None,          # Task 4
        "delivery_status": None,     # Task 4
        "linked_to_delivery": False, # Task 4
```
con:
```python
        "department": None,          # Task 4
        "delivery_status": None,     # Task 4
        "linked_to_delivery": False, # Task 4
        "section_label": None,       # Fase 1 redesign
        "broadcaster": None,         # Fase 1 redesign
```

Stessa modifica identica in `row_from_physical` (righe 170-172).

Estendi `app/routers/media.py` — `_FILTER_KEYS` (righe 21-25):

```python
_FILTER_KEYS = ("nature", "project_id", "client_id", "job_id", "department_id",
                "asset_type", "physical_kind", "delivery_status", "proposed_state",
                "internal_archive", "delivered_external", "linked_to_delivery",
                "volume_id", "q", "checksum",
                "tech_resolution", "tech_codec", "tech_hdr", "tech_frame_rate",
                "section_label", "broadcaster")
```

- [ ] **Step 4: Esegui i test e verifica che passino**

Run: `pytest tests/test_media_library.py -k "section_label_filter or broadcaster_filter or and_broadcaster or without_template" -v`
Expected: PASS (4 test)

Run anche l'intera suite per non-regressione: `pytest tests/test_media_library.py -v`
Expected: PASS (tutti, inclusi i test Task 4/5 preesistenti che ora ricevono la 5-tupla)

- [ ] **Step 5: Test router — filtri passati correttamente**

Aggiungi in `tests/test_media_api.py`, dopo `test_assets_api_ok`:

```python
def test_assets_api_passes_section_label_and_broadcaster(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    captured = {}
    def _fake(db, u, f, **k):
        captured.update(f)
        return {"rows": [], "total": 0, "next_offset": None}
    monkeypatch.setattr(m.media_library, "list_assets", _fake)
    r = c.get("/media/api/assets?section_label=SKY&broadcaster=Sky")
    assert r.status_code == 200
    assert captured.get("section_label") == "SKY"
    assert captured.get("broadcaster") == "Sky"
```

Run: `pytest tests/test_media_api.py -k passes_section_label -v`
Expected: PASS (era già di fatto verde perché `_FILTER_KEYS` è già stato esteso nello Step 3, ma la scriviamo per bloccare regressioni future)

- [ ] **Step 6: Commit**

```bash
git add app/services/media_library.py app/routers/media.py tests/test_media_library.py tests/test_media_api.py
git commit -F- <<'EOF'
feat(media): filtri section_label/broadcaster in list_assets

Estende _delivery_info a 5 valori (+section_label/broadcaster derivati
da JobDeliverable/DeliveryTemplate, best-effort come department_id).
_FILTER_KEYS del router esteso di conseguenza.
EOF
```

---

### Task 2: Backend — `filter_options` espone `section_labels`/`broadcasters`

**Files:**
- Modify: `app/services/media_library.py:289-349` (`filter_options`)
- Test: `tests/test_media_library.py`

**Interfaces:**
- Consumes: `DeliveryTemplate` (già importato in Task 1).
- Produces: `filter_options(db, user)` ritorna ora anche `"section_labels": list[str]` e `"broadcasters": list[str]` (valori distinti, ordinati, tenant-scoped) — consumati da Task 4 (JS popolamento dropdown).

- [ ] **Step 1: Scrivi i test falliti**

Aggiungi in `tests/test_media_library.py`, dopo `test_filter_options`:

```python
def test_filter_options_section_labels_broadcasters(ctx):
    db, admin = ctx["db"], ctx["admin"]
    opt = media_library.filter_options(db, admin)
    assert "SKY" in opt["section_labels"]
    assert "Sky" in opt["broadcasters"]


def test_filter_options_section_broadcaster_tenant_scoped(ctx):
    db, admin = ctx["db"], ctx["admin"]
    tmpl2 = DeliveryTemplate(tenant_id=2, code="OTHER-TMPL", name="Other", broadcaster="OtherBC")
    db.add(tmpl2)
    db.flush()
    jd2 = JobDeliverable(tenant_id=2, job_id=99, name="X",
                         nature=DeliverableNature.digital, status=DeliverableStatus.planned,
                         section_label="OTHERSEC", delivery_template_id=tmpl2.id)
    db.add(jd2)
    db.commit()
    opt = media_library.filter_options(db, admin)
    assert "OTHERSEC" not in opt["section_labels"]
    assert "OtherBC" not in opt["broadcasters"]
```

- [ ] **Step 2: Esegui i test e verifica che falliscano**

Run: `pytest tests/test_media_library.py -k "filter_options_section_labels_broadcasters or filter_options_section_broadcaster_tenant_scoped" -v`
Expected: FAIL — `KeyError: 'section_labels'` (chiave assente dal dict ritornato da `filter_options`)

- [ ] **Step 3: Implementa**

In `app/services/media_library.py`, dentro `filter_options` (dopo il blocco `tech_rows`/`resolutions...` e prima del `return`, circa riga 341), aggiungi:

```python
    sl_rows = (db.query(JobDeliverable.section_label)
               .filter(JobDeliverable.tenant_id == tid,
                       JobDeliverable.section_label.isnot(None),
                       JobDeliverable.deleted_at.is_(None))
               .distinct().all())
    section_labels = sorted({r[0] for r in sl_rows if r[0]})

    bc_rows = (db.query(DeliveryTemplate.broadcaster)
               .join(JobDeliverable, JobDeliverable.delivery_template_id == DeliveryTemplate.id)
               .filter(JobDeliverable.tenant_id == tid,
                       DeliveryTemplate.broadcaster.isnot(None),
                       JobDeliverable.deleted_at.is_(None))
               .distinct().all())
    broadcasters = sorted({r[0] for r in bc_rows if r[0]})
```

E aggiorna il `return` finale aggiungendo le due chiavi:

```python
    return {
        "projects": proj_out, "clients": cli_out, "jobs": jobs_out, "departments": dept_out,
        "asset_types": [e.value for e in AssetType],
        "physical_kinds": [e.value for e in PhysicalAssetKind],
        "delivery_statuses": [e.value for e in DeliverableStatus],
        "tech": {"resolution": sorted(resolutions), "codec": sorted(codecs),
                 "hdr": sorted(hdrs), "frame_rate": sorted(frame_rates)},
        "section_labels": section_labels,
        "broadcasters": broadcasters,
    }
```

- [ ] **Step 4: Esegui i test e verifica che passino**

Run: `pytest tests/test_media_library.py -v`
Expected: PASS (tutti)

- [ ] **Step 5: Commit**

```bash
git add app/services/media_library.py tests/test_media_library.py
git commit -F- <<'EOF'
feat(media): filter_options espone section_labels/broadcasters

Valori distinti reali (non enum statico), tenant-scoped via join
JobDeliverable->DeliveryTemplate, coerente col pattern già usato per
department/tech.
EOF
```

---

### Task 3: Frontend — barra filtri riorganizzata (ricerca + avanzati collassabili) + dropdown Consegna

**Files:**
- Modify: `app/templates/pages/media_library.html:14-76` (blocco filtri)

**Interfaces:**
- Consumes: nessuna nuova API (usa `GET /media/api/filters` già esistente, ora con `section_labels`/`broadcasters` da Task 2).
- Produces: nuovi id DOM `media-advanced-toggle` (elemento `<details>`), `media-advanced-badge` (span conteggio), `media-f-section_label`, `media-f-broadcaster` — consumati da Task 4/5 (JS).

- [ ] **Step 1: Riscrivi il blocco filtri in `media_library.html`**

Sostituisci l'intero blocco righe 14-76 (dal commento `<!-- Barra filtri -->` al `</div>` di chiusura) con:

```html
<!-- Barra filtri: ricerca sempre visibile + avanzati collassabili -->
<div class="card mb-3 media-filters" style="padding:12px 14px;">
  <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap;">
    <div class="search-bar" style="min-width:280px;flex:1;">
      <span>🔍</span>
      <input type="text" id="media-q" data-i18n="media.search" data-i18n-attr="placeholder"
             placeholder="Nome · path · serial" oninput="mfMediaDebouncedLoad()">
    </div>
    <button type="button" class="btn btn-secondary btn-sm" onclick="mfMediaResetFilters()" data-i18n="media.reset">Azzera</button>
    <span id="media-count" class="text-sm text-muted"></span>
  </div>

  <details id="media-advanced-toggle" style="margin-top:10px;">
    <summary class="text-sm" style="cursor:pointer;font-weight:600;">
      <span data-i18n="media.filter.advanced">Filtri avanzati</span>
      <span id="media-advanced-badge" class="badge" style="display:none;"></span>
    </summary>
    <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-top:10px;">
      <label class="text-sm media-flt"><span data-i18n="media.fltNature">Natura</span>
        <select id="media-f-nature" class="form-select" onchange="mfMediaLoad(true)">
          <option value="" data-i18n="media.all">Tutte</option>
          <option value="digital" data-i18n="media.digital">Digitale</option>
          <option value="physical" data-i18n="media.physical">Fisico</option>
        </select>
      </label>
      <label class="text-sm media-flt"><span data-i18n="media.fltProject">Progetto</span>
        <select id="media-f-project" class="form-select" onchange="mfMediaLoad(true)"><option value=""></option></select>
      </label>
      <label class="text-sm media-flt"><span data-i18n="media.fltClient">Cliente</span>
        <select id="media-f-client" class="form-select" onchange="mfMediaLoad(true)"><option value=""></option></select>
      </label>
      <label class="text-sm media-flt"><span data-i18n="media.fltDepartment">Reparto</span>
        <select id="media-f-department" class="form-select" onchange="mfMediaLoad(true)"><option value=""></option></select>
      </label>
      <label class="text-sm media-flt"><span data-i18n="media.fltAssetType">Tipo (digitale)</span>
        <select id="media-f-asset_type" class="form-select" onchange="mfMediaLoad(true)"><option value=""></option></select>
      </label>
      <label class="text-sm media-flt"><span data-i18n="media.fltPhysicalKind">Tipo (fisico)</span>
        <select id="media-f-physical_kind" class="form-select" onchange="mfMediaLoad(true)"><option value=""></option></select>
      </label>

      <fieldset style="border:1px solid var(--border-1,#333);border-radius:6px;padding:6px 10px;display:flex;gap:10px;flex-wrap:wrap;align-items:center;">
        <legend class="text-sm text-muted" style="padding:0 4px;" data-i18n="media.filter.groupDelivery">Consegna</legend>
        <label class="text-sm media-flt"><span data-i18n="media.fltDeliveryStatus">Stato consegna</span>
          <select id="media-f-delivery_status" class="form-select" onchange="mfMediaLoad(true)"><option value=""></option></select>
        </label>
        <label class="text-sm media-flt"><span data-i18n="media.fltLinked">Consegna</span>
          <select id="media-f-linked_to_delivery" class="form-select" onchange="mfMediaLoad(true)">
            <option value=""></option>
            <option value="yes" data-i18n="media.linkedYes">Linkato</option>
            <option value="no" data-i18n="media.linkedNo">Non linkato</option>
          </select>
        </label>
        <label class="text-sm media-flt"><span data-i18n="media.filter.section_label">Categoria consegna</span>
          <select id="media-f-section_label" class="form-select" onchange="mfMediaLoad(true)"><option value=""></option></select>
        </label>
        <label class="text-sm media-flt"><span data-i18n="media.filter.broadcaster">Broadcaster</span>
          <select id="media-f-broadcaster" class="form-select" onchange="mfMediaLoad(true)"><option value=""></option></select>
        </label>
      </fieldset>

      <label class="text-sm media-flt"><span data-i18n="media.fltResolution">Risoluzione</span>
        <select id="media-f-tech_resolution" class="form-select" onchange="mfMediaLoad(true)"><option value=""></option></select>
      </label>
      <label class="text-sm media-flt"><span data-i18n="media.fltCodec">Codec</span>
        <select id="media-f-tech_codec" class="form-select" onchange="mfMediaLoad(true)"><option value=""></option></select>
      </label>
      <label class="text-sm" style="display:flex;align-items:center;gap:6px;">
        <input type="checkbox" id="media-f-internal_archive" onchange="mfMediaLoad(true)">
        <span data-i18n="media.fltArchive">Solo archivio interno</span>
      </label>
      <label class="text-sm" style="display:flex;align-items:center;gap:6px;">
        <input type="checkbox" id="media-f-delivered_external" onchange="mfMediaLoad(true)">
        <span data-i18n="media.fltDelivered">Solo consegnati</span>
      </label>
      <label class="text-sm" style="display:flex;align-items:center;gap:6px;">
        <input type="checkbox" id="media-f-proposals" onchange="mfMediaLoad(true)">
        <span data-i18n="media.showProposals">Mostra proposte agent</span>
      </label>
    </div>
  </details>
</div>
```

Nota: il vecchio `id="media-flt"` di stile resta invariato (già in `main.css`, non tocchiamo il CSS in questo task).

- [ ] **Step 2: Verifica manuale sintassi Jinja**

Run: `python -c "from jinja2 import Environment, FileSystemLoader; e=Environment(loader=FileSystemLoader('app/templates')); e.get_template('pages/media_library.html')"`
Expected: nessuna eccezione (template valido)

- [ ] **Step 3: Commit**

```bash
git add app/templates/pages/media_library.html
git commit -F- <<'EOF'
feat(media): riorganizza barra filtri (ricerca + avanzati collassabili)

Ricerca sempre visibile in cima; resto dei filtri dentro <details>
collassabile con badge conteggio; nuovo gruppo "Consegna" con dropdown
Categoria consegna (section_label) e Broadcaster.
EOF
```

---

### Task 4: Frontend — stato filtri JS + persistenza URL + badge conteggio

**Files:**
- Modify: `app/static/js/media_library.js:12-16` (`_MEDIA_FILTER_FIELDS`), `:40-54` (`mfMediaInit`), `:69-93` (`mfMediaLoad`), `:166-171` (`mfMediaResetFilters`)

**Interfaces:**
- Consumes: `media-f-section_label`, `media-f-broadcaster` (DOM, Task 3), `opt.section_labels`/`opt.broadcasters` (Task 2).
- Produces: `_mediaFiltersToUrl(f)`, `_mediaFiltersFromUrl()`, `_mediaApplyFiltersToForm(f)`, `_mediaUpdateAdvancedBadge()` — nuove funzioni globali, non consumate da altre fasi ma parte del contratto JS del file.

- [ ] **Step 1: Estendi `_MEDIA_FILTER_FIELDS` e popola i nuovi dropdown**

In `app/static/js/media_library.js`, sostituisci la costante (righe 12-16):

```javascript
const _MEDIA_FILTER_FIELDS = [
  'nature', 'project', 'client', 'department', 'asset_type', 'physical_kind',
  'delivery_status', 'linked_to_delivery', 'section_label', 'broadcaster',
  'tech_resolution', 'tech_codec',
];
const _MEDIA_CHECK_FIELDS = ['internal_archive', 'delivered_external'];
```

Nota: `section_label`/`broadcaster` non sono nella lista `project`/`client`/`department` che ricevono suffisso `_id` dentro `mfMediaCollectFilters` (riga 26), quindi la chiave resta invariata — coerente con `_FILTER_KEYS` del router (Task 1).

- [ ] **Step 2: Popola i dropdown in `mfMediaInit` + applica filtri da URL + registra badge**

Sostituisci `mfMediaInit` (righe 40-54) con:

```javascript
async function mfMediaInit() {
  try {
    const opt = await api('GET', '/media/api/filters');
    _mediaFillSelect('media-f-project', (opt.projects || []).map(p => ({ v: p.id, t: (p.code ? p.code + ' — ' : '') + (p.title || '') })));
    _mediaFillSelect('media-f-client', (opt.clients || []).map(c => ({ v: c.id, t: c.name })));
    _mediaFillSelect('media-f-department', (opt.departments || []).map(d => ({ v: d.id, t: d.name })));
    _mediaFillSelect('media-f-asset_type', (opt.asset_types || []).map(x => ({ v: x, t: x })));
    _mediaFillSelect('media-f-physical_kind', (opt.physical_kinds || []).map(x => ({ v: x, t: x.toUpperCase() })));
    _mediaFillSelect('media-f-delivery_status', (opt.delivery_statuses || []).map(x => ({ v: x, t: x })));
    _mediaFillSelect('media-f-section_label', (opt.section_labels || []).map(x => ({ v: x, t: x })));
    _mediaFillSelect('media-f-broadcaster', (opt.broadcasters || []).map(x => ({ v: x, t: x })));
    const tech = opt.tech || {};
    _mediaFillSelect('media-f-tech_resolution', (tech.resolution || []).map(x => ({ v: x, t: x })));
    _mediaFillSelect('media-f-tech_codec', (tech.codec || []).map(x => ({ v: x, t: x })));
  } catch (e) { console.error('media filters', e); }
  _mediaApplyFiltersToForm(_mediaFiltersFromUrl());
  mfMediaLoad(true);
}

function _mediaFiltersFromUrl() {
  const params = new URLSearchParams(window.location.search);
  const out = {};
  for (const [k, v] of params.entries()) out[k] = v;
  return out;
}

function _mediaApplyFiltersToForm(f) {
  const reverseKey = { project_id: 'project', client_id: 'client', department_id: 'department' };
  Object.keys(f).forEach(k => {
    if (k === 'q') { const q = document.getElementById('media-q'); if (q) q.value = f[k]; return; }
    if (_MEDIA_CHECK_FIELDS.includes(k)) {
      const cb = document.getElementById('media-f-' + k);
      if (cb) cb.checked = (f[k] === '1' || f[k] === 'true');
      return;
    }
    const fieldKey = reverseKey[k] || k;
    const el = document.getElementById('media-f-' + fieldKey);
    if (el) el.value = f[k];
  });
  const hasAdvanced = Object.keys(f).some(k => k !== 'q' && k !== 'offset' && k !== 'limit');
  const details = document.getElementById('media-advanced-toggle');
  if (details && hasAdvanced) details.open = true;
}

function _mediaFiltersToUrl(f) {
  const params = new URLSearchParams(f);
  const qs = params.toString();
  const newUrl = window.location.pathname + (qs ? '?' + qs : '');
  window.history.replaceState(null, '', newUrl);
}

function _mediaUpdateAdvancedBadge(f) {
  const n = Object.keys(f).filter(k => k !== 'q').length;
  const badge = document.getElementById('media-advanced-badge');
  if (!badge) return;
  if (n > 0) {
    badge.style.display = '';
    badge.textContent = mfT('media.filter.active_count').replace('{n}', n);
  } else {
    badge.style.display = 'none';
  }
}
```

- [ ] **Step 3: Aggiorna `mfMediaLoad` per scrivere URL + badge ad ogni query reset**

Sostituisci l'inizio di `mfMediaLoad` (righe 69-74) con:

```javascript
async function mfMediaLoad(reset) {
  if (reset) { _mediaOffset = 0; document.getElementById('media-tbody').innerHTML = ''; }
  const f = mfMediaCollectFilters();
  if (reset) { _mediaFiltersToUrl(f); _mediaUpdateAdvancedBadge(f); }
  const params = new URLSearchParams(f);
  params.set('offset', _mediaOffset);
  params.set('limit', _mediaLimit);
```

(il resto della funzione, righe 75-93, resta invariato)

- [ ] **Step 4: Aggiorna `mfMediaResetFilters` per pulire anche i nuovi campi e l'URL**

`mfMediaResetFilters` (righe 166-171) già itera su `.media-filters select`/`input[type=checkbox]` genericamente, quindi copre `media-f-section_label`/`media-f-broadcaster` senza modifiche — ma aggiungiamo la pulizia dell'URL:

```javascript
function mfMediaResetFilters() {
  document.querySelectorAll('.media-filters select').forEach(s => { s.value = ''; });
  document.querySelectorAll('.media-filters input[type=checkbox]').forEach(c => { c.checked = false; });
  const q = document.getElementById('media-q'); if (q) q.value = '';
  window.history.replaceState(null, '', window.location.pathname);
  mfMediaLoad(true);
}
```

- [ ] **Step 5: Verifica sintassi JS**

Run: `node --check app/static/js/media_library.js`
Expected: nessun output (sintassi valida)

- [ ] **Step 6: Commit**

```bash
git add app/static/js/media_library.js
git commit -F- <<'EOF'
feat(media): persistenza filtri in URL + badge conteggio avanzati

Filtri (inclusi section_label/broadcaster) letti da query string
all'avvio e riscritti ad ogni query reset; badge "Filtri avanzati (n)"
sul toggle collassato.
EOF
```

---

### Task 5: i18n — chiavi `media.filter.*`

**Files:**
- Modify: `app/static/js/i18n.js` (in coda al blocco `media.*`, dopo la riga con `media.bulkExport` circa riga 88)

**Interfaces:**
- Consumes: nessuno.
- Produces: chiavi `media.filter.advanced`, `media.filter.groupDelivery`, `media.filter.search_placeholder`, `media.filter.section_label`, `media.filter.broadcaster`, `media.filter.active_count` — usate da `data-i18n` in Task 3 e da `mfT()` in Task 4.

- [ ] **Step 1: Aggiungi le chiavi**

In `app/static/js/i18n.js`, dopo l'ultima riga `media.*` esistente (`media.bulkExport`), aggiungi:

```javascript
  'media.filter.advanced':      {it: 'Filtri avanzati', en: 'Advanced filters', fr: 'Filtres avancés', de: 'Erweiterte Filter', es: 'Filtros avanzados'},
  'media.filter.groupDelivery': {it: 'Consegna', en: 'Delivery', fr: 'Livraison', de: 'Lieferung', es: 'Entrega'},
  'media.filter.section_label': {it: 'Categoria consegna', en: 'Delivery category', fr: 'Catégorie de livraison', de: 'Lieferkategorie', es: 'Categoría de entrega'},
  'media.filter.broadcaster':   {it: 'Broadcaster', en: 'Broadcaster', fr: 'Diffuseur', de: 'Sender', es: 'Emisora'},
  'media.filter.active_count':  {it: '{n} attivi', en: '{n} active', fr: '{n} actifs', de: '{n} aktiv', es: '{n} activos'},
```

- [ ] **Step 2: Verifica sintassi JS**

Run: `node --check app/static/js/i18n.js`
Expected: nessun output (sintassi valida)

- [ ] **Step 3: Verifica visiva manuale (grep coerenza data-i18n ↔ chiavi)**

Run: `grep -o 'data-i18n="media\.filter\.[a-zA-Z_]*"' app/templates/pages/media_library.html | sort -u`
Expected: ogni chiave stampata (`media.filter.advanced`, `media.filter.groupDelivery`, `media.filter.section_label`, `media.filter.broadcaster`) deve comparire anche in `i18n.js` — verifica manuale incrociando con l'output dello Step 1.

- [ ] **Step 4: Commit**

```bash
git add app/static/js/i18n.js
git commit -F- <<'EOF'
i18n(media): chiavi media.filter.* in 5 lingue

Filtri avanzati/Consegna/Categoria consegna/Broadcaster/badge conteggio.
EOF
```

---

### Task 6: Cache-buster bump + smoke Playwright Fase 1

**Files:**
- Modify: `app/main.py:2441` (`app.version`)

**Interfaces:**
- Consumes: nessuno.
- Produces: `?v={{ app_version }}` aggiornato su `media_library.html` (Jinja legge `templates.env.globals["app_version"] = app.version`, riga 2537).

- [ ] **Step 1: Bump versione**

In `app/main.py` riga 2441, cambia:

```python
app = FastAPI(title="Claqo", version="3.5.0-alpha.172.267", lifespan=lifespan)
```

(da `3.5.0-alpha.172.266` — incrementa l'ultimo numero di build)

- [ ] **Step 2: Riavvia l'app senza reload (Jinja su OneDrive non ricarica a runtime)**

Run: `pkill -f "uvicorn app.main:app" 2>/dev/null; sleep 1; uvicorn app.main:app --host 127.0.0.1 --port 8000 &`
Expected: log di avvio uvicorn senza errori, `Application startup complete.`

- [ ] **Step 3: Smoke Playwright manuale**

Usa `mcp__plugin_playwright_playwright__browser_navigate` verso `http://127.0.0.1:8000/media`, poi:
1. `browser_snapshot` — verifica presenza campo ricerca in cima e `<details>` "Filtri avanzati" chiuso.
2. `browser_click` sul `<summary>` "Filtri avanzati" — verifica che si espanda e mostri i dropdown, incluso "Categoria consegna"/"Broadcaster".
3. `browser_select_option` su `media-f-broadcaster` con un valore del seed demo (es. una voce presente in `filter_options` — verificare con `browser_evaluate` se la lista è vuota su DB demo fresco: in tal caso creare via `seed_demo.py` un `JobDeliverable` con `section_label`+`delivery_template_id` prima dello smoke, oppure annotare il gap se il seed non lo copre ancora).
4. Verifica che la tabella si restringa e il badge "Filtri avanzati (1)" compaia quando il pannello viene ri-collassato.
5. `browser_console_messages` — verifica 0 errori JS.

Expected: nessun errore console, filtro applicato, badge coerente.

- [ ] **Step 4: Commit**

```bash
git add app/main.py
git commit -F- <<'EOF'
chore(media): bump versione a 3.5.0-alpha.172.267 (cache-buster Fase 1)
EOF
```

---

## Fase 2 — Viste multiple con raggruppamento

> **Nota di implementazione (scostamento dalla spec, motivato)**: la spec (righe 155-165) suggerisce una "query di aggregazione separata" per calcolare `groups` sull'intero filtro. L'architettura reale di `list_assets` fonde già Asset+PhysicalAsset in Python (non un'unica query SQL, vedi righe 215-284) e già materializza l'intero risultato filtrato quando i filtri sono "derivati" (`fetch=None`, riga 236). Questo piano riusa lo stesso meccanismo: quando `group_by` è attivo, si forza `fetch=None` (materializzazione completa, non solo `offset+limit`) e si aggregano i `groups` in Python sull'intero `built` **prima** del taglio di paginazione — rispettando il vincolo "conteggi sull'intero filtro, non sulla pagina" senza introdurre una seconda query SQL parallela su un modello dati che non supporta un `GROUP BY` unificato cross-natura in modo naturale.

### Task 7: Backend — `list_assets(..., group_by=...)` produce `groups`

**Files:**
- Modify: `app/services/media_library.py:215-284` (`list_assets`)
- Test: `tests/test_media_library.py`

**Interfaces:**
- Consumes: `row["project"]`, `row["client"]`, `row["section_label"]`, `row["broadcaster"]`, `row["size_bytes"]` (tutti già presenti sulle righe da Task 1 e dal codice esistente).
- Produces: `list_assets(db, user, filters, *, offset=0, limit=50, group_by=None) -> dict` con chiave aggiuntiva `"groups": list[{"key": Any, "label": str, "count": int, "size_bytes_total": int}] | None` (None se `group_by` non è valorizzato — nessuna regressione per i chiamanti esistenti). `group_by` accetta `"project" | "client" | "section_label" | "broadcaster"`; valore non riconosciuto → trattato come `None` (nessun raggruppamento, nessun errore).

- [ ] **Step 1: Scrivi i test falliti**

Aggiungi in `tests/test_media_library.py`, in coda (nuova sezione):

```python
# ── Fase 2 (redesign) — group_by ────────────────────────────────────────────

def test_group_by_none_no_regression(ctx):
    db, admin = ctx["db"], ctx["admin"]
    out = media_library.list_assets(db, admin, {})
    assert out.get("groups") is None


def test_group_by_section_label_counts_on_full_filter_not_page(ctx):
    db, admin = ctx["db"], ctx["admin"]
    out = media_library.list_assets(db, admin, {}, offset=0, limit=1, group_by="section_label")
    assert len(out["rows"]) == 1          # pagina tagliata a 1
    groups = {g["key"]: g for g in out["groups"]}
    assert "SKY" in groups
    assert groups["SKY"]["count"] == 1    # solo a.mov ha section_label SKY
    assert None in groups                 # b.wav + fisici senza consegna finiscono nel gruppo "senza consegna"


def test_group_by_project_counts(ctx):
    db, admin, project = ctx["db"], ctx["admin"], ctx["project"]
    out = media_library.list_assets(db, admin, {}, group_by="project")
    groups = {g["key"]: g for g in out["groups"]}
    assert project.id in groups
    assert groups[project.id]["count"] == 4   # 2 digital confirmed + 2 physical attivi, stesso progetto
    assert groups[project.id]["label"] == project.code


def test_group_by_rows_contiguous_per_group(ctx):
    db, admin = ctx["db"], ctx["admin"]
    out = media_library.list_assets(db, admin, {}, group_by="broadcaster")
    keys_seen = [r.get("broadcaster") for r in out["rows"]]
    # nessuna intercalazione: una volta cambiato gruppo non si torna indietro
    seen_so_far = []
    for k in keys_seen:
        if k not in seen_so_far:
            seen_so_far.append(k)
        else:
            assert seen_so_far[-1] == k, f"gruppo {k} non contiguo: {keys_seen}"
```

- [ ] **Step 2: Esegui i test e verifica che falliscano**

Run: `pytest tests/test_media_library.py -k "group_by" -v`
Expected: FAIL — `out.get("groups")` è sempre `None` / `KeyError` su `out["groups"]` per gli altri test (chiave assente perché `list_assets` non accetta ancora `group_by`)

- [ ] **Step 3: Implementa `group_by` in `list_assets`**

Sostituisci l'intera funzione `list_assets` (righe 215-284) con:

```python
_GROUP_LABELS = {"project": "—", "client": "—", "section_label": "—", "broadcaster": "—"}


def _group_key_label(r: dict, group_by: str):
    if group_by == "project":
        return (r["project"]["id"], r["project"]["code"] or r["project"]["title"]) if r["project"] else (None, "—")
    if group_by == "client":
        return (r["client"]["id"], r["client"]["name"]) if r["client"] else (None, "—")
    if group_by == "section_label":
        v = r.get("section_label")
        return (v, v) if v else (None, "—")
    if group_by == "broadcaster":
        v = r.get("broadcaster")
        return (v, v) if v else (None, "—")
    return (None, "—")


def list_assets(db: Session, user, filters: dict, *, offset: int = 0, limit: int = 50,
                group_by: Optional[str] = None) -> dict:
    """Fonde asset digitali (Asset) e fisici (PhysicalAsset) in un unico elenco
    ordinato per created_at DESC. Paginazione best-effort cross-natura: si
    materializzano fino a offset+limit righe per natura, poi si fonde e si
    taglia la finestra. `total` = conteggio combinato reale delle due nature.

    `group_by` (Fase 2 redesign): se valorizzato ("project"|"client"|
    "section_label"|"broadcaster"), forza la materializzazione completa del
    filtro (come i filtri derivati) e ritorna anche `groups`: conteggio +
    size totale per gruppo calcolati sull'INTERO risultato filtrato, non
    sulla sola pagina caricata. Le righe della pagina restano ordinate in
    modo che righe dello stesso gruppo siano contigue."""
    f = filters or {}
    limit = max(1, min(200, int(limit)))
    nature = f.get("nature")
    total = 0
    built: list[tuple] = []

    digital_only = any(f.get(k) for k in _DIGITAL_ONLY_FILTERS)
    physical_only = any(f.get(k) for k in _PHYSICAL_ONLY_FILTERS)
    want_digital = nature in (None, "", "digital") and not physical_only
    want_physical = nature in (None, "", "physical") and not digital_only

    derived = any(f.get(k) for k in ("linked_to_delivery", "delivery_status", "department_id",
                                      "section_label", "broadcaster"))
    group_by = group_by if group_by in ("project", "client", "section_label", "broadcaster") else None
    force_full = derived or bool(group_by)
    fetch = None if force_full else (offset + limit)

    if want_digital:
        dq = _digital_query(db, user, f)
        total += dq.count()
        aq = dq.order_by(Asset.created_at.desc())
        if fetch is not None:
            aq = aq.limit(fetch)
        for a in aq.all():
            project = db.get(Project, a.project_id) if a.project_id else None
            client = db.get(Client, project.client_id) if (project and project.client_id) else None
            row = row_from_asset(a, project=project, client=client)
            (row["linked_to_delivery"], row["delivery_status"], row["department"],
             row["section_label"], row["broadcaster"]) = _delivery_info(db, asset_id=a.id)
            built.append((a.created_at, row))

    if want_physical:
        pq = _physical_query(db, user, f)
        total += pq.count()
        pqq = pq.order_by(PhysicalAsset.created_at.desc())
        if fetch is not None:
            pqq = pqq.limit(fetch)
        for pa in pqq.all():
            project = db.get(Project, pa.project_id) if pa.project_id else None
            client = db.get(Client, project.client_id) if (project and project.client_id) else None
            row = row_from_physical(pa, project=project, client=client)
            (row["linked_to_delivery"], row["delivery_status"], row["department"],
             row["section_label"], row["broadcaster"]) = _delivery_info(db, physical_asset_id=pa.id)
            built.append((pa.created_at, row))

    if derived:
        def _keep(r):
            ld = f.get("linked_to_delivery")
            if ld == "yes" and not r["linked_to_delivery"]:
                return False
            if ld == "no" and r["linked_to_delivery"]:
                return False
            if f.get("delivery_status") and r["delivery_status"] != f["delivery_status"]:
                return False
            if f.get("department_id") and (
                    not r["department"] or r["department"]["id"] != int(f["department_id"])):
                return False
            if f.get("section_label") and r.get("section_label") != f["section_label"]:
                return False
            if f.get("broadcaster") and r.get("broadcaster") != f["broadcaster"]:
                return False
            return True
        built = [(ts, r) for ts, r in built if _keep(r)]

    groups = None
    if group_by:
        groups_map: dict = {}
        for _, r in built:
            key, label = _group_key_label(r, group_by)
            g = groups_map.setdefault(key, {"key": key, "label": label, "count": 0, "size_bytes_total": 0})
            g["count"] += 1
            g["size_bytes_total"] += r["size_bytes"] or 0
        groups = sorted(groups_map.values(), key=lambda g: (g["label"] or "").lower())
        # Righe contigue per gruppo: raggruppa in "chunk" nell'ordine di
        # `groups` (alfabetico per label), e dentro ogni chunk ordina per
        # created_at DESC come nella vista non raggruppata.
        grouped_chunks: dict = {}
        for ts, r in built:
            grouped_chunks.setdefault(_group_key_label(r, group_by)[1], []).append((ts, r))
        ordered_labels = [g["label"] for g in groups]
        built = []
        for label in ordered_labels:
            chunk = grouped_chunks.get(label, [])
            chunk.sort(key=lambda t: (t[0] or datetime.min), reverse=True)
            built.extend(chunk)
    else:
        built.sort(key=lambda t: (t[0] or datetime.min), reverse=True)

    page = [r for _, r in built[offset:offset + limit]]
    next_offset = offset + limit if (offset + limit) < len(built) else None
    return {"rows": page, "total": total, "next_offset": next_offset, "groups": groups}
```

- [ ] **Step 4: Esegui i test e verifica che passino**

Run: `pytest tests/test_media_library.py -v`
Expected: PASS (tutti, inclusi i 4 nuovi test `group_by` e i preesistenti che ora ricevono `groups: None` senza rompersi)

- [ ] **Step 5: Commit**

```bash
git add app/services/media_library.py tests/test_media_library.py
git commit -F- <<'EOF'
feat(media): list_assets(group_by=...) produce groups su tutto il filtro

group_by in project|client|section_label|broadcaster forza la
materializzazione completa (come i filtri derivati) cosi' i conteggi
di groups riflettono l'intero risultato filtrato, non solo la pagina.
Righe della pagina riordinate per gruppo contiguo.
EOF
```

---

### Task 8: Router — `group_by` su `GET /media/api/assets`

**Files:**
- Modify: `app/routers/media.py:38-42` (`media_assets`)
- Test: `tests/test_media_api.py`

**Interfaces:**
- Consumes: `media_library.list_assets(db, user, filters, offset=offset, limit=limit, group_by=group_by)` (Task 7).
- Produces: nessuna nuova funzione — solo query param `group_by: str = None` sull'endpoint esistente.

- [ ] **Step 1: Scrivi il test fallito**

Aggiungi in `tests/test_media_api.py`, dopo `test_assets_api_passes_section_label_and_broadcaster` (Task 1 Step 5):

```python
def test_assets_api_passes_group_by(client, monkeypatch):
    c, s = client
    import app.routers.media as m
    captured = {}
    def _fake(db, u, f, **k):
        captured.update(k)
        return {"rows": [], "total": 0, "next_offset": None, "groups": []}
    monkeypatch.setattr(m.media_library, "list_assets", _fake)
    r = c.get("/media/api/assets?group_by=broadcaster")
    assert r.status_code == 200
    assert captured.get("group_by") == "broadcaster"
    assert r.json()["groups"] == []
```

- [ ] **Step 2: Esegui il test e verifica che fallisca**

Run: `pytest tests/test_media_api.py -k passes_group_by -v`
Expected: FAIL — `captured.get("group_by")` è `None` (l'endpoint non passa ancora il parametro)

- [ ] **Step 3: Implementa**

In `app/routers/media.py`, sostituisci `media_assets` (righe 38-42):

```python
@router.get("/api/assets")
async def media_assets(request: Request, user=_Gate, db: Session = Depends(get_db),
                       offset: int = 0, limit: int = 50, group_by: str = None):
    filters = {k: v for k, v in request.query_params.items() if k in _FILTER_KEYS and v}
    return media_library.list_assets(db, user, filters, offset=offset, limit=limit, group_by=group_by)
```

- [ ] **Step 4: Esegui il test e verifica che passi**

Run: `pytest tests/test_media_api.py -v`
Expected: PASS (tutti)

- [ ] **Step 5: Commit**

```bash
git add app/routers/media.py tests/test_media_api.py
git commit -F- <<'EOF'
feat(media): GET /media/api/assets accetta group_by opzionale
EOF
```

---

### Task 9: Frontend — dropdown "Raggruppa per" + render header collassabili

**Files:**
- Modify: `app/templates/pages/media_library.html` (toolbar sopra la tabella)
- Modify: `app/static/js/media_library.js` (`mfMediaCollectFilters`, `mfMediaLoad`, `_mediaRenderRows`, nuova funzione render gruppi)

**Interfaces:**
- Consumes: `out.groups` (Task 7/8).
- Produces: `mfMediaGroupBy` (select DOM id), `_mediaCollapsedGroups: Set<string>` (stato in-memory sessione pagina), `_mediaRenderGrouped(rows, groups)`.

- [ ] **Step 1: Aggiungi il dropdown "Raggruppa per" in `media_library.html`**

Nel blocco `<div style="display:flex;gap:14px;align-items:flex-start;">` (che contiene la card tabella), subito prima di `<div class="card" style="flex:1;min-width:0;">` (apertura tabella), aggiungi una toolbar:

```html
<div class="card mb-2" style="padding:8px 14px;display:flex;align-items:center;gap:10px;">
  <label class="text-sm" style="display:flex;align-items:center;gap:6px;">
    <span data-i18n="media.group.label">Raggruppa per</span>
    <select id="media-groupby" class="form-select" onchange="mfMediaLoad(true)">
      <option value="" data-i18n="media.group.none">Nessuno</option>
      <option value="project" data-i18n="media.group.project">Progetto</option>
      <option value="client" data-i18n="media.group.client">Cliente</option>
      <option value="section_label" data-i18n="media.group.section_label">Consegna</option>
      <option value="broadcaster" data-i18n="media.group.broadcaster">Broadcaster</option>
    </select>
  </label>
</div>
```

- [ ] **Step 2: Leggi `group_by` nella query e passa `groups` al render**

In `app/static/js/media_library.js`, modifica `mfMediaLoad` per includere `group_by` nella query e passare `out.groups` al render. Sostituisci il corpo (dopo le modifiche di Task 4 Step 3):

```javascript
async function mfMediaLoad(reset) {
  if (reset) { _mediaOffset = 0; document.getElementById('media-tbody').innerHTML = ''; }
  const f = mfMediaCollectFilters();
  if (reset) { _mediaFiltersToUrl(f); _mediaUpdateAdvancedBadge(f); }
  const params = new URLSearchParams(f);
  params.set('offset', _mediaOffset);
  params.set('limit', _mediaLimit);
  const groupBy = document.getElementById('media-groupby');
  if (groupBy && groupBy.value) params.set('group_by', groupBy.value);
  let out;
  try {
    out = await api('GET', '/media/api/assets?' + params.toString());
  } catch (e) { console.error('media load', e); toast(mfT('media.loadError'), 'error'); return; }

  const rows = out.rows || [];
  rows.forEach(r => { _mediaRowIndex[_mediaKey(r)] = r; });
  if (out.groups) {
    _mediaRenderGrouped(rows, out.groups, reset);
  } else {
    _mediaRenderRows(rows, reset);
  }

  document.getElementById('media-count').textContent =
    (out.total != null ? out.total : rows.length) + ' ' + mfT('media.items');
  const more = document.getElementById('media-loadmore');
  if (out.next_offset != null) { _mediaOffset = out.next_offset; more.style.display = ''; }
  else { more.style.display = 'none'; }

  const tbody = document.getElementById('media-tbody');
  document.getElementById('media-empty').style.display = tbody.children.length ? 'none' : '';
  mfMediaSyncBar();
}
```

- [ ] **Step 3: Aggiungi `_mediaRenderGrouped` e stato collapse**

Dopo la funzione `_mediaRenderRows` esistente (dopo la riga `tbody.insertAdjacentHTML('beforeend', html);` + chiusura funzione), aggiungi:

```javascript
let _mediaCollapsedGroups = new Set();

function _mediaGroupRowHtml(r) {
  // Riusa la stessa struttura riga di _mediaRenderRows ma richiamabile per gruppo.
  const key = _mediaKey(r);
  const proj = r.project ? (r.project.code || r.project.title || '') : '';
  const cli = r.client ? r.client.name : '';
  const projCli = [proj, cli].filter(Boolean).map(escapeHtml).join(' · ') || '<span class="text-muted">—</span>';
  const type = r.nature === 'digital' ? (r.asset_type || '') : (r.physical_kind ? r.physical_kind.toUpperCase() : '');
  const natLabel = mfT(r.nature === 'digital' ? 'media.digital' : 'media.physical');
  const natIcon = r.nature === 'digital' ? '🎞️' : '📦';
  const storage = r.storage && r.storage.path ? escapeHtml(r.storage.path) : '<span class="text-muted">—</span>';
  const cks = r.checksum ? escapeHtml(String(r.checksum).slice(0, 10)) : '<span class="text-muted">—</span>';
  const checked = _mediaSel.has(key) ? 'checked' : '';
  return `<tr data-key="${escapeHtml(key)}" style="cursor:pointer;">
    <td><input type="checkbox" ${checked} onclick="event.stopPropagation();mfMediaToggleRow('${escapeHtml(key)}',this.checked)"></td>
    <td onclick="mfMediaOpenDetail('${escapeHtml(key)}')">${escapeHtml(r.name || '')}</td>
    <td onclick="mfMediaOpenDetail('${escapeHtml(key)}')">${natIcon} ${escapeHtml(natLabel)}</td>
    <td onclick="mfMediaOpenDetail('${escapeHtml(key)}')">${escapeHtml(type)}</td>
    <td onclick="mfMediaOpenDetail('${escapeHtml(key)}')">${projCli}</td>
    <td onclick="mfMediaOpenDetail('${escapeHtml(key)}')">${_mediaStatusBadge(r)}</td>
    <td onclick="mfMediaOpenDetail('${escapeHtml(key)}')" style="max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${storage}</td>
    <td onclick="mfMediaOpenDetail('${escapeHtml(key)}')"><code style="font-size:11px;">${cks}</code></td>
    <td class="text-right" onclick="mfMediaOpenDetail('${escapeHtml(key)}')">${_mediaFmtSize(r.size_bytes)}</td>
  </tr>`;
}

function _mediaCurrentGroupBy() {
  const el = document.getElementById('media-groupby');
  return el ? el.value : '';
}

// Il backend (Task 7) calcola l'appartenenza gruppo con la stessa logica
// server-side _group_key_label; qui la rispecchiamo lato client sui campi
// già presenti in ogni riga (project/client/section_label/broadcaster),
// usando il group_by correntemente selezionato nel dropdown.
function _mediaRowGroupLabelFor(r, groupBy) {
  if (groupBy === 'project') return r.project ? (r.project.code || r.project.title || '—') : '—';
  if (groupBy === 'client') return r.client ? (r.client.name || '—') : '—';
  if (groupBy === 'section_label') return r.section_label || '—';
  if (groupBy === 'broadcaster') return r.broadcaster || '—';
  return '—';
}

function _mediaRenderGrouped(rows, groups, reset) {
  const tbody = document.getElementById('media-tbody');
  if (reset) tbody.innerHTML = '';
  const groupBy = _mediaCurrentGroupBy();
  const byLabel = {};
  rows.forEach(r => {
    const label = _mediaRowGroupLabelFor(r, groupBy);
    (byLabel[label] = byLabel[label] || []).push(r);
  });
  const html = groups.map(g => {
    const collapsed = _mediaCollapsedGroups.has(g.label);
    const groupRows = byLabel[g.label] || [];
    const summary = mfT('media.group.header_summary')
      .replace('{count}', g.count).replace('{size}', _mediaFmtSize(g.size_bytes_total));
    const rowsHtml = collapsed ? '' : groupRows.map(_mediaGroupRowHtml).join('');
    return `<tr class="media-group-header" style="cursor:pointer;background:rgba(98,114,245,0.05);">
        <td colspan="9" onclick="mfMediaToggleGroup('${escapeHtml(g.label)}')">
          <strong>${collapsed ? '▶' : '▼'} ${escapeHtml(g.label)}</strong>
          <span class="text-muted text-sm"> · ${escapeHtml(summary)}</span></td>
      </tr>${rowsHtml}`;
  }).join('');
  tbody.insertAdjacentHTML('beforeend', html);
}

function mfMediaToggleGroup(label) {
  if (_mediaCollapsedGroups.has(label)) _mediaCollapsedGroups.delete(label);
  else _mediaCollapsedGroups.add(label);
  mfMediaLoad(false);
}
```

Aggiorna anche `mfMediaResetFilters` per azzerare anche `media-groupby` e `_mediaCollapsedGroups`:

```javascript
function mfMediaResetFilters() {
  document.querySelectorAll('.media-filters select').forEach(s => { s.value = ''; });
  document.querySelectorAll('.media-filters input[type=checkbox]').forEach(c => { c.checked = false; });
  const q = document.getElementById('media-q'); if (q) q.value = '';
  const gb = document.getElementById('media-groupby'); if (gb) gb.value = '';
  _mediaCollapsedGroups.clear();
  window.history.replaceState(null, '', window.location.pathname);
  mfMediaLoad(true);
}
```

- [ ] **Step 4: Verifica sintassi JS**

Run: `node --check app/static/js/media_library.js`
Expected: nessun output (sintassi valida)

- [ ] **Step 5: Verifica sintassi Jinja**

Run: `python -c "from jinja2 import Environment, FileSystemLoader; e=Environment(loader=FileSystemLoader('app/templates')); e.get_template('pages/media_library.html')"`
Expected: nessuna eccezione

- [ ] **Step 6: Commit**

```bash
git add app/templates/pages/media_library.html app/static/js/media_library.js
git commit -F- <<'EOF'
feat(media): vista raggruppata (Progetto/Cliente/Consegna/Broadcaster)

Dropdown "Raggruppa per" + header collassabili con conteggio/size sul
filtro intero. Stato collapse in memoria per sessione pagina (non
persistito). Select-all resta "seleziona pagina", non rispetta i
gruppi collassati (semplificazione concordata in spec).
EOF
```

---

### Task 10: i18n — chiavi `media.group.*`

**Files:**
- Modify: `app/static/js/i18n.js`

**Interfaces:**
- Consumes: nessuno.
- Produces: chiavi `media.group.label`, `media.group.none`, `media.group.project`, `media.group.client`, `media.group.section_label`, `media.group.broadcaster`, `media.group.header_summary`.

- [ ] **Step 1: Aggiungi le chiavi**

In `app/static/js/i18n.js`, dopo le chiavi `media.filter.*` aggiunte in Task 5, aggiungi:

```javascript
  'media.group.label':           {it: 'Raggruppa per', en: 'Group by', fr: 'Grouper par', de: 'Gruppieren nach', es: 'Agrupar por'},
  'media.group.none':            {it: 'Nessuno', en: 'None', fr: 'Aucun', de: 'Keine', es: 'Ninguno'},
  'media.group.project':         {it: 'Progetto', en: 'Project', fr: 'Projet', de: 'Projekt', es: 'Proyecto'},
  'media.group.client':          {it: 'Cliente', en: 'Client', fr: 'Client', de: 'Kunde', es: 'Cliente'},
  'media.group.section_label':   {it: 'Consegna', en: 'Delivery', fr: 'Livraison', de: 'Lieferung', es: 'Entrega'},
  'media.group.broadcaster':     {it: 'Broadcaster', en: 'Broadcaster', fr: 'Diffuseur', de: 'Sender', es: 'Emisora'},
  'media.group.header_summary':  {it: '{count} asset · {size}', en: '{count} assets · {size}', fr: '{count} actifs · {size}', de: '{count} Assets · {size}', es: '{count} activos · {size}'},
```

- [ ] **Step 2: Verifica sintassi JS**

Run: `node --check app/static/js/i18n.js`
Expected: nessun output

- [ ] **Step 3: Commit**

```bash
git add app/static/js/i18n.js
git commit -F- <<'EOF'
i18n(media): chiavi media.group.* in 5 lingue
EOF
```

---

### Task 11: Cache-buster bump + smoke Playwright Fase 2

**Files:**
- Modify: `app/main.py:2441`

- [ ] **Step 1: Bump versione**

```python
app = FastAPI(title="Claqo", version="3.5.0-alpha.172.268", lifespan=lifespan)
```

- [ ] **Step 2: Riavvia l'app**

Run: `pkill -f "uvicorn app.main:app" 2>/dev/null; sleep 1; uvicorn app.main:app --host 127.0.0.1 --port 8000 &`
Expected: `Application startup complete.`

- [ ] **Step 3: Smoke Playwright manuale**

1. `browser_navigate` a `http://127.0.0.1:8000/media`.
2. `browser_select_option` su `media-groupby` → "Progetto": verifica header con conteggi plausibili.
3. `browser_click` su un header di gruppo → righe nascoste, contatore header invariato.
4. Torna a "Nessuno" → lista piatta come prima.
5. `browser_console_messages` — 0 errori.

Expected: comportamento come sopra, nessun errore console.

- [ ] **Step 4: Commit**

```bash
git add app/main.py
git commit -F- <<'EOF'
chore(media): bump versione a 3.5.0-alpha.172.268 (cache-buster Fase 2)
EOF
```

---

## Fase 3 — Modal gestione allargato (dettaglio + Associa)

### Task 12: Backend — `asset_detail`/`_deliverables_list` espone `section_label`/`broadcaster` per deliverable

**Files:**
- Modify: `app/services/media_library.py:352-364` (`_deliverables_list`)
- Test: `tests/test_media_library.py`

**Interfaces:**
- Consumes: `DeliveryTemplate` (già importato Task 1), `JobDeliverable.section_label`/`delivery_template_id`.
- Produces: ogni elemento di `asset_detail(...)["deliverables"]` ha ora anche `"section_label": str|None` e `"broadcaster": str|None`.

- [ ] **Step 1: Scrivi il test fallito**

Aggiungi in `tests/test_media_library.py`, dopo `test_asset_detail_digital`:

```python
def test_asset_detail_deliverable_has_section_and_broadcaster(ctx):
    db, admin = ctx["db"], ctx["admin"]
    d = media_library.asset_detail(db, admin, "digital", ctx["a_mov"].id)
    dl = d["deliverables"][0]
    assert dl["section_label"] == "SKY"
    assert dl["broadcaster"] == "Sky"


def test_asset_detail_deliverable_no_template_broadcaster_none(ctx):
    db, admin = ctx["db"], ctx["admin"]
    # b_wav non ha alcun deliverable collegato: lista vuota, nessun crash.
    d = media_library.asset_detail(db, admin, "digital", ctx["b_wav"].id)
    assert d["deliverables"] == []
```

- [ ] **Step 2: Esegui i test e verifica che falliscano**

Run: `pytest tests/test_media_library.py -k "deliverable_has_section_and_broadcaster or deliverable_no_template" -v`
Expected: FAIL — `KeyError: 'section_label'` sul primo test (chiave assente dal dict deliverable)

- [ ] **Step 3: Implementa**

In `app/services/media_library.py`, sostituisci `_deliverables_list` (righe 352-364):

```python
def _deliverables_list(db, *, asset_id=None, physical_asset_id=None) -> list:
    col = (DeliverableAsset.asset_id == asset_id) if asset_id \
        else (DeliverableAsset.physical_asset_id == physical_asset_id)
    out = []
    for ln in db.query(DeliverableAsset).filter(col).all():
        jd = db.get(JobDeliverable, ln.job_deliverable_id)
        if not jd:
            continue
        broadcaster = None
        if jd.delivery_template_id:
            tmpl = db.get(DeliveryTemplate, jd.delivery_template_id)
            broadcaster = tmpl.broadcaster if tmpl else None
        out.append({"id": jd.id, "job": jd.name,
                    "status": getattr(jd.status, "value", None) or str(jd.status),
                    "source": ln.source,
                    "superseded": ln.superseded_at is not None,
                    "section_label": jd.section_label,
                    "broadcaster": broadcaster})
    return out
```

- [ ] **Step 4: Esegui i test e verifica che passino**

Run: `pytest tests/test_media_library.py -v`
Expected: PASS (tutti)

- [ ] **Step 5: Commit**

```bash
git add app/services/media_library.py tests/test_media_library.py
git commit -F- <<'EOF'
feat(media): asset_detail deliverables espone section_label/broadcaster

Estensione minima del serializer per la sezione "Consegne collegate"
del nuovo modal dettaglio (Fase 3).
EOF
```

---

### Task 13: Frontend — modal dettaglio allargato a sezioni (sostituisce il pannello 360px)

**Files:**
- Modify: `app/templates/pages/media_library.html` (sostituisce `#media-detail`)
- Modify: `app/static/js/media_library.js` (`mfMediaOpenDetail`, `mfMediaCloseDetail`)

**Interfaces:**
- Consumes: `GET /media/api/asset/{nature}/{id}` (invariato, Fase A), ora con `deliverables[].section_label`/`.broadcaster` (Task 12).
- Produces: modal `#media-detail-modal` (id nuovo), funzioni `mfMediaOpenDetail(key)` (comportamento cambiato: apre modal invece di sidebar) e `mfMediaCloseDetail()` (ora `closeModal('media-detail-modal')`).

- [ ] **Step 1: Sostituisci il pannello laterale con un modal in `media_library.html`**

Rimuovi il blocco (righe 118-124 nell'originale, il `<div id="media-detail" ...>`):

```html
  <div id="media-detail" class="card" style="width:360px;flex:none;display:none;padding:14px;">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
      <strong data-i18n="media.detail">Dettaglio</strong>
      <button class="btn btn-secondary btn-sm" onclick="mfMediaCloseDetail()">✕</button>
    </div>
    <div id="media-detail-body"></div>
  </div>
```

e sostituiscilo (il resto del wrapper flex resta con solo la card tabella dentro, `flex:1;min-width:0;` invariata). Aggiungi in coda al file, subito prima del blocco `<!-- Modal Associa / Scollega (Fase B) -->`, il nuovo modal:

```html
<!-- Modal dettaglio ampio (Fase 3 redesign — sostituisce il pannello 360px) -->
<div id="media-detail-modal" class="modal-overlay">
  <div class="modal" style="max-width:760px;width:92vw;">
    <div class="modal-header">
      <strong id="media-detail-title" data-i18n="media.detail">Dettaglio</strong>
      <button class="btn btn-ghost btn-icon" onclick="closeModal('media-detail-modal')">✕</button>
    </div>
    <div class="modal-body" id="media-detail-body" style="max-height:70vh;overflow-y:auto;"></div>
    <div class="modal-footer">
      <button class="btn btn-secondary" onclick="closeModal('media-detail-modal')" data-i18n="media.close">Chiudi</button>
    </div>
  </div>
</div>
```

- [ ] **Step 2: Riscrivi `mfMediaOpenDetail`/`mfMediaCloseDetail` a sezioni in `media_library.js`**

Sostituisci le funzioni (righe 173-208 dell'originale, `mfMediaOpenDetail` + `mfMediaCloseDetail`):

```javascript
async function mfMediaOpenDetail(key) {
  const r = _mediaRowIndex[key];
  if (!r) return;
  let d;
  try { d = await api('GET', `/media/api/asset/${r.nature}/${r.id}`); }
  catch (e) { toast(mfT('media.loadError'), 'error'); return; }

  document.getElementById('media-detail-title').textContent = d.name || '';
  const body = document.getElementById('media-detail-body');

  const section = (titleKey, html) => `
    <div style="margin-bottom:16px;">
      <div class="text-sm text-muted" style="font-weight:600;margin-bottom:6px;text-transform:uppercase;letter-spacing:.03em;">${escapeHtml(mfT(titleKey))}</div>
      ${html}
    </div>`;
  const kv = (label, val) =>
    `<div style="margin-bottom:6px;"><span class="text-muted text-sm">${escapeHtml(label)}</span><br>${val}</div>`;

  const anagrafica = [
    kv(mfT('media.colName'), `<strong>${escapeHtml(d.name || '')}</strong>`),
    kv(mfT('media.nature'), escapeHtml(mfT(d.nature === 'digital' ? 'media.digital' : 'media.physical'))),
    d.project ? kv(mfT('media.fltProject'), escapeHtml((d.project.code || '') + ' ' + (d.project.title || ''))) : '',
    d.client ? kv(mfT('media.fltClient'), escapeHtml(d.client.name)) : '',
    d.department ? kv(mfT('media.fltDepartment'), escapeHtml(d.department.name)) : '',
    kv(mfT('media.detail.flags'),
      [d.flags?.internal_archive ? mfT('media.fltArchive') : '', d.flags?.delivered_external ? mfT('media.fltDelivered') : '']
        .filter(Boolean).map(escapeHtml).join(' · ') || '—'),
  ].join('');

  const techRows = d.tech_specs_json ? [
    ['resolution', d.tech && d.tech.resolution], ['codec', d.tech && d.tech.codec],
    ['frame_rate', d.tech && d.tech.frame_rate], ['hdr', d.tech && d.tech.hdr],
  ].filter(([, v]) => v) : [];
  const tecnico = techRows.length
    ? `<table style="width:100%;"><tbody>${techRows.map(([k, v]) =>
        `<tr><td class="text-muted text-sm" style="padding:2px 8px 2px 0;">${escapeHtml(mfT('media.detail.tech_' + k))}</td><td>${escapeHtml(String(v))}</td></tr>`).join('')}</tbody></table>`
    : `<span class="text-muted text-sm">${escapeHtml(mfT('media.assoc.no_preview'))}</span>`;

  const consegne = (Array.isArray(d.deliverables) && d.deliverables.length)
    ? `<table style="width:100%;"><tbody>${d.deliverables.map(x => `
        <tr style="${x.superseded ? 'text-decoration:line-through;opacity:.6;' : ''}">
          <td>${escapeHtml(x.job || '')}</td>
          <td><em>${escapeHtml(x.status || '')}</em></td>
          <td>${escapeHtml(x.section_label || '—')}</td>
          <td>${escapeHtml(x.broadcaster || '—')}</td>
          <td>${x.superseded ? '<span class="badge">' + escapeHtml(mfT('media.superseded')) + '</span>' : ''}</td>
        </tr>`).join('')}</tbody></table>`
    : `<span class="text-muted text-sm">—</span>`;

  const storage = [
    d.storage && d.storage.path ? kv(mfT('media.storage'), `<code style="font-size:11px;word-break:break-all;">${escapeHtml(d.storage.path)}</code>`) : '',
    d.checksum ? kv(mfT('media.checksum'), `<code style="font-size:11px;word-break:break-all;">${escapeHtml(d.checksum)}</code>`) : '',
    kv(mfT('media.size'), _mediaFmtSize(d.size_bytes)),
    d.created_at ? kv(mfT('media.detail.created_at'), escapeHtml(new Date(d.created_at).toLocaleString())) : '',
  ].join('');

  body.innerHTML =
    section('media.detail.section_anagrafica', anagrafica) +
    section('media.detail.section_tech', tecnico) +
    section('media.detail.section_deliveries', consegne) +
    section('media.detail.section_storage', storage);

  openModal('media-detail-modal');
}

function mfMediaCloseDetail() {
  closeModal('media-detail-modal');
}
```

- [ ] **Step 3: Verifica sintassi**

Run: `node --check app/static/js/media_library.js`
Expected: nessun output

Run: `python -c "from jinja2 import Environment, FileSystemLoader; e=Environment(loader=FileSystemLoader('app/templates')); e.get_template('pages/media_library.html')"`
Expected: nessuna eccezione

- [ ] **Step 4: Commit**

```bash
git add app/templates/pages/media_library.html app/static/js/media_library.js
git commit -F- <<'EOF'
feat(media): modal dettaglio ampio a 4 sezioni sostituisce sidebar 360px

Anagrafica / Tecnico / Consegne collegate (con section_label/
broadcaster) / Storage. Click riga apre modal invece di pannello
laterale.
EOF
```

---

### Task 14: Frontend — modal Associa allargato + tabella asset selezionati

**Files:**
- Modify: `app/templates/pages/media_library.html` (`#media-assoc-modal`)
- Modify: `app/static/js/media_library.js` (`_mediaOpenAssocModal`)

**Interfaces:**
- Consumes: `_mediaSelItems()`, `_mediaRowIndex` (già esistenti, Fase B).
- Produces: nessuna nuova funzione pubblica — estende `_mediaOpenAssocModal` esistente con il render della tabella selezione.

- [ ] **Step 1: Allarga il modal e aggiungi il contenitore tabella in `media_library.html`**

Sostituisci l'apertura del modal Associa (blocco `<!-- Modal Associa / Scollega (Fase B) -->`):

```html
<!-- Modal Associa / Scollega -->
<div id="media-assoc-modal" class="modal-overlay">
  <div class="modal" style="max-width:760px;width:92vw;">
    <div class="modal-header">
      <strong id="media-assoc-title" data-i18n="media.assocTitle">Associa a consegna</strong>
      <button class="btn btn-ghost btn-icon" onclick="closeModal('media-assoc-modal')">✕</button>
    </div>
    <div class="modal-body">
      <div class="text-sm text-muted" style="font-weight:600;margin-bottom:6px;" data-i18n="media.assoc.selected_items_table">Asset selezionati</div>
      <div id="media-assoc-selected-table" style="max-height:180px;overflow-y:auto;margin-bottom:14px;"></div>
      <label class="text-sm" data-i18n="media.fltProject">Progetto</label>
      <select id="assoc-project" class="form-select" onchange="mfMediaAssocLoadDeliv()"><option value=""></option></select>
      <label class="text-sm" data-i18n="media.assocSearch">Cerca consegna</label>
      <input type="text" id="assoc-search" class="form-input" oninput="mfMediaAssocDebounced()">
      <label class="text-sm" data-i18n="media.assocDeliverable">Consegna</label>
      <select id="assoc-deliverable" class="form-select"><option value=""></option></select>
      <div id="media-assoc-reason-row">
        <label class="text-sm" data-i18n="media.reason">Motivo (opzionale)</label>
        <input type="text" id="assoc-reason" class="form-input" data-i18n="media.reasonPh" data-i18n-attr="placeholder" placeholder="Es. QC negativo, ri-consegna">
        <p class="text-muted text-sm" data-i18n="media.supersedeWarn">Se la consegna ha già un asset attivo della stessa natura, verrà superseduto (storico mantenuto).</p>
      </div>
    </div>
    <div class="modal-footer">
      <button class="btn btn-secondary" onclick="closeModal('media-assoc-modal')" data-i18n="media.cancel">Annulla</button>
      <button class="btn btn-primary" onclick="mfMediaConfirmAssociate()" data-i18n="media.confirm">Conferma</button>
    </div>
  </div>
</div>
```

- [ ] **Step 2: Popola la tabella selezione in `_mediaOpenAssocModal`**

In `app/static/js/media_library.js`, modifica `_mediaOpenAssocModal` per renderizzare la tabella prima di `openModal(...)`:

```javascript
function _mediaRenderSelectedTable() {
  const container = document.getElementById('media-assoc-selected-table');
  if (!container) return;
  const items = _mediaSelItems().map(it => _mediaRowIndex[it.nature + ':' + it.id]).filter(Boolean);
  if (!items.length) { container.innerHTML = ''; return; }
  const rows = items.map(r => {
    const type = r.nature === 'digital' ? (r.asset_type || '') : (r.physical_kind ? r.physical_kind.toUpperCase() : '');
    const natLabel = mfT(r.nature === 'digital' ? 'media.digital' : 'media.physical');
    return `<tr>
      <td>${escapeHtml(r.name || '')}</td>
      <td>${escapeHtml(natLabel)}</td>
      <td>${escapeHtml(type)}</td>
      <td class="text-right">${_mediaFmtSize(r.size_bytes)}</td>
    </tr>`;
  }).join('');
  container.innerHTML = `<table style="width:100%;"><thead><tr>
      <th class="text-sm text-muted">${escapeHtml(mfT('media.colName'))}</th>
      <th class="text-sm text-muted">${escapeHtml(mfT('media.nature'))}</th>
      <th class="text-sm text-muted">${escapeHtml(mfT('media.type'))}</th>
      <th class="text-sm text-muted text-right">${escapeHtml(mfT('media.size'))}</th>
    </tr></thead><tbody>${rows}</tbody></table>`;
}

async function _mediaOpenAssocModal(mode) {
  if (!_mediaSel.size) { toast(mfT('media.selectFirst'), 'error'); return; }
  _mediaAssocMode = mode;
  document.getElementById('media-assoc-title').textContent =
    mfT(mode === 'unlink' ? 'media.unlinkTitle' : 'media.assocTitle');
  document.getElementById('media-assoc-reason-row').style.display = mode === 'unlink' ? 'none' : '';
  document.getElementById('assoc-reason').value = '';
  document.getElementById('assoc-search').value = '';
  document.getElementById('assoc-project').innerHTML = '<option value=""></option>';
  document.getElementById('assoc-deliverable').innerHTML = '<option value=""></option>';
  _mediaRenderSelectedTable();
  try {
    const opt = await api('GET', '/media/api/filters');
    _mediaFillSelect('assoc-project',
      (opt.projects || []).map(p => ({ v: p.id, t: (p.code ? p.code + ' — ' : '') + (p.title || '') })));
  } catch (e) { console.error('assoc filters', e); }
  openModal('media-assoc-modal');
  mfMediaAssocLoadDeliv();
}
```

Il resto del file (`mfMediaOpenAssociate`, `mfMediaUnlinkPrompt`, `mfMediaAssocLoadDeliv`, `mfMediaConfirmAssociate`) resta invariato — chiamano ancora `_mediaOpenAssocModal` con la stessa firma.

- [ ] **Step 3: Verifica sintassi**

Run: `node --check app/static/js/media_library.js`
Expected: nessun output

Run: `python -c "from jinja2 import Environment, FileSystemLoader; e=Environment(loader=FileSystemLoader('app/templates')); e.get_template('pages/media_library.html')"`
Expected: nessuna eccezione

- [ ] **Step 4: Commit**

```bash
git add app/templates/pages/media_library.html app/static/js/media_library.js
git commit -F- <<'EOF'
feat(media): modal Associa allargato con tabella asset selezionati

max-width 760px + tabella (nome/natura/tipo/dimensione) sopra il
picker consegna, cosi' l'operatore vede esattamente cosa sta per
associare. Anteprima thumbnail non implementata (nice-to-have, spec
la marca non bloccante — nessun servizio di thumbnailing esistente
da riusare).
EOF
```

---

### Task 15: i18n — chiavi `media.detail.*` / `media.assoc.*` / `media.close`

**Files:**
- Modify: `app/static/js/i18n.js`

**Interfaces:**
- Consumes: nessuno.
- Produces: chiavi usate da Task 13/14: `media.detail.section_anagrafica`, `media.detail.section_tech`, `media.detail.section_deliveries`, `media.detail.section_storage`, `media.detail.flags`, `media.detail.tech_resolution`, `media.detail.tech_codec`, `media.detail.tech_frame_rate`, `media.detail.tech_hdr`, `media.detail.created_at`, `media.assoc.selected_items_table`, `media.assoc.no_preview`, `media.close`.

- [ ] **Step 1: Aggiungi le chiavi**

In `app/static/js/i18n.js`, dopo le chiavi `media.group.*` (Task 10), aggiungi:

```javascript
  'media.close':                       {it: 'Chiudi', en: 'Close', fr: 'Fermer', de: 'Schließen', es: 'Cerrar'},
  'media.detail.section_anagrafica':   {it: 'Anagrafica', en: 'Details', fr: 'Détails', de: 'Stammdaten', es: 'Datos'},
  'media.detail.section_tech':         {it: 'Tecnico', en: 'Technical', fr: 'Technique', de: 'Technisch', es: 'Técnico'},
  'media.detail.section_deliveries':   {it: 'Consegne collegate', en: 'Linked deliveries', fr: 'Livraisons liées', de: 'Verknüpfte Lieferungen', es: 'Entregas vinculadas'},
  'media.detail.section_storage':      {it: 'Storage & checksum', en: 'Storage & checksum', fr: 'Stockage & somme de contrôle', de: 'Speicher & Prüfsumme', es: 'Almacenamiento y suma'},
  'media.detail.flags':                {it: 'Flag', en: 'Flags', fr: 'Indicateurs', de: 'Flags', es: 'Indicadores'},
  'media.detail.tech_resolution':      {it: 'Risoluzione', en: 'Resolution', fr: 'Résolution', de: 'Auflösung', es: 'Resolución'},
  'media.detail.tech_codec':           {it: 'Codec', en: 'Codec', fr: 'Codec', de: 'Codec', es: 'Códec'},
  'media.detail.tech_frame_rate':      {it: 'Frame rate', en: 'Frame rate', fr: 'Cadence', de: 'Framerate', es: 'Fotogramas'},
  'media.detail.tech_hdr':             {it: 'HDR', en: 'HDR', fr: 'HDR', de: 'HDR', es: 'HDR'},
  'media.detail.created_at':           {it: 'Creato il', en: 'Created', fr: 'Créé le', de: 'Erstellt am', es: 'Creado'},
  'media.assoc.selected_items_table':  {it: 'Asset selezionati', en: 'Selected assets', fr: 'Actifs sélectionnés', de: 'Ausgewählte Assets', es: 'Activos seleccionados'},
  'media.assoc.no_preview':            {it: 'Nessuna anteprima disponibile', en: 'No preview available', fr: 'Aucun aperçu disponible', de: 'Keine Vorschau verfügbar', es: 'Sin vista previa disponible'},
```

- [ ] **Step 2: Verifica sintassi JS**

Run: `node --check app/static/js/i18n.js`
Expected: nessun output

- [ ] **Step 3: Verifica incrociata chiavi usate ↔ definite**

Run: `grep -oE "mfT\('media\.(detail|assoc)\.[a-zA-Z_]*'\)" app/static/js/media_library.js | sort -u`
Expected: ogni chiave stampata deve avere un corrispondente in `i18n.js` (verifica manuale contro l'elenco dello Step 1); in particolare `media.detail.tech_resolution`/`_codec`/`_frame_rate`/`_hdr` sono costruite dinamicamente come `'media.detail.tech_' + k` in Task 13 — verificare che tutte e 4 le varianti compaiano in questo grep prima di procedere.

- [ ] **Step 4: Commit**

```bash
git add app/static/js/i18n.js
git commit -F- <<'EOF'
i18n(media): chiavi media.detail.*/media.assoc.*/media.close in 5 lingue
EOF
```

---

### Task 16: Cache-buster bump + smoke Playwright Fase 3

**Files:**
- Modify: `app/main.py:2441`

- [ ] **Step 1: Bump versione**

```python
app = FastAPI(title="Claqo", version="3.5.0-alpha.172.269", lifespan=lifespan)
```

- [ ] **Step 2: Riavvia l'app**

Run: `pkill -f "uvicorn app.main:app" 2>/dev/null; sleep 1; uvicorn app.main:app --host 127.0.0.1 --port 8000 &`
Expected: `Application startup complete.`

- [ ] **Step 3: Smoke Playwright manuale**

1. `browser_navigate` a `http://127.0.0.1:8000/media`.
2. Click su una riga → modal dettaglio largo con le 4 sezioni (Anagrafica/Tecnico/Consegne collegate/Storage) popolate; verifica colonne "Consegna"/"Broadcaster" nella tabella deliverables.
3. Seleziona 2+ righe (checkbox) → apri modal Associa → verifica tabella asset selezionati coerente col conteggio in alto.
4. Conferma associazione → toast, reload, badge superseduto invariato da Fase B.
5. `browser_resize` a finestra piccola (es. 480x800) → verifica nessun overflow orizzontale sui due modal.
6. `browser_console_messages` — 0 errori.

Expected: comportamento come sopra.

- [ ] **Step 4: Esegui l'intera suite backend per non-regressione finale**

Run: `pytest tests/test_media_library.py tests/test_media_api.py -v`
Expected: PASS (tutti — copre Fasi 1+2+3)

- [ ] **Step 5: Commit**

```bash
git add app/main.py
git commit -F- <<'EOF'
chore(media): bump versione a 3.5.0-alpha.172.269 (cache-buster Fase 3)
EOF
```

---

## Fase 4 — rinviata

Fase 4 (ingest via browsing filesystem) **non è pianificata in questo documento**. Dipende da due decisioni esplicite che la spec (`docs/superpowers/specs/2026-07-18-media-library-redesign-design.md`, sezione "Rischi / questioni aperte", punti 1 e 3) lascia aperte e che vanno chiuse con Matteo prima di scrivere qualunque piano TDD:

1. **Whitelist root filesystem consentite**: nuova tabella (`AllowedBrowseRoot`) vs riuso di un modello esistente (`StorageVolume`, se copre già root filesystem locali) — da verificare leggendo `storage_admin.py` e il modello volumi in fase di piano dedicato.
2. **`JobCostLine(is_extra=True)` automatico vs proposto**: quando l'ingest crea una nuova `JobDeliverable` non pianificata, se generare subito la riga di costo extra o produrre uno stato intermedio da confermare in cost report (coerenza con "AI propone, utente dispone" applicata anche ad azioni umane con impatto finanziario).

Una volta chiuse queste due decisioni, Fase 4 va pianificata con un documento TDD separato (`docs/superpowers/plans/YYYY-MM-DD-media-library-ingest.md`), che potrà riusare `walk_filesystem` (`app/services/fs_scan.py`), `deliverable_assets.link_asset`/`unlink_asset`, e il flusso refer-to-sales esistente — nessuna di queste dipendenze cambia in base a come si chiudono le due decisioni sopra, quindi Fase 4 resta indipendente da 1-3 e non le blocca.
