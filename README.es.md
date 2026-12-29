<p align="center">
  <img src="docs/assets/zeekrmate-logo.jpg" alt="ZeekrMate" width="240" />
</p>

# ZeekrMate

🌐 [English](README.md) | **Español**

Logger de telemetría autoalojado, analítica histórica y puente MQTT para Home Assistant para vehículos eléctricos **Zeekr** — inspirado en [TeslaMate](https://github.com/teslamate-org/teslamate) y basado en [`zeekr_ev_api`](https://github.com/Fryyyyy/zeekr_ev_api).

## Características principales

- **Logger pasivo no intrusivo:** Máquina de estados adaptativa (`asleep`, `online`, `driving`, `charging`, `offline`) que respeta el sueño profundo del vehículo sin enviar comandos de wake-up.
- **Ingesta híbrida (Polling + Journey Log):** Combina telemetría en vivo con reconciliación y backfill automático de los últimos 30 días usando `get_journey_log` y `get_trip_trackpoints` (consumo oficial, regeneración en Wh y rutas GPS completas cuando la cuenta dispone de permisos).
- **Optimizado para arquitectura 400V y 800V (Zeekr 7X y 7GT — Core RWD / Long Range RWD / Privilege AWD, 001, X):**
  - Detección inteligente AC (monofásica / trifásica europea 400 V hasta 22 kW) vs. DC rápida (hasta 400–480 kW en 800 V).
  - Integración trapezoidal de energía cargada (`kWh`) contrastada con $\Delta\text{SOC} \times \text{capacidad útil}$.
  - Seguimiento de autonomía proyectada al 100%, autonomía ideal WLTP, voltaje de batería auxiliar 12V y presiones/temperaturas TPMS.
- **Web UI de administración (`:4000`) multi-idioma (`en` / `es`):** Onboarding de cuenta y secretos APK, tarjetas en vivo, geocercas interactivas en mapa Leaflet con tarifas en moneda configurable (y recálculo retroactivo), edición manual de costes, ajustes por vehículo, selector de idioma (`GlobalSettings.language` + detección de navegador en `/setup` y `/login`) y backup/restauración portable.
- **Dashboards Grafana pre-provisionados (`:3000`):** 15 dashboards listos desde el primer arranque (`Overview`, `Drives`, `Charges`, `Battery Health`, `Projected Range`, `Efficiency`, `States`, `Vampire Drain & 12V`, etc.).
- **MQTT + Home Assistant Auto-Discovery:** Actúa como fuente única de verdad frente a la nube de Zeekr para evitar conflictos de sesión única con la app oficial o `zeekr_homeassistant`.
- **Telemetría en vivo para A Better Routeplanner (ABRP):** Envío opcional por vehículo hacia la API `/1/tlm/send` de Iternio (`SOC`, potencia de carga AC/DC, GPS, velocidad, autonomía, odómetro y temperaturas) pegando en Ajustes el *User Token* (`Live Data → Generic`) cifrado en reposo.

---

## Despliegue rápido en producción (GHCR — sin clonar repositorio)

Las imágenes multi-arquitectura (`linux/amd64` y `linux/arm64`) se publican automáticamente en **GitHub Container Registry**:
- `ghcr.io/virapa/zeekrmate`
- `ghcr.io/virapa/zeekrmate-grafana`

1. Descarga [`docker-compose.yml`](docker-compose.yml) y [`.env.example`](.env.example) desde la última [GitHub Release](https://github.com/virapa/zeekrmate/releases).
2. Renombra `.env.example` a `.env` y define claves aleatorias fuertes para `ENCRYPTION_KEY` ($\ge 16$ caracteres), `DATABASE_PASS` y `GRAFANA_ADMIN_PASSWORD`.
3. Arranca todo el stack:

```bash
docker compose up -d
```

4. Abre:
   - **ZeekrMate Web UI:** `http://localhost:4000`
   - **Grafana:** `http://localhost:3000` (usuario `GRAFANA_ADMIN_USER` y contraseña `GRAFANA_ADMIN_PASSWORD` definidos en `.env`)
   - *(Por defecto `docker-compose.yml` publica los puertos en `127.0.0.1`; si accedes desde otro equipo de tu LAN o Tailscale sin proxy inverso local, ajusta `BIND_ADDR=0.0.0.0` en `.env`.)*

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

## Integración MQTT con Home Assistant (¿hace falta el contenedor Mosquitto?)

El contenedor `mosquitto` incluido en `docker-compose.yml` es **opcional** en producción. Sirve únicamente como broker MQTT para enviar la telemetría del vehículo (`zeekrmate/cars/<id>/*`) y las entidades de **Home Assistant Auto-Discovery** (`homeassistant/...`).

Elige según tu infraestructura:

1. **Ya usas Home Assistant con su add-on *Mosquitto broker* (o un MQTT externo) *(recomendado)*:**
   * No hace falta levantar otro Mosquitto. Configura en `.env` los datos de tu broker existente:
     ```env
     MQTT_ENABLED=true
     MQTT_HOST=192.168.1.50   # IP o hostname de tu Home Assistant / broker MQTT
     MQTT_PORT=1883
     MQTT_USERNAME=tu_usuario_mqtt
     MQTT_PASSWORD=tu_password_mqtt
     ```
   * Elimina el servicio `mosquitto` de `docker-compose.yml` (o levanta solo el resto: `docker compose up -d zeekrmate database grafana`).
2. **No vas a usar MQTT** (solo quieres ZeekrMate + Grafana, o en HA usas otra cuenta/integración distinta):
   * Define `MQTT_ENABLED=false` en `.env` y omite el contenedor `mosquitto`.
3. **No tienes ningún broker MQTT previo y quieres Auto-Discovery en HA:**
   * Mantén el servicio `mosquitto` incluido (`MQTT_HOST=mosquitto`), configurando autenticación si otros equipos de la LAN acceden a él y sin exponer el puerto `1883` a internet.

---

## Integración en vivo con A Better Routeplanner (ABRP)

ZeekrMate puede enviar telemetría en tiempo real directamente a **A Better Routeplanner** (`https://api.iternio.com/1/tlm/send`) para que ABRP calibre tu consumo real y actualice el `% de batería` y la potencia de carga en ruta:

1. En la app o web de **ABRP**, entra en el perfil de tu Zeekr → **Datos en vivo (Live Data)** → **Generic** → pulsa **Link** y copia el **User Token**.
2. En **ZeekrMate** → **Ajustes** (`/settings`) → **Ajustes por Vehículo** → **A Better Routeplanner (ABRP)**:
   * Pega tu **User Token de ABRP** (se guarda cifrado en PostgreSQL y se incluye en los backups `.zeekrmate.jsonl.gz`).
   * Marca **Activar sincronización automática con ABRP** (mantén marcada **Incluir coordenadas GPS** para navegación y calibración en ruta, y marca opcionalmente **En reposo, enviar solo si cambia el estado o la batería** si no quieres reenvíos periódicos cada 5 min con el coche parado).
   * Pulsa **Guardar Vehículo** y, si quieres comprobarlo al instante, **Probar envío ABRP**.
3. *(Opcional)* ZeekrMate funciona directamente con la clave abierta de telemetría integrada; si generas tu propia *Telemetry API Key* en `https://abetterrouteplanner.com/resources/api`, puedes definirla mediante `ABRP_API_KEY` en `.env`.

---

## Seguridad y acceso remoto

> [!CAUTION]
> **No expongas ZeekrMate directamente sin HTTPS.** Aunque ZeekrMate incluye **autenticación integrada** en la interfaz web (`:4000`), si publicas el servicio en internet sin TLS las contraseñas y cookies viajarían sin cifrar, y **Grafana (`:3000`)** mantiene su propia autenticación independiente.

### Autenticación integrada (modo mixto)

Por defecto (`WEB_AUTH_ENABLED=true`), toda la Web UI y las rutas `/api/v1/*` requieren autenticación (únicamente `/healthz`, `/api/ping`, `/api/healthz` y `/api/readyz` permanecen públicos):

* **Primer arranque (`/setup`):** si no defines `WEB_AUTH_*` en `.env`, al abrir `http://localhost:4000` se mostrará `/setup` para crear la cuenta administradora (almacenada con **PBKDF2-HMAC-SHA256**, 600.000 iteraciones y sal aleatoria por usuario). Una vez creada, `/setup` queda bloqueado.
* **Por variables de entorno (`.env`):** si defines `WEB_AUTH_USERNAME` junto con `WEB_AUTH_PASSWORD` o `WEB_AUTH_PASSWORD_HASH`, ZeekrMate valida directamente contra esos valores y desactiva `/setup`.
* **API JSON (`/api/v1/*`):** acepta la cookie de sesión o `Authorization: Bearer <API_TOKEN>` (recomendado $\ge 32$ caracteres), con limitación de intentos fallidos por IP (`429 Retry-After`).
* **Protección adicional:** arranque bloqueado si `ENCRYPTION_KEY` es débil o por defecto, cookies `HttpOnly` + `SameSite=Lax` (`Secure` y `Strict-Transport-Security` automáticos cuando `BASE_URL` usa `https://` o tras proxy inverso con `TRUSTED_PROXY_HOPS` + `X-Forwarded-Proto: https`), revocación inmediata de sesión en `/logout` (tanto en modo BD como `WEB_AUTH_*`), protección CSRF en métodos no seguros, cabeceras `Content-Security-Policy` + SRI en activos CDN y contenedor endurecido (`read_only: true`, `cap_drop: [ALL]`, `no-new-privileges`).
* Si ya proteges todo el acceso por VPN o `ForwardAuth` y quieres desactivarlo, configura `WEB_AUTH_ENABLED=false`.

### Recomendaciones mínimas de despliegue

1. **Acceso remoto mediante VPN privada (recomendado):**
   Usa **Tailscale**, **WireGuard** o **ZeroTier** para acceder desde fuera de casa sin abrir puertos en el router.
2. **Si necesitas publicar la web por dominio, usa proxy inverso + HTTPS + autenticación:**
   * Por defecto `docker-compose.yml` ya restringe los puertos publicados a `127.0.0.1` (`BIND_ADDR=127.0.0.1` y `MQTT_BIND_ADDR=127.0.0.1`) para que solo el proxy local pueda alcanzarlos. Configura `TRUSTED_PROXY_HOPS=1` (o el número de proxies delante) para respetar `X-Forwarded-For` y `X-Forwarded-Proto: https`.
   * No publiques `5432` (PostgreSQL) ni `1883` (Mosquitto) fuera de la red local/Docker.
   * Coloca delante **Traefik**, **Caddy**, **Nginx** o **Cloudflare Tunnel** con TLS (HTTPS) y una capa de autenticación:
     * **HTTP Basic Auth** (`.htpasswd` en Traefik/Nginx o `basic_auth` en Caddy).
     * **SSO + MFA (`ForwardAuth`)** con **Authelia**, **Authentik**, **OAuth2-Proxy** o **Cloudflare Access**.
3. **Cambia siempre las credenciales por defecto en `.env`:**
   * Define claves fuertes y únicas para `ENCRYPTION_KEY` y `DATABASE_PASS`.
   * Cambia `GRAFANA_ADMIN_USER` y `GRAFANA_ADMIN_PASSWORD` (no mantengas `admin` / `admin`).

---

### Compatibilidad TeslaMateApi / App móvil (Mytess)

ZeekrMate implementa los endpoints REST v1 compatibles con **TeslaMateApi** bajo `/api/v1/*` (con cabecera `API-Version: 1`) para conectar directamente clientes móviles como **Mytess (iOS)**:

1. **Configura `API_TOKEN` en `.env`** con un token aleatorio de al menos 32 caracteres (`openssl rand -hex 32`) y reinicia el contenedor.
2. **Conecta la app** apuntando a tu URL de ZeekrMate (recomendado vía Tailscale/WireGuard o proxy inverso HTTPS) e introduce ese `API_TOKEN`.
3. **Endpoints compatibles:**
   * `/api/ping`, `/api/healthz`, `/api/readyz`
   * `/api/v1/globalsettings`, `/api/v1/cars`, `/api/v1/cars/{id}`
   * `/api/v1/cars/{id}/status`, `/api/v1/cars/{id}/battery-health`
   * `/api/v1/cars/{id}/drives`, `/api/v1/cars/{id}/drives/{drive_id}` (con cálculo estimado de consumo $\Delta\text{SOC} \times \text{usable\_kwh\_new}$ si el trayecto en vivo no dispone de Journey Log)
   * `/api/v1/cars/{id}/charges`, `/api/v1/cars/{id}/charges/current`, `/api/v1/cars/{id}/charges/{charge_id}`
   * `/api/v1/cars/{id}/updates`, `/api/v1/cars/{id}/logging` y `PUT /api/v1/cars/{id}/logging/{suspend|resume}`
4. **Modo estricto de solo lectura del vehículo:** las rutas `/api/v1/cars/{id}/command*` y `/wake_up` devuelven siempre `403 Forbidden` y no envían comandos remotos al coche.

---

## Backups y Recuperación

Todo el histórico de telemetría, viajes, cargas, geocercas y cuentas de ZeekrMate reside en **PostgreSQL**, mientras que las credenciales guardadas en `zeekr_accounts` dependen de `ENCRYPTION_KEY` (`.env`). Los dashboards de Grafana vienen pre-provisionados en la imagen y Mosquitto solo almacena estado efímero.

### Opción 1: Exportación e Importación portable desde Web UI / CLI (`.zeekrmate.jsonl.gz`)

Desde **`Ajustes` (`/settings`) → Copia de Seguridad y Recuperación** puedes exportar o restaurar un backup comprimido por streaming (sin llenar el límite `/tmp` de 64 MB del contenedor endurecido):

1. **Exportar con contraseña de respaldo *(recomendado para migrar entre servidores)*:** descifra tus credenciales Zeekr en memoria y las vuelve a cifrar con la contraseña del archivo. Así podrás restaurarlo incluso en otra instalación con una `ENCRYPTION_KEY` distinta.
2. **Exportar manteniendo el cifrado actual (`raw`):** útil para copias automáticas si conservas la misma `ENCRYPTION_KEY` en `.env`.
3. **Exportar sin secretos (`none`):** omite contraseñas/tokens de Zeekr para compartir o depurar datos manteniendo el histórico del vehículo.

Al restaurar desde la Web UI:
- ZeekrMate detiene temporalmente el worker de polling, reemplaza todas las tablas en una **única transacción atómica** (preservando IDs para Grafana y apps móviles), reajusta las secuencias de PostgreSQL y vuelve a arrancar el polling.
- Por defecto **conserva los usuarios administradores locales (`web_users`)** actuales salvo que marques explícitamente la casilla para sobrescribirlos.

También puedes automatizar este formato desde CLI dentro del contenedor:

```bash
docker compose exec -T zeekrmate python -m zeekrmate.backup export -o /tmp/backup.zeekrmate.jsonl.gz --secrets-mode raw
```

### Opción 2: Copia nativa de PostgreSQL (`pg_dump` / `pg_restore` para cron)

Para backups programados diarios en el servidor Docker, usa los scripts [`docker/backup-db.sh`](docker/backup-db.sh) y [`docker/restore-db.sh`](docker/restore-db.sh):

```bash
# Crear copia comprimida en ./backups/ (retención por defecto: 14 días)
./docker/backup-db.sh

# Restaurar en esta u otra máquina (requiere conservar la misma ENCRYPTION_KEY en .env)
./docker/restore-db.sh backups/zeekrmate_zeekrmate_20261217-030000.dump
```

En **Windows PowerShell**:

```powershell
# Exportar dump de Postgres
docker compose exec -T database pg_dump -U zeekrmate -d zeekrmate -Fc --no-owner --no-acl > zeekrmate_backup.dump

# Restaurar parando previamente zeekrmate
docker compose stop zeekrmate
Get-Content -Encoding Byte -Raw zeekrmate_backup.dump | docker compose exec -T database pg_restore -U zeekrmate -d zeekrmate --clean --if-exists --no-owner --no-acl --exit-on-error
docker compose start zeekrmate
```

> [!IMPORTANT]
> Si utilizas `pg_dump`/`pg_restore`, guarda siempre una copia segura de `.env` (especialmente **`ENCRYPTION_KEY`**). Sin esa clave no se podrán descifrar las cuentas Zeekr tras restaurar en otro equipo.

---

## Desarrollo local

```bash
git clone -b dev https://github.com/virapa/zeekrmate.git
cd zeekrmate
docker compose -f docker-compose.dev.yml up --build -d
```

> En `docker-compose.dev.yml`, Grafana se expone por defecto en `http://localhost:3300` (`GRAFANA_PORT`) y PostgreSQL en `5432` para facilitar pruebas locales. Consulta también [CONTRIBUTING.es.md](CONTRIBUTING.es.md).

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

## Registro de cambios y Licencia

- Historial de versiones: [CHANGELOG.md](CHANGELOG.md)
- Licencia: MIT — ver [LICENSE](LICENSE).
