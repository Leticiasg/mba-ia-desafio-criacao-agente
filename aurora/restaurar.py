"""Volta reservas e visitantes ao estado de `dados/` e apaga as sessões.

Uso: uv run python -m aurora.restaurar

Os arquivos de `dados/` só são lidos. As tabelas são recriadas do zero, e a
sequência de códigos recomeça logo acima do maior código de `dados/reservas.json`.
"""

import asyncio

import psycopg

from aurora import condominio
from aurora.config import ARQUIVO_SESSOES, DATABASE_URL
from aurora.repositorio import ESQUEMA


def _numero(codigo: str) -> int:
    return int(codigo.removeprefix("RSV-"))


async def restaurar() -> None:
    reservas = condominio.reservas_iniciais()
    visitantes = condominio.visitantes_iniciais()

    async with await psycopg.AsyncConnection.connect(DATABASE_URL) as conn:
        async with conn.transaction():
            await conn.execute(
                "DROP TABLE IF EXISTS reservas, visitantes;"
                " DROP SEQUENCE IF EXISTS reserva_codigo_seq;"
            )
            await conn.execute(ESQUEMA)
            async with conn.cursor() as cur:
                await cur.executemany(
                    "INSERT INTO reservas (codigo, apartamento, area, data) VALUES (%s, %s, %s, %s)",
                    [(r["codigo"], r["apartamento"], r["area"], r["data"]) for r in reservas],
                )
                await cur.executemany(
                    "INSERT INTO visitantes (apartamento, nome, data) VALUES (%s, %s, %s)",
                    [(v["apartamento"], v["nome"], v["data"]) for v in visitantes],
                )
            maior = max(_numero(r["codigo"]) for r in reservas)
            await conn.execute("SELECT setval('reserva_codigo_seq', %s)", (maior,))

    for arquivo in ARQUIVO_SESSOES.parent.glob(ARQUIVO_SESSOES.name + "*"):
        arquivo.unlink()

    print(f"Restaurado: {len(reservas)} reservas, {len(visitantes)} visitantes; sessões apagadas.")


if __name__ == "__main__":
    asyncio.run(restaurar())
