#!/usr/bin/env sh
set -eu

alembic upgrade head
exec uvicorn zeekrmate.web.app:app --host 0.0.0.0 --port 4000 ${UVICORN_EXTRA_ARGS:-}
