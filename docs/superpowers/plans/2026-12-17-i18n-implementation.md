# Internationalization (i18n) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add full bilingual `es`/`en` internationalization (`zeekrmate.i18n`) across the Web UI, FastAPI flash/validation messages, inline JS strings, and Nominatim `Accept-Language` headers while keeping Grafana dashboards and Home Assistant MQTT Discovery entities unchanged.

**Architecture:** JSON translation catalogs (`src/zeekrmate/i18n/locales/es.json` and `en.json`) are packaged via `pyproject.toml`, loaded and cached in `src/zeekrmate/i18n/__init__.py`, injected into Jinja2 templates as `lang` and `t()` via `base_template_context()`, configured via a `<select>` dropdown in `/settings`, auto-detected from `Accept-Language` on `/setup` and `/login`, and read dynamically by `NominatimGeocoder` through a `language_provider` callback bound to `app.state.global_settings_cache`.

**Tech Stack:** Python 3.12, FastAPI, Jinja2, SQLAlchemy 2.0, Pydantic Settings, httpx, pytest, ruff.

---

## File Structure Overview

- **Create:**
  - `src/zeekrmate/i18n/__init__.py` — catalog loader, `SUPPORTED_LANGUAGES`, `normalize_language`, `parse_accept_language`, `translate`.
  - `src/zeekrmate/i18n/locales/es.json` — complete Spanish catalog.
  - `src/zeekrmate/i18n/locales/en.json` — complete English catalog with 1:1 key & placeholder parity.
  - `tests/test_i18n.py` — parity, parser, fallback, bilingual Web UI & Nominatim tests.
- **Modify:**
  - `pyproject.toml` — include `i18n/locales/*.json` in `package-data`.
  - `src/zeekrmate/web/deps.py` — language resolution helpers and `lang`/`t`/`supported_languages` in `base_template_context()`.
  - `src/zeekrmate/web/auth_security.py` — optional `lang` keyword parameter on `validate_new_password`, `validate_http_url`, `parse_finite_decimal`.
  - `src/zeekrmate/locations/geocoder.py` & `src/zeekrmate/web/app.py` — dynamic `Accept-Language` support in `NominatimGeocoder`.
  - `src/zeekrmate/web/routes/{web_auth,settings,backup,dashboard,charges,geofences,auth}.py` — localized route messages & active language resolution.
  - `src/zeekrmate/web/templates/{base,login,setup,index,accounts,charges,settings}.html`, `partials/car_card.html`, `geofences/{list,form}.html` — replace hardcoded Spanish copy with `{{ t(...) }}` and localized JS `I18N` constants.

---

### Task 1: Core `zeekrmate.i18n` Module & Packaging

**Files:**
- Create: `src/zeekrmate/i18n/__init__.py`
- Create: `src/zeekrmate/i18n/locales/es.json`
- Create: `src/zeekrmate/i18n/locales/en.json`
- Modify: `pyproject.toml:46-48`
- Test: `tests/test_i18n.py`

- [ ] **Step 1: Write failing unit tests for language normalization, `Accept-Language` parsing, and fallback translation**

Create `tests/test_i18n.py`:

```python
"""Tests for i18n catalog parity, Accept-Language resolution, and bilingual Web UI."""

from __future__ import annotations

import json
import re
from pathlib import Path

from zeekrmate.i18n import (
    DEFAULT_LANGUAGE,
    SUPPORTED_LANGUAGES,
    load_catalog,
    normalize_language,
    parse_accept_language,
    translate,
)


def test_normalize_and_parse_accept_language():
    assert DEFAULT_LANGUAGE == "es"
    assert set(SUPPORTED_LANGUAGES.keys()) == {"es", "en"}
    assert normalize_language("en-US") == "en"
    assert normalize_language("ES_es") == "es"
    assert normalize_language("fr") == "es"
    assert normalize_language(None) == "es"

    assert parse_accept_language("en-US,en;q=0.9,es;q=0.8") == "en"
    assert parse_accept_language("fr-FR,fr;q=0.9,en-GB;q=0.7,es;q=0.5") == "en"
    assert parse_accept_language("es-ES,es;q=0.9,en;q=0.8") == "es"
    assert parse_accept_language("de-DE,de;q=0.9") is None


def test_catalog_parity_and_placeholders():
    locales_dir = Path(__file__).resolve().parents[1] / "src" / "zeekrmate" / "i18n" / "locales"
    catalogs = {
        lang: json.loads((locales_dir / f"{lang}.json").read_text(encoding="utf-8"))
        for lang in SUPPORTED_LANGUAGES
    }
    base_keys = set(load_catalog("es").keys())
    assert len(base_keys) > 50
    for lang in SUPPORTED_LANGUAGES:
        cat = load_catalog(lang)
        assert set(cat.keys()) == base_keys, f"Key mismatch for {lang}"
        for key in base_keys:
            es_vars = set(re.findall(r"\{([a-zA-Z0-9_]+)\}", load_catalog("es")[key]))
            lang_vars = set(re.findall(r"\{([a-zA-Z0-9_]+)\}", cat[key]))
            assert lang_vars == es_vars, f"Placeholder mismatch for {lang}.{key}"

    assert translate("nonexistent.key", lang="en") == "nonexistent.key"
    assert isinstance(catalogs["es"], dict)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd zeekrmate ; .\.venv\Scripts\pytest.exe tests/test_i18n.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'zeekrmate.i18n'`.

