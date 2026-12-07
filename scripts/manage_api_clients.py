#!/usr/bin/env python
"""
Gestão de clientes de API pela linha de comando.

Existe para o bootstrap: o primeiro cliente precisa ser criado antes de haver
qualquer chave válida para chamar /admin/clients. Roda contra o banco
diretamente, então precisa de DATABASE_URL apontando para o Postgres.

Uso:
    python -m scripts.manage_api_clients create files-app --permission trem:file_editor
    python -m scripts.manage_api_clients create diego-ai --permission trem:ai --permission trem:linkedin_scraper --user diego
    python -m scripts.manage_api_clients list
    python -m scripts.manage_api_clients revoke <client_id>

No servidor, dentro do container:
    docker exec -it trem-api python -m scripts.manage_api_clients list
"""

import argparse
import asyncio
import sys

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.exceptions import AppException
from app.domain.entities.permission import split_permission_key
from app.repositories.user_repository import UserRepository
from app.services.api_client_service import ApiClientService


def _session_factory():
    engine = create_async_engine(get_settings().DATABASE_URL)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def cmd_create(args) -> int:
    engine, Session = _session_factory()
    try:
        async with Session() as session:
            user_id = None
            if args.user:
                owner = await UserRepository(session).get_by_username(args.user)
                if not owner:
                    print(f"erro: usuário '{args.user}' não encontrado", file=sys.stderr)
                    return 1
                user_id = owner.id
            try:
                client, raw_key = await ApiClientService(session).create_client(
                    name=args.name,
                    permissions=args.permission,
                    description=args.description,
                    user_id=user_id,
                )
            except AppException as e:
                print(f"erro: {e.message}", file=sys.stderr)
                return 1
            await session.commit()

        print(f"cliente criado: {client.name}  (permissões: {', '.join(client.permissions)})")
        print(f"id:      {client.id}")
        print(f"api key: {raw_key}")
        print()
        print("Guarde a chave agora — ela não pode ser recuperada depois.")
        return 0
    finally:
        await engine.dispose()


async def cmd_list(args) -> int:
    engine, Session = _session_factory()
    try:
        async with Session() as session:
            clients, total = await ApiClientService(session).list_clients(limit=200)

        if not clients:
            print("nenhum cliente cadastrado")
            return 0

        print(f"{'NOME':<24} {'PERMISSÕES':<36} {'STATUS':<10} {'ÚLTIMO USO':<20} ID")
        for c in clients:
            status = "revogado" if c.revoked else "ativo"
            last = c.last_used_at.strftime("%Y-%m-%d %H:%M") if c.last_used_at else "nunca"
            permissions = ",".join(c.permissions)
            print(f"{c.name:<24} {permissions:<36} {status:<10} {last:<20} {c.id}")
        print(f"\ntotal: {total}")
        return 0
    finally:
        await engine.dispose()


async def cmd_revoke(args) -> int:
    engine, Session = _session_factory()
    try:
        async with Session() as session:
            try:
                await ApiClientService(session).revoke_client(args.client_id)
            except AppException as e:
                print(f"erro: {e.message}", file=sys.stderr)
                return 1
            await session.commit()
        print(f"cliente {args.client_id} revogado")
        return 0
    finally:
        await engine.dispose()


def _permission_key(value: str) -> str:
    try:
        split_permission_key(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e))
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description="Gestão de clientes de API")
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create", help="cria um cliente e emite a chave")
    create.add_argument("name", help="identificador, ex: flight-api")
    create.add_argument(
        "--permission",
        required=True,
        action="append",
        type=_permission_key,
        help="permissão <aplicação>:<permissão>, ex: trem:ai; repita para várias",
    )
    create.add_argument("--user", default=None, help="username do dono da chave")
    create.add_argument("--description", default=None)
    create.set_defaults(func=cmd_create)

    listing = sub.add_parser("list", help="lista os clientes cadastrados")
    listing.set_defaults(func=cmd_list)

    revoke = sub.add_parser("revoke", help="revoga a chave de um cliente")
    revoke.add_argument("client_id")
    revoke.set_defaults(func=cmd_revoke)

    args = parser.parse_args()
    return asyncio.run(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
