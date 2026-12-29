# Changelog

All notable changes to **ZeekrMate** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.1] - 2026-12-29

### Added
- **ABRP — Parked state/SOC-change-only mode (`0006_abrp_idle_only_on_change`):** Added per-vehicle checkbox (`abrp_idle_only_on_change`) in `/settings` (`en` and `es`) to suppress periodic 5-minute idle heartbeats to ABRP while keeping real-time ~20 s updates during driving/charging and immediate pushes whenever vehicle state or battery SOC changes.

## [0.3.0] - 2026-12-29

### Added
- **A Better Routeplanner (ABRP) live telemetry integration (`zeekrmate.abrp`):**
  - Per-vehicle live push to Iternio's `/1/tlm/send` API (`soc`, `utc`, `is_charging`, `is_dcfc`, `is_parked`, charging `power`, 800V DC pack `voltage`/`current`, `speed`, `est_battery_range`, `odometer`, `ext_temp`, `cabin_temp`, and optional GPS `lat`/`lon` privacy filter).
  - Encrypted-at-rest ABRP User Token storage (`car_settings.encrypted_abrp_token` via `0005_abrp_integration` Alembic migration) with full support in portable `.zeekrmate.jsonl.gz` backups (`passphrase`, `raw`, and `none` modes).
  - Per-vehicle ABRP configuration and **Test ABRP push** button (`/settings/car/{id}/abrp-test`) plus global **ABRP Live Telemetry** status counter in `/settings` (`en` and `es`), with optional `ABRP_API_KEY` environment override.
- **Docker — Grafana healthcheck:** Added HTTP `HEALTHCHECK` (`/api/health`) to `grafana/Dockerfile`.

## [0.2.0] - 2026-12-24

### Added
- **Web UI — Account editing:** Added edit view and routes (`/accounts/{id}/edit`) to update configured Zeekr accounts (label, region/country code, credentials, and APK secrets) directly from the Web UI (`en` and `es` translations + unit tests).

### Fixed
- **Web UI — URL defaults:** Automatically backfill empty `base_url` and `grafana_url` settings from environment configuration (`BASE_URL` / `GRAFANA_URL`) instead of leaving blank links.

## [0.1.0] - 2026-12-22

### Added
- Initial public release of ZeekrMate:
  - Passive adaptive vehicle state machine (`asleep`, `online`, `driving`, `charging`, `offline`) and 30-day Journey Log / trackpoints reconciler.
  - 400V & 800V telemetry mapper with Zeekr 7X, 7GT, 001, and X presets.
  - Multilingual FastAPI + HTMX + Leaflet Web UI (`en` / `es`, light/dark theme) with `/setup` & `/login` authentication, geofences with Time-of-Use (TOU) tariffs, manual charge cost overrides, and portable backup/restore.
  - TeslaMate-compatible `/api/v1/*` endpoints and MQTT + Home Assistant Auto-Discovery bridge.
  - 15 pre-provisioned Grafana dashboards and multi-architecture (`linux/amd64`, `linux/arm64`) Docker images on GHCR.

[0.3.1]: https://github.com/virapa/zeekrmate/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/virapa/zeekrmate/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/virapa/zeekrmate/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/virapa/zeekrmate/releases/tag/v0.1.0