- [ ] **Step 3: Implement `src/zeekrmate/i18n/__init__.py` and update `pyproject.toml`**

Create `src/zeekrmate/i18n/__init__.py`:

```python
"""Lightweight JSON-backed i18n helper supporting es/en catalogs."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

SUPPORTED_LANGUAGES: dict[str, str] = {
    "es": "Español",
    "en": "English",
}
DEFAULT_LANGUAGE = "es"
_LOCALES_DIR = Path(__file__).resolve().parent / "locales"


def normalize_language(raw: str | None, *, default: str = DEFAULT_LANGUAGE) -> str:
    """Normalize a language tag (e.g. 'en-US' -> 'en') to a supported locale code."""
    if not isinstance(raw, str):
        return default
    cleaned = raw.strip().lower().replace("_", "-")
    if not cleaned:
        return default
    base = cleaned.split("-", 1)[0]
    return base if base in SUPPORTED_LANGUAGES else default


def parse_accept_language(header: str | None) -> str | None:
    """Select the highest-priority supported language from an HTTP Accept-Language header."""
    if not isinstance(header, str) or not header.strip():
        return None
    candidates: list[tuple[float, int, str]] = []
    for idx, part in enumerate(header.split(",")):
        item = part.strip()
        if not item:
            continue
        segments = [seg.strip() for seg in item.split(";")]
        tag = segments[0].lower().replace("_", "-")
        if tag == "*":
            continue
        q = 1.0
        for seg in segments[1:]:
            if seg.startswith("q="):
                try:
                    q = float(seg[2:])
                except ValueError:
                    q = 0.0
        base = tag.split("-", 1)[0]
        if base in SUPPORTED_LANGUAGES and q > 0.0:
            candidates.append((q, -idx, base))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][2]


def _flatten_dict(data: dict[str, Any], prefix: str = "") -> dict[str, str]:
    flat: dict[str, str] = {}
    for k, v in data.items():
        full_key = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            flat.update(_flatten_dict(v, full_key))
        elif isinstance(v, str):
            flat[full_key] = v
        else:
            flat[full_key] = str(v)
    return flat


@lru_cache(maxsize=8)
def load_catalog(lang: str) -> dict[str, str]:
    """Load and flatten JSON translation catalog for a supported language."""
    norm = normalize_language(lang)
    path = _LOCALES_DIR / f"{norm}.json"
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {}
    return _flatten_dict(raw)


def translate(key: str, *, lang: str = DEFAULT_LANGUAGE, **params: Any) -> str:
    """Resolve key in active catalog (with default-locale fallback) and interpolate params."""
    norm = normalize_language(lang)
    template = load_catalog(norm).get(key)
    if template is None and norm != DEFAULT_LANGUAGE:
        template = load_catalog(DEFAULT_LANGUAGE).get(key)
    if template is None:
        return key
    if not params:
        return template
    try:
        return template.format(**params)
    except Exception:
        return template
```

Modify `pyproject.toml`:

```toml
[tool.setuptools.package-data]
zeekrmate = ["web/templates/**/*.html", "i18n/locales/*.json"]
```

- [ ] **Step 4: Create `src/zeekrmate/i18n/locales/es.json` and `en.json`**

Include every key used by templates, JS blocks, route messages, countries/region groups, and validation helpers under namespaces:
`common`, `nav`, `auth`, `dashboard`, `car`, `accounts`, `charges`, `geofences`, `settings`, `backup`, `errors`, `countries`.

- [ ] **Step 5: Run `tests/test_i18n.py` to verify it passes**

