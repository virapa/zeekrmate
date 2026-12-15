# ZeekrMate

Self-hosted data logger, historical analytics, and Home Assistant MQTT bridge for **Zeekr** electric vehicles — inspired by [TeslaMate](https://github.com/teslamate-org/teslamate) and powered by [`zeekr_ev_api`](https://github.com/Fryyyyy/zeekr_ev_api).

## Características principales

- **Logger pasivo no intrusivo:** Máquina de estados adaptativa (`asleep`, `online`, `driving`, `charging`, `offline`) que respeta el sueño profundo del vehículo sin enviar comandos de wake-up.
- **Ingesta híbrida (Polling + Journey Log):** Combina telemetría en vivo con reconciliación y backfill automático de los últimos 30 días usando `get_journey_log` y `get_trip_trackpoints` (consumo oficial, regeneración en Wh y rutas GPS completas).
- **Optimizado para arquitectura 400V y 800V (Zeekr 7X Long Range / AWD / Standard, 001, X):**
  - Detección inteligente AC (monofásica / trifásica europea 400 V hasta 22 kW) vs. DC rápida (hasta 400+ kW en 800 V).
  - Integración trapezoidal de energía cargada (`kWh`) contrastada con $\Delta\text{SOC} \times \text{capacidad útil}$.
  - Seguimiento de autonomía proyectada al 100%, voltaje de batería auxiliar 12V y presiones/temperaturas TPMS.
- **Web UI de administración (`:4000`):** Onboarding de cuenta y secretos APK, tarjetas en vivo, geocercas interactivas en mapa Leaflet con tarifas en `€` (y recálculo retroactivo), edición manual de costes y ajustes por vehículo.
- **Dashboards Grafana pre-provisionados (`:3000`):** 15 dashboards listos desde el primer arranque (`Overview`, `Drives`, `Charges`, `Battery Health`, `Projected Range`, `Efficiency`, `States`, `Vampire Drain & 12V`, etc.).
- **MQTT + Home Assistant Auto-Discovery:** Actúa como fuente única de verdad frente a la nube de Zeekr para evitar conflictos de sesión única con la app oficial o `zeekr_homeassistant`.

---

## Despliegue rápido en producción (GHCR — sin clonar repositorio)

Las imágenes multi-arquitectura (`linux/amd64` y `linux/arm64`) se publican automáticamente en **GitHub Container Registry**:
- `ghcr.io/virapa/zeekrmate`
- `ghcr.io/virapa/zeekrmate-grafana`

1. Descarga [`docker-compose.yml`](docker-compose.yml) y [`.env.example`](.env.example) desde la última [GitHub Release](https://github.com/virapa/zeekrmate/releases).
2. Renombra `.env.example` a `.env` y define al menos `ENCRYPTION_KEY` y `DATABASE_PASS`.
3. Arranca todo el stack:

```bash
docker compose up -d
```

4. Abre:
   - **ZeekrMate Web UI:** `http://localhost:4000`
   - **Grafana:** `http://localhost:3000` (usuario/contraseña por defecto definidos en `.env`, `admin`/`admin`)

---

## Configuración de cuenta Zeekr y secretos APK

> [!WARNING]
> **Usa una cuenta secundaria compartida:** La API de Zeekr invalida otras sesiones activas cuando el mismo usuario inicia sesión desde dos clientes. Crea una cuenta secundaria en la app de Zeekr, comparte tu vehículo con ella y usa esa cuenta en ZeekrMate.

Para autenticarse con la nube regional de Zeekr (`EU`, `SEA`, `LA`, `UAE`), `zeekr_ev_api` necesita las claves criptográficas extraídas del APK oficial (por ejemplo con [`zeekr_key_extractor`](https://github.com/wysie/zeekr_key_extractor)):
- `hmac_access_key`
- `hmac_secret_key`
- `password_public_key`
- `vin_key`
- `vin_iv`

Puedes subir el archivo `zeekr_secrets.json`, pegar el JSON o rellenar los campos directamente desde `http://localhost:4000/accounts`. Las credenciales y tokens de sesión se guardan cifrados en PostgreSQL con `Fernet` (`PBKDF2-HMAC-SHA256` derivado de `ENCRYPTION_KEY`).

---

## Desarrollo local

```bash
git clone -b dev https://github.com/virapa/zeekrmate.git
cd zeekrmate
docker compose -f docker-compose.dev.yml up --build -d
```

> En `docker-compose.dev.yml`, Grafana se expone por defecto en `http://localhost:3300` (`GRAFANA_PORT`) y PostgreSQL en `5432` para facilitar pruebas locales.

---

## Releases y publicación en GHCR

1. Desarrolla y verifica en `dev` (`ci.yml` publica automáticamente `:dev`).
2. Fusiona `dev` en `main` y crea un tag semántico:
   ```bash
   git checkout main
   git merge dev
   git tag v0.1.0
   git push origin main --tags
   ```
3. El workflow `release.yml` compilará `ghcr.io/virapa/zeekrmate:0.1.0` + `:latest` y `ghcr.io/virapa/zeekrmate-grafana:0.1.0` + `:latest` y creará la Release con `docker-compose.yml` y `.env.example`.

## Licencia

MIT — ver [LICENSE](LICENSE).
