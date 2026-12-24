# Changelog

All notable changes to **ZeekrMate** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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

[0.2.0]: https://github.com/virapa/zeekrmate/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/virapa/zeekrmate/releases/tag/v0.1.0