Run: `cd zeekrmate ; .\.venv\Scripts\pytest.exe tests/test_i18n.py -v`
Expected: PASS (`2 passed`).

---

### Task 2: Language Resolution in `web/deps.py`, `auth_security.py`, and `NominatimGeocoder`

**Files:**
- Modify: `src/zeekrmate/web/deps.py:299-331`
- Modify: `src/zeekrmate/web/auth_security.py:76-85,392-436`
- Modify: `src/zeekrmate/locations/geocoder.py:25-145`
- Modify: `src/zeekrmate/web/app.py:88-96`
- Test: `tests/test_i18n.py`, `tests/test_geofence_and_geocoder.py`

- [ ] **Step 1: Add failing test for `NominatimGeocoder` `Accept-Language` header & dynamic `language_provider`**

Append to `tests/test_i18n.py`:

```python
import httpx
import pytest
from zeekrmate.db.base import Base, create_engine_and_sessionmaker
from zeekrmate.locations.geocoder import NominatimGeocoder


@pytest.mark.asyncio
async def test_nominatim_geocoder_sends_accept_language_header():
    seen_headers: list[str | None] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_headers.append(req.headers.get("accept-language"))
        return httpx.Response(200, json={"display_name": "Main St", "address": {"city": "Madrid"}})

    current_lang = "en"
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    geocoder = NominatimGeocoder(
        min_interval_s=0.0,
        client=client,
        language_provider=lambda: current_lang,
    )
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with sf() as session:
        await geocoder.reverse(session, 40.4167, -3.7038)
        assert seen_headers == ["en"]
        current_lang = "es"
        await geocoder.reverse(session, 41.6561, -0.8773)
        assert seen_headers == ["en", "es"]

    await client.aclose()
    await engine.dispose()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd zeekrmate ; .\.venv\Scripts\pytest.exe tests/test_i18n.py::test_nominatim_geocoder_sends_accept_language_header -v`
Expected: FAIL with `TypeError: NominatimGeocoder.__init__() got an unexpected keyword argument 'language_provider'`.

- [ ] **Step 3: Update `web/deps.py`, `web/auth_security.py`, `locations/geocoder.py`, and `web/app.py`**

In `src/zeekrmate/web/deps.py`:
- Add `resolve_request_language(request: Request, settings: GlobalSettings | None = None, *, use_accept_language: bool = False) -> str`.
- Update `base_template_context(request, settings=None, *, lang: str | None = None, **extra)` to add `"lang"`, `"supported_languages"`, and `"t"`.

In `src/zeekrmate/web/auth_security.py`:
- Add optional `lang: str = DEFAULT_LANGUAGE` to `validate_new_password`, `validate_http_url`, and `parse_finite_decimal`.

In `src/zeekrmate/locations/geocoder.py` & `src/zeekrmate/web/app.py`:
- Add `accept_language: str | None = None` and `language_provider: Callable[[], str | None] | None = None` to `NominatimGeocoder.__init__` and `reverse(..., accept_language: str | None = None)` setting `headers["Accept-Language"]`.
- Bind `NominatimGeocoder(..., language_provider=lambda: getattr(app.state.global_settings_cache, "language", "es"))` in `create_app()`.

- [ ] **Step 4: Run tests to verify pass**

Run: `cd zeekrmate ; .\.venv\Scripts\pytest.exe tests/test_i18n.py tests/test_geofence_and_geocoder.py -v`
Expected: PASS.

---

### Task 3: Backend Routes Localization (`web_auth`, `settings`, `backup`, `dashboard`, `auth`, `charges`, `geofences`)

**Files:**
- Modify: `src/zeekrmate/web/routes/settings.py`
- Modify: `src/zeekrmate/web/routes/web_auth.py`
- Modify: `src/zeekrmate/web/routes/backup.py`
- Modify: `src/zeekrmate/web/routes/dashboard.py`
- Modify: `src/zeekrmate/web/routes/auth.py`
- Modify: `src/zeekrmate/web/routes/charges.py`
- Modify: `src/zeekrmate/web/routes/geofences.py`
- Test: `tests/test_web.py`, `tests/test_web_auth.py`, `tests/test_backup.py`

- [ ] **Step 1: Localize `/setup` and `/login` (`routes/web_auth.py`) with `Accept-Language` resolution**
  - Resolve `lang = resolve_request_language(request, gsettings, use_accept_language=True)`.
  - Pass `lang=lang` into `base_template_context(...)`, `validate_new_password(password, lang=lang)`, and translate flash/rate-limit/error strings via `translate(..., lang=lang)`.
  - On `POST /setup` completion, persist detected browser language (`parse_accept_language(...)`) onto `GlobalSettings.language` if matched and refresh `app.state.global_settings_cache`.

