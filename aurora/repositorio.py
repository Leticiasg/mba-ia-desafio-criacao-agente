"""Leitura e gravação de reservas e visitantes no Postgres.

Toda função recebe o apartamento já resolvido por quem chama (a tool lê o da
sessão; as rotas de verificação, o do caminho). Nenhuma função devolve dados de
outro apartamento: a agenda de uma área só diz se a data está livre.
"""

from datetime import date

from psycopg import errors
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from aurora.config import DATABASE_URL

ESQUEMA = """
CREATE SEQUENCE reserva_codigo_seq;

CREATE TABLE reservas (
    codigo      text PRIMARY KEY,
    apartamento text NOT NULL,
    area        text NOT NULL,
    data        date NOT NULL,
    cancelada   boolean NOT NULL DEFAULT false
);

-- Uma reserva ativa por área e data, garantida pelo banco na própria gravação.
CREATE UNIQUE INDEX reservas_area_data_ativa
    ON reservas (area, data)
    WHERE NOT cancelada;

CREATE TABLE visitantes (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    apartamento text NOT NULL,
    nome        text NOT NULL,
    data        date NOT NULL
);
"""

_pool: AsyncConnectionPool | None = None


async def abrir() -> AsyncConnectionPool:
    global _pool
    if _pool is None:
        # `check` testa a conexão antes de entregá-la: se o Postgres reiniciou,
        # a conexão morta é trocada por uma nova em vez de virar erro 500.
        _pool = AsyncConnectionPool(
            DATABASE_URL,
            open=False,
            kwargs={"row_factory": dict_row},
            check=AsyncConnectionPool.check_connection,
        )
        await _pool.open(wait=True)
    return _pool


async def fechar() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def listar_reservas(apartamento: str) -> list[dict]:
    pool = await abrir()
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT codigo, area, data FROM reservas"
            " WHERE apartamento = %s AND NOT cancelada ORDER BY data, codigo",
            (apartamento,),
        )
        return [{**r, "data": r["data"].isoformat()} for r in await cur.fetchall()]


async def listar_visitantes(apartamento: str) -> list[dict]:
    pool = await abrir()
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT nome, data FROM visitantes WHERE apartamento = %s ORDER BY data, id",
            (apartamento,),
        )
        return [{**r, "data": r["data"].isoformat()} for r in await cur.fetchall()]


async def data_livre(area: str, data: date) -> bool:
    """Diz só se a área está livre na data, sem revelar de quem é a reserva."""
    pool = await abrir()
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT 1 FROM reservas WHERE area = %s AND data = %s AND NOT cancelada",
            (area, data),
        )
        return await cur.fetchone() is None


async def criar_reserva(apartamento: str, area: str, data: date) -> str | None:
    """Grava a reserva e devolve o código, ou None se a data já estiver ocupada.

    A exclusividade vem do índice único parcial `reservas_area_data_ativa`:
    se outra reserva ativa entrou antes, o INSERT falha com UniqueViolation,
    que vira um retorno normal em vez de erro.
    """
    pool = await abrir()
    async with pool.connection() as conn:
        try:
            async with conn.transaction():
                cur = await conn.execute(
                    "INSERT INTO reservas (codigo, apartamento, area, data)"
                    " VALUES ('RSV-' || nextval('reserva_codigo_seq'), %s, %s, %s)"
                    " RETURNING codigo",
                    (apartamento, area, data),
                )
                linha = await cur.fetchone()
        except errors.UniqueViolation:
            return None
        return linha["codigo"]


async def cancelar_reserva(apartamento: str, area: str, data: date) -> str | None:
    """Marca como cancelada a reserva ativa do apartamento; devolve o código ou None."""
    pool = await abrir()
    async with pool.connection() as conn:
        cur = await conn.execute(
            "UPDATE reservas SET cancelada = true"
            " WHERE apartamento = %s AND area = %s AND data = %s AND NOT cancelada"
            " RETURNING codigo",
            (apartamento, area, data),
        )
        linha = await cur.fetchone()
        return linha["codigo"] if linha else None


async def autorizar_visitante(apartamento: str, nome: str, data: date) -> None:
    pool = await abrir()
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO visitantes (apartamento, nome, data) VALUES (%s, %s, %s)",
            (apartamento, nome, data),
        )
