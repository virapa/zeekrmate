# Contributing to ZeekrMate

🌐 **English** | [Español](CONTRIBUTING.es.md)

## Branching Workflow

- **`dev`**: Primary development branch. All Pull Requests and feature commits target `dev`. Every push to `dev` automatically publishes `:dev` images to GHCR (`ghcr.io/virapa/zeekrmate:dev` and `ghcr.io/virapa/zeekrmate-grafana:dev`).
- **`main`**: Stable production branch. Merging `dev` into `main` and pushing a semantic tag (`git tag vX.Y.Z`) triggers the `Release` workflow to build multi-architecture images (`linux/amd64`, `linux/arm64`) and publish a GitHub Release with `docker-compose.yml` and `.env.example`.

## Local Development

```bash
python -m venv .venv
# Activate virtual environment and install in editable mode
pip install -e ".[dev]"

# Linting and unit tests
ruff check src tests alembic
ruff format --check src tests
pytest tests/ --ignore=tests/integration -v

# Start local Docker dev stack (Web :4000, Grafana :3300, Postgres :5432, MQTT :1883)
docker compose -f docker-compose.dev.yml up --build -d
pytest tests/integration/ -v
```
