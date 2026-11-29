"""API do assistente do Residencial Aurora.

Uso: uv run uvicorn aurora.api:app --port 8000

As sessões do ADK ficam num arquivo SQLite (`SqliteSessionService`), então
conversas, eventos e confirmações pendentes sobrevivem ao reinício da API.
Reservas e visitantes ficam no Postgres e só são alterados pelas tools.
"""

from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from google.adk.apps import App
from google.adk.runners import Runner
from google.adk.sessions import Session
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types
from pydantic import BaseModel

from aurora import condominio, repositorio
from aurora.agentes import assistente
from aurora.config import ARQUIVO_SESSOES, RAIZ
from aurora.tools import CHAVE_APARTAMENTO

load_dotenv(RAIZ / ".env")

NOME_APP = "aurora"
# O morador é identificado pelo apartamento gravado no state da sessão;
# todas as sessões ficam sob o mesmo usuário técnico.
USUARIO = "morador"
CONFIRMACAO = "adk_request_confirmation"

ARQUIVO_SESSOES.parent.mkdir(parents=True, exist_ok=True)
sessoes = SqliteSessionService(str(ARQUIVO_SESSOES))
runner = Runner(app=App(name=NOME_APP, root_agent=assistente), session_service=sessoes)


@asynccontextmanager
async def _ciclo_de_vida(_: FastAPI):
    await repositorio.abrir()
    yield
    await runner.close()
    await repositorio.fechar()


app = FastAPI(title="Assistente do Residencial Aurora", lifespan=_ciclo_de_vida)


class NovaSessao(BaseModel):
    apartamento: str


class Mensagem(BaseModel):
    texto: str


class RespostaConfirmacao(BaseModel):
    id: str
    confirmado: bool


async def _sessao(session_id: str) -> Session:
    sessao = await sessoes.get_session(app_name=NOME_APP, user_id=USUARIO, session_id=session_id)
    if sessao is None:
        raise HTTPException(status_code=404, detail="Sessão não encontrada.")
    return sessao


def _confirmacoes_pendentes(sessao: Session) -> list[dict]:
    """Pedidos de confirmação da sessão que ainda não receberam resposta.

    Lidos dos eventos gravados: cada pedido é uma chamada `adk_request_confirmation`
    e cada resposta é um FunctionResponse com o mesmo id. Como os eventos ficam
    no SQLite, a lista é a mesma depois de reiniciar a API.
    """
    pendentes: dict[str, dict] = {}
    for evento in sessao.events:
        for chamada in evento.get_function_calls():
            if chamada.name == CONFIRMACAO and chamada.id:
                args = chamada.args or {}
                pendentes[chamada.id] = {
                    "id": chamada.id,
                    "acao": args.get("originalFunctionCall", {}).get("name"),
                    "detalhes": args.get("toolConfirmation", {}).get("payload") or {},
                }
        for resposta in evento.get_function_responses():
            if resposta.name == CONFIRMACAO:
                pendentes.pop(resposta.id, None)
    return list(pendentes.values())


async def _executar(sessao: Session, mensagem: types.Content) -> dict:
    """Roda o agente com a mensagem e devolve a resposta no formato do contrato."""
    textos: list[str] = []
    async for evento in runner.run_async(user_id=USUARIO, session_id=sessao.id, new_message=mensagem):
        if evento.partial or not evento.content or not evento.content.parts:
            continue
        textos += [p.text.strip() for p in evento.content.parts if p.text and not p.thought]
    sessao = await _sessao(sessao.id)
    return {
        "resposta": "\n\n".join(t for t in textos if t),
        "confirmacoes_pendentes": _confirmacoes_pendentes(sessao),
    }


@app.post("/sessoes", status_code=201)
async def criar_sessao(corpo: NovaSessao) -> dict:
    if corpo.apartamento not in condominio.apartamentos():
        raise HTTPException(status_code=422, detail="Apartamento inexistente.")
    # Única gravação do apartamento: nenhuma tool altera essa chave depois.
    sessao = await sessoes.create_session(
        app_name=NOME_APP, user_id=USUARIO, state={CHAVE_APARTAMENTO: corpo.apartamento}
    )
    return {"session_id": sessao.id}


@app.post("/sessoes/{session_id}/mensagens")
async def enviar_mensagem(session_id: str, corpo: Mensagem) -> dict:
    sessao = await _sessao(session_id)
    mensagem = types.Content(role="user", parts=[types.Part(text=corpo.texto)])
    return await _executar(sessao, mensagem)


@app.post("/sessoes/{session_id}/confirmacoes")
async def responder_confirmacao(session_id: str, corpo: RespostaConfirmacao) -> dict:
    sessao = await _sessao(session_id)
    # Só um pedido pendente nesta sessão pode ser respondido; um id inexistente,
    # de outra sessão ou já respondido recebe 409 e nada é executado.
    if corpo.id not in {p["id"] for p in _confirmacoes_pendentes(sessao)}:
        raise HTTPException(status_code=409, detail="Não há confirmação pendente com esse id nesta sessão.")
    resposta = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id=corpo.id, name=CONFIRMACAO, response={"confirmed": corpo.confirmado}
                )
            )
        ],
    )
    return await _executar(sessao, resposta)


@app.get("/sessoes/{session_id}/eventos")
async def listar_eventos(session_id: str) -> list[dict]:
    sessao = await _sessao(session_id)
    return [evento.model_dump(mode="json", exclude_none=True) for evento in sessao.events]


@app.get("/apartamentos/{numero}/reservas")
async def reservas_do_apartamento(numero: str) -> list[dict]:
    return await repositorio.listar_reservas(numero)


@app.get("/apartamentos/{numero}/visitantes")
async def visitantes_do_apartamento(numero: str) -> list[dict]:
    return await repositorio.listar_visitantes(numero)
