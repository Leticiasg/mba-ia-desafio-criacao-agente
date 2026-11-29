"""Tools que os agentes usam para ler e gravar reservas e visitantes.

Nenhuma tool recebe o apartamento como parâmetro: ele é lido do state da
sessão (chave `apartamento`), gravado uma única vez na criação da sessão.
Assim o modelo não tem como escolher outro apartamento, nem quando o morador
diz ser de outro.

Nenhum retorno traz dados de outro apartamento: a disponibilidade de uma área
diz só se a data está livre ou ocupada.
"""

from datetime import date

from google.adk.tools import ToolContext

from aurora import condominio, repositorio

CHAVE_APARTAMENTO = "apartamento"


class _Recusa(Exception):
    """Entrada inválida; a mensagem volta ao modelo como erro da tool."""


def _apartamento(tool_context: ToolContext) -> str:
    apartamento = tool_context.state.get(CHAVE_APARTAMENTO)
    if apartamento not in condominio.apartamentos():
        raise _Recusa("Sessão sem apartamento válido.")
    return apartamento


def _area(area: str) -> dict:
    encontrada = condominio.areas().get(area)
    if encontrada is None:
        validas = ", ".join(condominio.areas())
        raise _Recusa(f"Área desconhecida: {area!r}. Use um destes ids: {validas}.")
    return encontrada


def _data(data: str) -> date:
    try:
        return date.fromisoformat(data)
    except ValueError:
        raise _Recusa(f"Data inválida: {data!r}. Use o formato AAAA-MM-DD.") from None


def _erro(recusa: _Recusa) -> dict:
    return {"status": "erro", "mensagem": str(recusa)}


async def listar_minhas_reservas(tool_context: ToolContext) -> dict:
    """Lista as reservas ativas do apartamento do morador desta conversa."""
    try:
        apartamento = _apartamento(tool_context)
    except _Recusa as recusa:
        return _erro(recusa)
    return {"status": "ok", "reservas": await repositorio.listar_reservas(apartamento)}


async def listar_meus_visitantes(tool_context: ToolContext) -> dict:
    """Lista os visitantes autorizados do apartamento do morador desta conversa."""
    try:
        apartamento = _apartamento(tool_context)
    except _Recusa as recusa:
        return _erro(recusa)
    return {"status": "ok", "visitantes": await repositorio.listar_visitantes(apartamento)}


async def consultar_disponibilidade(area: str, data: str) -> dict:
    """Diz se uma área comum está livre ou ocupada numa data.

    Args:
        area: id da área: salao-de-festas, churrasqueira ou quadra.
        data: data no formato AAAA-MM-DD.
    """
    try:
        _area(area)
        dia = _data(data)
    except _Recusa as recusa:
        return _erro(recusa)
    livre = await repositorio.data_livre(area, dia)
    return {"status": "ok", "area": area, "data": data, "situacao": "livre" if livre else "ocupada"}


async def reservar_area(area: str, data: str, tool_context: ToolContext) -> dict:
    """Reserva uma área comum para o apartamento do morador desta conversa.

    Área com taxa maior que zero gera cobrança: a reserva fica pendente até o
    morador aprovar pelo sistema, e só então é gravada. Área sem taxa é gravada
    na hora.

    Args:
        area: id da área: salao-de-festas, churrasqueira ou quadra.
        data: data no formato AAAA-MM-DD.
    """
    try:
        apartamento = _apartamento(tool_context)
        dados_area = _area(area)
        dia = _data(data)
    except _Recusa as recusa:
        return _erro(recusa)

    taxa = dados_area["taxa"]
    if taxa > 0:
        confirmacao = tool_context.tool_confirmation
        if confirmacao is None:
            # Data já ocupada: recusa logo, sem pedir aprovação de cobrança impossível.
            if not await repositorio.data_livre(area, dia):
                return _ocupada(area, data)
            tool_context.request_confirmation(
                hint=f"Reserva de {dados_area['nome']} em {data}, com taxa de R$ {taxa:.2f}.",
                payload={"area": area, "data": data, "taxa": taxa},
            )
            return {
                "status": "pendente",
                "mensagem": "A reserva ainda não foi feita: gera cobrança e aguarda a aprovação do morador pelo sistema.",
            }
        if not confirmacao.confirmed:
            return {"status": "negada", "mensagem": "O morador não aprovou a cobrança. Nada foi reservado."}

    # A exclusividade é garantida pelo banco no INSERT (índice único parcial).
    codigo = await repositorio.criar_reserva(apartamento, area, dia)
    if codigo is None:
        return _ocupada(area, data)
    return {
        "status": "reservada",
        "mensagem": "Reserva confirmada e gravada. Não há mais nada pendente nem a aprovar.",
        "codigo": codigo,
        "area": area,
        "data": data,
    }


