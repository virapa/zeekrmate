<p align="center">
  <img src="docs/assets/zeekrmate-logo.jpg" alt="ZeekrMate" width="240" />
</p>

# ZeekrMate

🌐 **English** | [Español](README.es.md)

Self-hosted data logger, historical analytics, and Home Assistant MQTT bridge for **Zeekr** electric vehicles — inspired by [TeslaMate](https://github.com/teslamate-org/teslamate) and powered by [`zeekr_ev_api`](https://github.com/Fryyyyy/zeekr_ev_api).

## Key Features

- **Passive, non-intrusive logger:** Adaptive state machine (`asleep`, `online`, `driving`, `charging`, `offline`) that respects deep vehicle sleep without sending wake-up commands.
- **Hybrid ingestion (Polling + Journey Log):** Combines live vehicle telemetry with automatic 30-day reconciliation and backfill via `get_journey_log` and `get_trip_trackpoints` (official consumption, regeneration Wh, and full GPS tracks when permitted by the account).
- **Tuned for 400V & 800V architectures (Zeekr 7X & 7GT — Core RWD / Long Range RWD / Privilege AWD, 001, X):**
  - Accurate AC (single-phase / European 3-phase 400V up to 22 kW) vs. ultra-fast DC detection (up to 400–480 kW at 800V).
  - Trapezoidal energy integration (`kWh`) cross-checked against $\Delta\text{SOC} \times \text{usable capacity}$.
  - Tracking of 100% projected range, ideal WLTP range, 12V auxiliary battery voltage, and per-wheel TPMS pressures/temperatures.
- **Multilingual Admin Web UI (`:4000`, `en` / `es`):** Account and APK secret onboarding & editing, live vehicle cards, interactive Leaflet geofences with configurable currency and TOU tariffs (and retroactive recalculation), manual charge cost overrides, per-vehicle presets, language selector (`GlobalSettings.language` + browser detection on `/setup` and `/login`), and portable backup/restore.
- **Pre-provisioned Grafana dashboards (`:3000`):** 15 dashboards ready out of the box (`Overview`, `Drives`, `Charges`, `Battery Health`, `Projected Range`, `Efficiency`, `States`, `Vampire Drain & 12V`, etc.).
- **MQTT + Home Assistant Auto-Discovery:** Acts as a single source of truth against the Zeekr cloud to avoid single-session conflicts with the official mobile app or `zeekr_homeassistant`.
- **A Better Routeplanner (ABRP) Live Telemetry:** Optional per-vehicle push integration to Iternio's `/1/tlm/send` API (`SOC`, DC/AC charging power, GPS, speed, range, odometer, and temperatures) using your ABRP *Generic* User Token encrypted at rest.

---

## Quick Production Deployment (GHCR — no git clone required)

Multi-architecture container images (`linux/amd64` and `linux/arm64`) are published automatically to **GitHub Container Registry**:
- `ghcr.io/virapa/zeekrmate`
- `ghcr.io/virapa/zeekrmate-grafana`

1. Download [`docker-compose.yml`](docker-compose.yml) and [`.env.example`](.env.example) from the latest [GitHub Release](https://github.com/virapa/zeekrmate/releases).
2. Rename `.env.example` to `.env` and set strong random values for `ENCRYPTION_KEY` ($\ge 16$ characters), `DATABASE_PASS`, and `GRAFANA_ADMIN_PASSWORD`.
3. Start the stack:

```bash
docker compose up -d
```

4. Open:
   - **ZeekrMate Web UI:** `http://localhost:4000`
   - **Grafana:** `http://localhost:3000` (using `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD` from `.env`)
   - *(By default `docker-compose.yml` binds ports to `127.0.0.1`; if connecting from another LAN host or Tailscale without a local reverse proxy, set `BIND_ADDR=0.0.0.0` in `.env`.)*

---

## Zeekr Account & APK Secrets Setup

> [!WARNING]
> **Use a shared secondary account:** The Zeekr cloud API invalidates other active sessions whenever the same user logs in from two clients. Create a secondary account in the official Zeekr app, share your vehicle with it, and configure that secondary account in ZeekrMate.

To authenticate against Zeekr's regional cloud (`EU`, `SEA`, `LA`, `UAE`), `zeekr_ev_api` requires the cryptographic keys extracted from the official APK (for example using [`zeekr_key_extractor`](https://github.com/wysie/zeekr_key_extractor)):
- `hmac_access_key`
- `hmac_secret_key`
- `password_public_key`
- `vin_key`
- `vin_iv`

You can upload `zeekr_secrets.json`, paste the JSON payload, or enter individual fields at `http://localhost:4000/accounts`. Passwords, APK secrets, and session tokens are stored encrypted in PostgreSQL using `Fernet` (`PBKDF2-HMAC-SHA256` derived from `ENCRYPTION_KEY`).

---

## Home Assistant MQTT Integration (Do I need the Mosquitto container?)

The bundled `mosquitto` service in `docker-compose.yml` is **optional** in production. It acts solely as an MQTT broker for vehicle telemetry (`zeekrmate/cars/<id>/*`) and **Home Assistant Auto-Discovery** entities (`homeassistant/...`).

Choose the setup that fits your environment:

1. **You already run Home Assistant with the *Mosquitto broker* add-on (or an external MQTT broker) *(recommended)*:**
   * No need for a second broker. Point `.env` to your existing broker:
     ```env
     MQTT_ENABLED=true
     MQTT_HOST=192.168.1.50   # IP or hostname of your Home Assistant / MQTT broker
     MQTT_PORT=1883
     MQTT_USERNAME=your_mqtt_user
     MQTT_PASSWORD=your_mqtt_password
     ```
   * Remove `mosquitto` from `docker-compose.yml` (or start only the remaining services: `docker compose up -d zeekrmate database grafana`).
2. **You don't need MQTT** (you only want ZeekrMate + Grafana, or use another integration in HA):
   * Set `MQTT_ENABLED=false` in `.env` and omit the `mosquitto` container.
3. **You don't have an MQTT broker yet and want Home Assistant Auto-Discovery:**
   * Keep the bundled `mosquitto` service (`MQTT_HOST=mosquitto`), enabling authentication if accessible over your LAN and never exposing port `1883` to the public internet.

---

## A Better Routeplanner (ABRP) Live Telemetry

ZeekrMate can push real-time vehicle telemetry directly to **A Better Routeplanner** (`https://api.iternio.com/1/tlm/send`) so ABRP calibrates your real-world reference consumption and updates live battery SOC and charging power during trips:

1. In the **ABRP** mobile or web app, open your Zeekr vehicle profile → **Live Data** → **Generic** → click **Link** and copy the **User Token**.
2. In **ZeekrMate** → **Settings** (`/settings`) → **Per-Vehicle Settings** → **A Better Routeplanner (ABRP)**:
   * Paste your **ABRP User Token** (stored encrypted in PostgreSQL and portable across `.zeekrmate.jsonl.gz` backups).
   * Enable **Enable automatic ABRP sync** (keep **Include GPS coordinates** checked for live route tracking and elevation/speed consumption calibration, and optionally check **When parked, send only on state or battery change** to skip 5-minute idle heartbeats).
   * Click **Save Vehicle** and optionally click **Test ABRP push** to verify delivery immediately.
3. *(Optional)* ZeekrMate ships with the open telemetry application key ready out of the box; if you generate your own personal Telemetry API key at `https://abetterrouteplanner.com/resources/api`, set `ABRP_API_KEY` in `.env`.

---

## Security & Remote Access

> [!CAUTION]
> **Never expose ZeekrMate directly without HTTPS.** Although ZeekrMate ships with built-in authentication on the Web UI (`:4000`), exposing it over plain HTTP sends passwords and session cookies unencrypted, and **Grafana (`:3000`)** manages its own independent authentication.

### Built-in Authentication (Mixed Mode)

By default (`WEB_AUTH_ENABLED=true`), the entire Web UI and `/api/v1/*` routes require authentication (only `/healthz`, `/api/ping`, `/api/healthz`, and `/api/readyz` remain public):

* **First boot (`/setup`):** if `WEB_AUTH_*` is not set in `.env`, opening `http://localhost:4000` redirects to `/setup` to create the local administrator account (hashed with **PBKDF2-HMAC-SHA256**, 600,000 iterations and per-user random salt). Once created, `/setup` is locked.
* **Environment variables (`.env`):** setting `WEB_AUTH_USERNAME` together with `WEB_AUTH_PASSWORD` or `WEB_AUTH_PASSWORD_HASH` validates directly against `.env` and disables `/setup`.
* **JSON API (`/api/v1/*`):** accepts a valid browser session cookie or `Authorization: Bearer <API_TOKEN>` ($\ge 32$ characters recommended), with per-IP failed-attempt rate limiting (`429 Retry-After`).
* **Hardening:** startup refuses weak/default `ENCRYPTION_KEY` values, cookies enforce `HttpOnly` + `SameSite=Lax` (plus `Secure` and `Strict-Transport-Security` when `BASE_URL` uses `https://` or behind a trusted proxy with `TRUSTED_PROXY_HOPS` and `X-Forwarded-Proto: https`), immediate token revocation on `/logout` (both DB and `WEB_AUTH_*` modes), CSRF protection on unsafe HTTP methods, `Content-Security-Policy` + SRI on CDN assets, and a hardened runtime container (`read_only: true`, `cap_drop: [ALL]`, `no-new-privileges`).
* If access is already protected by a private VPN or `ForwardAuth` and you wish to disable built-in login, set `WEB_AUTH_ENABLED=false`.

### Minimum Deployment Recommendations

1. **Private VPN remote access *(recommended)*:**
   Use **Tailscale**, **WireGuard**, or **ZeroTier** to reach your instance remotely without opening router ports.
2. **If publishing via a public domain, use Reverse Proxy + HTTPS + Authentication:**
   * `docker-compose.yml` restricts published ports to `127.0.0.1` (`BIND_ADDR=127.0.0.1`, `MQTT_BIND_ADDR=127.0.0.1`) so only a local reverse proxy can reach them. Set `TRUSTED_PROXY_HOPS=1` (or the hop count in front) to trust `X-Forwarded-For` and `X-Forwarded-Proto: https`.
   * Never expose `5432` (PostgreSQL) or `1883` (Mosquitto) outside the local/Docker network.
   * Place **Traefik**, **Caddy**, **Nginx**, or **Cloudflare Tunnel** in front with TLS (HTTPS) and an auth layer:
     * **HTTP Basic Auth** (`.htpasswd` in Traefik/Nginx or `basic_auth` in Caddy).
     * **SSO + MFA (`ForwardAuth`)** with **Authelia**, **Authentik**, **OAuth2-Proxy**, or **Cloudflare Access**.
3. **Always rotate default credentials in `.env`:**
   * Set strong unique values for `ENCRYPTION_KEY` and `DATABASE_PASS`.
   * Change `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD` (do not keep `admin` / `admin`).

---

### TeslaMateApi Compatibility / Mobile App (Mytess)

ZeekrMate exposes TeslaMateApi-compatible REST v1 endpoints under `/api/v1/*` (with `API-Version: 1`) so mobile clients such as **Mytess (iOS)** can connect directly:

1. **Set `API_TOKEN` in `.env`** to a random token of at least 32 characters (`openssl rand -hex 32`) and restart the container.
2. **Connect the app** to your ZeekrMate URL (ideally over Tailscale/WireGuard or an HTTPS reverse proxy) using that `API_TOKEN`.
3. **Supported endpoints:**
   * `/api/ping`, `/api/healthz`, `/api/readyz`
   * `/api/v1/globalsettings`, `/api/v1/cars`, `/api/v1/cars/{id}`
   * `/api/v1/cars/{id}/status`, `/api/v1/cars/{id}/battery-health`
   * `/api/v1/cars/{id}/drives`, `/api/v1/cars/{id}/drives/{drive_id}` (with estimated $\Delta\text{SOC} \times \text{usable\_kwh\_new}$ consumption when Journey Log data is unavailable)
   * `/api/v1/cars/{id}/charges`, `/api/v1/cars/{id}/charges/current`, `/api/v1/cars/{id}/charges/{charge_id}`
   * `/api/v1/cars/{id}/updates`, `/api/v1/cars/{id}/logging`, and `PUT /api/v1/cars/{id}/logging/{suspend|resume}`
4. **Strict read-only vehicle mode:** `/api/v1/cars/{id}/command*` and `/wake_up` always return `403 Forbidden` and never dispatch remote commands to the vehicle.

---

## Backups & Disaster Recovery

All vehicle telemetry history, drives, charging sessions, geofences, and Zeekr accounts live in **PostgreSQL**, while credentials stored in `zeekr_accounts` depend on `ENCRYPTION_KEY` (`.env`). Grafana dashboards are pre-provisioned in the image and Mosquitto holds only ephemeral state.

### Option 1: Portable Web UI / CLI Export & Import (`.zeekrmate.jsonl.gz`)

From **`Settings` (`/settings`) → Backup & Recovery**, you can stream-export or restore a compressed archive without overflowing the hardened container's 64 MB `/tmp` tmpfs:

1. **Encrypt with backup passphrase *(recommended for cross-server migration)*:** decrypts Zeekr credentials in memory and re-encrypts them using the archive passphrase, letting you restore onto a machine with a different `ENCRYPTION_KEY`.
2. **Keep current encryption (`raw`):** ideal for automated backups when keeping the same `ENCRYPTION_KEY` in `.env`.
3. **Without secrets (`none`):** strips Zeekr passwords/tokens so telemetry history can be safely shared or debugged.

During a Web UI restore:
- ZeekrMate pauses the polling worker, atomically replaces all tables inside a **single database transaction** (preserving IDs for Grafana and mobile apps), resets PostgreSQL sequences, and restarts polling cleanly.
- By default, existing local **`web_users` are preserved** unless you explicitly check the option to overwrite them.

You can also automate exports/imports via CLI inside the container:

```bash
docker compose exec -T zeekrmate python -m zeekrmate.backup export -o /tmp/backup.zeekrmate.jsonl.gz --secrets-mode raw
```

### Option 2: Native PostgreSQL Backup (`pg_dump` / `pg_restore` for cron)

For scheduled daily backups on your Docker host, use [`docker/backup-db.sh`](docker/backup-db.sh) and [`docker/restore-db.sh`](docker/restore-db.sh):

```bash
# Create compressed custom-format dump in ./backups/ (default retention: 14 days)
./docker/backup-db.sh

# Restore on this or another host (requires the same ENCRYPTION_KEY in .env)
./docker/restore-db.sh backups/zeekrmate_zeekrmate_20261217-030000.dump
```

On **Windows PowerShell**:

```powershell
# Export PostgreSQL dump
docker compose exec -T database pg_dump -U zeekrmate -d zeekrmate -Fc --no-owner --no-acl > zeekrmate_backup.dump

# Restore after stopping the zeekrmate container
docker compose stop zeekrmate
Get-Content -Encoding Byte -Raw zeekrmate_backup.dump | docker compose exec -T database pg_restore -U zeekrmate -d zeekrmate --clean --if-exists --no-owner --no-acl --exit-on-error
docker compose start zeekrmate
```

> [!IMPORTANT]
> When using `pg_dump`/`pg_restore`, always keep a secure offline copy of `.env` (especially **`ENCRYPTION_KEY`**). Without it, stored Zeekr account credentials cannot be decrypted after restoring on another machine.

---

## Local Development

```bash
git clone -b dev https://github.com/virapa/zeekrmate.git
cd zeekrmate
docker compose -f docker-compose.dev.yml up --build -d
```

> In `docker-compose.dev.yml`, Grafana is exposed on `http://localhost:3300` (`GRAFANA_PORT`) and PostgreSQL on `5432` for local development. See [CONTRIBUTING.md](CONTRIBUTING.md) for testing and workflow guidelines.

---

## Releases & GHCR Publishing

1. Develop and verify changes on `dev` (`ci.yml` automatically publishes `:dev` images).
2. Merge `dev` into `main` and push a semantic version tag:
   ```bash
   git checkout main
   git merge dev
   git tag v0.1.0
   git push origin main --tags
   ```
3. The `release.yml` workflow builds `ghcr.io/virapa/zeekrmate:0.1.0` + `:latest` and `ghcr.io/virapa/zeekrmate-grafana:0.1.0` + `:latest`, and publishes the GitHub Release with `docker-compose.yml` and `.env.example`.

## Changelog & License

- Release history: [CHANGELOG.md](CHANGELOG.md)
- License: MIT — see [LICENSE](LICENSE).
