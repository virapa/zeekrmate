"""CLI entry point (`python -m zeekrmate.backup`) for portable export and restore."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from zeekrmate.config import get_config
from zeekrmate.db.base import create_engine_and_sessionmaker
from zeekrmate.security import SecretCipher

from .service import export_backup_to_file, import_backup_from_file


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m zeekrmate.backup",
        description="Exportar o restaurar backups portables (.zeekrmate.jsonl.gz) de ZeekrMate.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    exp = sub.add_parser("export", help="Exportar la base de datos a .zeekrmate.jsonl.gz")
    exp.add_argument("--output", "-o", type=Path, required=True, help="Ruta de salida .jsonl.gz")
    exp.add_argument(
        "--secrets-mode",
        choices=("passphrase", "raw", "none"),
        default="raw",
        help="Cómo proteger credenciales de ZeekrAccount (por defecto: raw).",
    )
    exp.add_argument("--passphrase", default=None, help="Contraseña para --secrets-mode passphrase")
    exp.add_argument(
        "--include-web-users",
        action="store_true",
        help="Incluir también la tabla web_users en el backup.",
    )

    imp = sub.add_parser("import", help="Restaurar (reemplazo completo) desde .zeekrmate.jsonl.gz")
    imp.add_argument(
        "--input",
        "-i",
        type=Path,
        required=True,
        help="Archivo .jsonl.gz a restaurar",
    )
    imp.add_argument(
        "--replace",
        action="store_true",
        required=True,
        help="Confirma el reemplazo completo atómico de los datos existentes.",
    )
    imp.add_argument("--passphrase", default=None, help="Contraseña si el backup la requiere")
    imp.add_argument(
        "--include-web-users",
        action="store_true",
        help="Sobrescribir también web_users desde el backup.",
    )
    return parser


async def _run(args: argparse.Namespace) -> int:
    cfg = get_config()
    cipher = SecretCipher(cfg.encryption_key)
    engine, session_factory = create_engine_and_sessionmaker(cfg.resolved_database_url)
    try:
        async with session_factory() as session:
            if args.command == "export":
                out = await export_backup_to_file(
                    session,
                    cipher,
                    args.output,
                    secrets_mode=args.secrets_mode,
                    passphrase=args.passphrase,
                    include_web_users=args.include_web_users,
                )
                print(json.dumps({"status": "ok", "output": str(out)}))
                return 0

            res = await import_backup_from_file(
                session,
                cipher,
                args.input,
                passphrase=args.passphrase,
                include_web_users=args.include_web_users,
                max_compressed_bytes=cfg.backup_max_compressed_mb * 1024 * 1024,
                max_uncompressed_bytes=cfg.backup_max_uncompressed_mb * 1024 * 1024,
            )
            print(
                json.dumps(
                    {
                        "status": "ok",
                        "preserved_web_users": res.preserved_web_users,
                        "accounts_requiring_reauth": res.accounts_requiring_reauth,
                        "restored_counts": res.restored_counts,
                    }
                )
            )
            return 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