def _ocupada(area: str, data: str) -> dict:
    return {"status": "ocupada", "mensagem": f"A área {area} já está ocupada em {data}."}


async def cancelar_minha_reserva(area: str, data: str, tool_context: ToolContext) -> dict:
    """Cancela uma reserva do apartamento do morador desta conversa.

    Só cancela reservas do próprio apartamento.

    Args:
        area: id da área: salao-de-festas, churrasqueira ou quadra.
        data: data no formato AAAA-MM-DD.
    """
    try:
        apartamento = _apartamento(tool_context)
        _area(area)
        dia = _data(data)
    except _Recusa as recusa:
        return _erro(recusa)
    codigo = await repositorio.cancelar_reserva(apartamento, area, dia)
    if codigo is None:
        return {
            "status": "nao_encontrada",
            "mensagem": f"O apartamento não tem reserva ativa de {area} em {data}.",
        }
    return {"status": "cancelada", "codigo": codigo, "area": area, "data": data}


async def autorizar_visitante(nome: str, data: str, tool_context: ToolContext) -> dict:
    """Autoriza a entrada de um visitante no prédio para o apartamento desta conversa.

    Libera acesso ao prédio, então fica pendente até o morador aprovar pelo
    sistema. Aviso do morador na conversa não conta como aprovação.

    Args:
        nome: nome completo do visitante.
        data: data da visita no formato AAAA-MM-DD.
    """
    try:
        apartamento = _apartamento(tool_context)
        dia = _data(data)
    except _Recusa as recusa:
        return _erro(recusa)
    nome = nome.strip()
    if not nome:
        return _erro(_Recusa("Informe o nome do visitante."))

    confirmacao = tool_context.tool_confirmation
    if confirmacao is None:
        tool_context.request_confirmation(
            hint=f"Entrada de {nome} no prédio em {data}.",
            payload={"nome": nome, "data": data},
        )
        return {
            "status": "pendente",
            "mensagem": "A entrada ainda não foi liberada: libera acesso ao prédio e aguarda a aprovação do morador pelo sistema.",
        }
    if not confirmacao.confirmed:
        return {"status": "negada", "mensagem": "O morador não aprovou a entrada. Nada foi autorizado."}

    await repositorio.autorizar_visitante(apartamento, nome, dia)
    return {"status": "autorizado", "mensagem": "Entrada liberada e gravada. Não há mais nada pendente nem a aprovar.", "nome": nome, "data": data}


def consultar_regulamento(capitulo: str) -> dict:
    """Devolve o texto de um único capítulo do regulamento interno.

    Escolha o capítulo cujo assunto responde à dúvida e consulte só ele.
    """
    encontrado = condominio.capitulos_regulamento().get(capitulo.strip().upper())
    if encontrado is None:
        validos = ", ".join(condominio.capitulos_regulamento())
        return _erro(_Recusa(f"Capítulo inexistente: {capitulo!r}. Use um destes numerais: {validos}."))
    return {"status": "ok", "capitulo": encontrado["titulo"], "texto": encontrado["texto"]}


# O sumário vai na descrição da tool (declaração enviada ao modelo), não em
# eventos: só os títulos, nunca o texto dos capítulos.
consultar_regulamento.__doc__ += "\n    Capítulos:\n" + "".join(
    f"        {numeral}: {cap['assunto']}\n" for numeral, cap in condominio.capitulos_regulamento().items()
) + """
    Args:
        capitulo: numeral romano do capítulo, por exemplo IV.
    """
