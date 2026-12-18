# Contribuir a ZeekrMate

🌐 [English](CONTRIBUTING.md) | **Español**

## Flujo de ramas

- **`dev`**: Rama principal de desarrollo. Todos los Pull Requests y commits de nuevas funcionalidades van contra `dev`. Cada push a `dev` publica automáticamente las imágenes `:dev` en GHCR (`ghcr.io/virapa/zeekrmate:dev` y `ghcr.io/virapa/zeekrmate-grafana:dev`).
- **`main`**: Rama estable de producción. Al fusionar `dev` en `main` y crear una etiqueta semántica (`git tag vX.Y.Z`), el workflow `Release` compila las imágenes multi-arquitectura (`linux/amd64`, `linux/arm64`) y publica la GitHub Release con `docker-compose.yml` y `.env.example`.

## Desarrollo local

```bash
python -m venv .venv
# Activar entorno e instalar en modo editable
pip install -e ".[dev]"

# Linting y tests unitarios
ruff check src tests alembic
ruff format --check src tests
pytest tests/ --ignore=tests/integration -v

# Levantar stack Docker local (puerto Web :4000, Grafana :3300, Postgres :5432, MQTT :1883)
docker compose -f docker-compose.dev.yml up --build -d
pytest tests/integration/ -v
```