- [ ] **Step 2: Localize `routes/settings.py` and `routes/backup.py`**
  - Validate `language = normalize_language(language)` in `POST /settings/global` and localize all redirect/JSON error/success responses.

- [ ] **Step 3: Localize `routes/dashboard.py`, `routes/auth.py`, `routes/charges.py`, and `routes/geofences.py`**
  - Translate backfill messages, localized `get_country_groups(lang)` region/country names, charge field names/flashes, and geofence validation/CRUD flashes.

- [ ] **Step 4: Run existing web & backup test suites**

Run: `cd zeekrmate ; .\.venv\Scripts\pytest.exe tests/test_web.py tests/test_web_auth.py tests/test_backup.py -v`
Expected: PASS.

---

### Task 4: HTML Templates & Inline JS Localization

**Files:**
- Modify: `src/zeekrmate/web/templates/base.html`
- Modify: `src/zeekrmate/web/templates/login.html`
- Modify: `src/zeekrmate/web/templates/setup.html`
- Modify: `src/zeekrmate/web/templates/index.html`
- Modify: `src/zeekrmate/web/templates/partials/car_card.html`
- Modify: `src/zeekrmate/web/templates/accounts.html`
- Modify: `src/zeekrmate/web/templates/charges.html`
- Modify: `src/zeekrmate/web/templates/geofences/list.html`
- Modify: `src/zeekrmate/web/templates/geofences/form.html`
- Modify: `src/zeekrmate/web/templates/settings.html`

- [ ] **Step 1: Update `base.html`, `login.html`, `setup.html`**
  - Set `<html lang="{{ lang }}" class="dark">` and translate all nav/auth labels via `{{ t(...) }}`.

- [ ] **Step 2: Update `index.html` and `partials/car_card.html`**
  - Replace hardcoded titles, empty states, Journey Log modal (`079001`), telemetry card labels, active charge banner, action buttons, and vehicle state badges (`paused`, `charging`, `driving`, `online`, `asleep`, `offline`).

- [ ] **Step 3: Update `accounts.html`, `charges.html`, and `geofences/{list,form}.html`**
  - Translate all forms, warnings, APK labels, table headers, vehicle filter, tariff badges, and action links.

- [ ] **Step 4: Update `settings.html` with Language `<select>` dropdown & JS `I18N` constant**
  - Replace `<input name="language">` with `<select name="language">` iterating `supported_languages.items()`.
  - Translate all global, integration, per-car, and Backup & Recovery sections + serialize JS status strings via `const I18N = {{ { ... } | tojson }};`.

- [ ] **Step 5: Run full existing test suite**

Run: `cd zeekrmate ; .\.venv\Scripts\pytest.exe --ignore=tests/integration`
Expected: ALL tests PASS.

---

### Task 5: Bilingual End-to-End Verification Tests & Docker Rebuild

**Files:**
- Modify: `tests/test_i18n.py`

- [ ] **Step 1: Add bilingual end-to-end tests in `tests/test_i18n.py`**
  - Verify `/setup` & `/login` with `Accept-Language: en-US,en;q=0.9` renders English and `<html lang="en">`.
  - Verify switching `language="en"` via `POST /settings/global` updates all pages (`/`, `/accounts`, `/charges`, `/geo-fences`, `/settings`, `/partials/car/{id}`) and flash/validation messages to English.
  - Verify switching back to `language="es"` restores Spanish cleanly.

- [ ] **Step 2: Run full test suite & linter**

Run: `cd zeekrmate ; .\.venv\Scripts\ruff.exe check src/ tests/ ; .\.venv\Scripts\pytest.exe --ignore=tests/integration`
Expected: `All checks passed!` and all tests PASS.

- [ ] **Step 3: Rebuild & verify Docker container with packaged JSON catalogs**

Run: `cd zeekrmate ; docker compose -f docker-compose.dev.yml up -d --build zeekrmate ; Start-Sleep -Seconds 3 ; docker exec zeekrmate-dev python -c "from zeekrmate.i18n import translate; print(translate('nav.settings', lang='en'), translate('nav.settings', lang='es'))"`
Expected: `Settings Ajustes` + `/healthz` returns `{"status":"ok","version":"0.1.0"}`.
