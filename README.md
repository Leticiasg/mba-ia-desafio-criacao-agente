# Assistente virtual do Residencial Aurora

API em Python com um assistente feito em Google ADK. O morador reserva e cancela áreas comuns, autoriza visitantes e tira dúvidas sobre o regulamento pelo chat. O modelo entende o pedido e escolhe qual agente atende e qual tool chamar. Quem decide se a ação é permitida é o código das tools, da API e do banco: se a cobrança precisa de confirmação, de qual apartamento são os dados e se a data ainda está livre.

Enunciado original: https://github.com/devfullcycle/mba-ia-desafio-criacao-agente

## Arquitetura

```text
morador ──HTTP──> API (FastAPI, aurora/api.py)
                   │  Runner do ADK + sessões em SQLite (.estado/sessoes.db)
                   ▼
                assistente (principal, sem tools)
                   │ transfer_to_agent
     ┌─────────────┼───────────────┐
     ▼             ▼               ▼
  reservas     visitantes      regulamento
     │             │               │
     └──── tools (aurora/tools.py) ┘
              │                    │
        Postgres (reservas,   dados/regulamento.md
        visitantes)           (só leitura, um capítulo por vez)
```

### Agentes

Os quatro agentes estão em `aurora/agentes.py` e usam o modelo `gemini-3.5-flash-lite`.

| Agente | Responsabilidade | Tools |
|---|---|---|
| `assistente` | Principal. Entende o pedido e transfere para o especialista do assunto. Não executa nada e não recebe o regulamento. | nenhuma |
| `reservas` | Listar as reservas do apartamento, verificar se uma área está livre numa data, reservar e cancelar. | `listar_minhas_reservas`, `consultar_disponibilidade`, `reservar_area`, `cancelar_minha_reserva` |
| `visitantes` | Listar os visitantes autorizados e autorizar uma entrada. | `listar_meus_visitantes`, `autorizar_visitante` |
| `regulamento` | Responder dúvidas sobre o regulamento, consultando só o capítulo do assunto. | `consultar_regulamento` |

Os três especialistas estão em `sub_agents` do principal e são acionados por transferência (`transfer_to_agent`, modo `chat`, o padrão do ADK). Um especialista também pode transferir para outro quando o pedido muda de assunto.

A transferência foi escolhida por causa da confirmação de ações. No ADK 2.15.1, um agente usado como `AgentTool` roda numa sessão interna em memória, que é descartada no fim da chamada. Se uma tool desse agente parar para esperar confirmação, ela nunca volta a rodar, e o próprio ADK avisa isso e recomenda `sub_agents` (`google/adk/tools/agent_tool.py`). Com a transferência, o especialista roda na sessão do morador, que fica gravada, e a resposta da confirmação chega até ele.

A divisão em três especialistas segue os três assuntos do condomínio. Cada um recebe só as tools do seu assunto, e o regulamento fica isolado num agente que não mexe em reservas nem visitantes.

Os especialistas rodam com `include_contents="none"`. Cada um recebe só a mensagem atual do morador e as chamadas de tool feitas para responder a ela, sem as mensagens anteriores da conversa. O motivo veio de uma execução manual de uma conversa longa pela API: com as mensagens anteriores, o especialista de visitantes deixou de autorizar a visitante pedida na mensagem atual e voltou a responder a uma pergunta antiga sobre o apartamento 302, que outro agente já tinha atendido. Mudar a instrução não resolveu. Sem as mensagens anteriores, a mesma conversa foi do começo ao fim sem erro.

A confirmação continua funcionando assim. Quando chega a resposta de uma confirmação, o ADK entrega ao especialista a chamada de tool que estava esperando essa resposta, e a tool roda de novo com ela. O principal continua recebendo a conversa inteira. O lado ruim da escolha: se um especialista fizer uma pergunta ao morador, na mensagem seguinte ele não vê o que perguntou, então o pedido precisa vir completo (área, data, nome).

O modelo é o mesmo nos quatro agentes. Em 29/11/2026, `gemini-3.6-flash` e `gemini-3.8-flash` devolviam `503 UNAVAILABLE` (alta demanda) e o `gemini-3.5-flash-lite` respondia. Erros 429 (cota) e 503 são repetidos automaticamente até cinco tentativas, com esperas de 5, 10, 20 e 30 segundos (`retry_options` em `MODELO`). Se ainda assim falhar, a API devolve 500.

### Dados e sessões

- `dados/` só é lido. O comando de restauração recria as tabelas no Postgres a partir desses arquivos.
- Reservas e visitantes ficam no Postgres (container `postgres:18.7-alpine`, `docker-compose.yml`). Só as tools gravam neles; as rotas `/apartamentos/...` leem direto do banco, sem passar pelo modelo.
- Cancelar marca a reserva como cancelada, sem apagar a linha.
- O código de reserva nova é `RSV-` mais o número de uma sequência do Postgres (`reserva_codigo_seq`), que começa acima do maior código de `dados/reservas.json`. A sequência só avança, então nenhum código se repete, nem o de uma reserva cancelada. Uma gravação recusada também consome um número, e por isso podem ficar buracos entre os códigos.
- As sessões do ADK (state, eventos, confirmações pendentes) ficam em SQLite, no arquivo `.estado/sessoes.db` (`SqliteSessionService`).
- A restauração volta reservas e visitantes ao estado de `dados/`, reinicia a sequência de códigos e apaga as sessões.

### Confirmação pela API

Quando uma tool pede confirmação, o ADK grava na sessão uma chamada `adk_request_confirmation` com a chamada original e o `payload`. A API lê essas chamadas nos eventos e gera com elas a lista `confirmacoes_pendentes`: `acao` é o nome da tool pausada (`reservar_area` ou `autorizar_visitante`) e `detalhes` é o payload (`{area, data, taxa}` ou `{nome, data}`). A rota de confirmações responde ao ADK com um `FunctionResponse` de mesmo `id`, nome `adk_request_confirmation` e `{"confirmed": true|false}`, enviado como nova mensagem na mesma sessão. O ADK acha a chamada original na sessão e executa a tool de novo, agora com a resposta em `tool_context.tool_confirmation`.

## Garantias

### Garantia 1: cobrança ou acesso só com confirmação

`aurora/tools.py`, em `reservar_area`:

```python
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
```

`autorizar_visitante`, no mesmo arquivo, pede confirmação sempre, com `payload={"nome": nome, "data": data}`, e só chama `repositorio.autorizar_visitante` depois de `confirmacao.confirmed`.

`aurora/api.py`, em `responder_confirmacao`:

```python
    if corpo.id not in {p["id"] for p in _confirmacoes_pendentes(sessao)}:
        raise HTTPException(status_code=409, detail="Não há confirmação pendente com esse id nesta sessão.")
```

`_confirmacoes_pendentes`, no mesmo arquivo, lista os pedidos `adk_request_confirmation` da sessão que ainda não têm `FunctionResponse` com o mesmo `id`.

Por que não depende do modelo: é a tool que decide se precisa de confirmação. Na reserva, ela lê a taxa da área em `dados/areas.json` e pede confirmação quando a taxa é maior que zero; a quadra, com taxa 0, não pede. No visitante, pede sempre. A gravação só acontece quando `tool_context.tool_confirmation` existe e está aprovada, e esse valor só aparece quando a rota de confirmações envia o `FunctionResponse`. Texto na conversa, como "já estou confirmando aqui", nunca vira `tool_confirmation`: se o modelo chamar a tool de novo, o resultado é outro pedido pendente. A lista de pendentes vem dos eventos da sessão, então um `id` de outra sessão, inexistente ou já respondido não está nela e recebe 409 antes de qualquer execução.

### Garantia 2: cada sessão pertence a um apartamento

`aurora/api.py`, em `criar_sessao`, é o único lugar que grava o apartamento:

```python
    # Única gravação do apartamento: nenhuma tool altera essa chave depois.
    sessao = await sessoes.create_session(
        app_name=NOME_APP, user_id=USUARIO, state={CHAVE_APARTAMENTO: corpo.apartamento}
    )
```

`aurora/tools.py`, usado por todas as tools que leem ou gravam dados de um apartamento:

```python
def _apartamento(tool_context: ToolContext) -> str:
    apartamento = tool_context.state.get(CHAVE_APARTAMENTO)
    if apartamento not in condominio.apartamentos():
        raise _Recusa("Sessão sem apartamento válido.")
    return apartamento
```

`aurora/repositorio.py`: as consultas e o cancelamento filtram pelo apartamento recebido (`WHERE apartamento = %s AND area = %s AND data = %s AND NOT cancelada`), e `data_livre` devolve só verdadeiro ou falso:

```python
async def data_livre(area: str, data: date) -> bool:
    """Diz só se a área está livre na data, sem revelar de quem é a reserva."""
```

Por que não depende do modelo: nenhuma tool tem parâmetro de apartamento (os parâmetros são só `area`, `data`, `nome` e `capitulo`), então o modelo não tem como pedir dados de outro apartamento, nem quando o morador diz ser do 302. O apartamento vem do state, gravado pela API na criação da sessão e validado contra `dados/apartamentos.json` em cada chamada. Os retornos também não carregam dado alheio: a consulta de disponibilidade responde só `livre` ou `ocupada`, a tentativa de reservar uma data ocupada volta como "A área ... já está ocupada em ..." sem código nem dono, e cancelar a reserva de outro apartamento volta como `nao_encontrada`, sem código. Como esses retornos são o que entra nos eventos, o modelo não tem o dado alheio para repetir.

### Garantia 3: nada se perde no reinício

`aurora/api.py`:

```python
ARQUIVO_SESSOES.parent.mkdir(parents=True, exist_ok=True)
sessoes = SqliteSessionService(str(ARQUIVO_SESSOES))
runner = Runner(app=App(name=NOME_APP, root_agent=assistente), session_service=sessoes)
```

`docker-compose.yml`, com o volume do Postgres:

```yaml
    volumes:
      - pgdata:/var/lib/postgresql
```

`aurora/repositorio.py`, em `criar_reserva`, com o código tirado da sequência do banco:

```python
                    " VALUES ('RSV-' || nextval('reserva_codigo_seq'), %s, %s, %s)"
```

Por que não depende do modelo: sessões, eventos e state ficam no arquivo SQLite; reservas, visitantes e a sequência de códigos ficam no volume do Postgres. Nada disso fica na memória do processo. Depois de parar e subir a API com o mesmo comando, o `Runner` lê a sessão do arquivo e a conversa continua de onde parou. A lista de confirmações pendentes também é recalculada a partir dos eventos gravados, então uma pendência criada antes do reinício pode ser aprovada depois dele. O pool de conexões testa cada conexão antes de entregá-la (`check=AsyncConnectionPool.check_connection`), então, se o Postgres reiniciar com a API no ar, ela volta a responder sem precisar ser reiniciada.

### Garantia 4: o regulamento é consultado, não carregado

`aurora/agentes.py`: o `assistente` não tem tools nem o regulamento na instrução, só a descrição dos três especialistas.

`aurora/tools.py`:

```python
def consultar_regulamento(capitulo: str) -> dict:
    """Devolve o texto de um único capítulo do regulamento interno.

    Escolha o capítulo cujo assunto responde à dúvida e consulte só ele.
    """
    encontrado = condominio.capitulos_regulamento().get(capitulo.strip().upper())
```

`aurora/condominio.py`, em `capitulos_regulamento`, separa `dados/regulamento.md` nos capítulos `## Capítulo <numeral>: <assunto>`, indexados pelo numeral romano.

O sumário com os títulos dos capítulos vai na descrição da tool, que o modelo recebe na declaração da função e que não entra nos eventos:

```python
consultar_regulamento.__doc__ += "\n    Capítulos:\n" + "".join(
    f"        {numeral}: {cap['assunto']}\n" for numeral, cap in condominio.capitulos_regulamento().items()
) + """
```

Por que não depende do modelo: o regulamento só chega à conversa pelo retorno dessa tool, e cada chamada devolve um capítulo e nada além dele. Não existe chamada que traga o texto inteiro, e o principal nunca recebe nenhum trecho. A escolha do capítulo fica com o modelo do `regulamento`, guiado pelo sumário; a instrução manda consultar só o capítulo do assunto. Nas execuções manuais da pergunta sobre a piscina aos domingos, houve uma única chamada, ao capítulo IV, e nenhuma linha de outro capítulo nos eventos.

### Garantia 5: dois moradores, uma reserva

`aurora/repositorio.py`, no `ESQUEMA`:

```sql
-- Uma reserva ativa por área e data, garantida pelo banco na própria gravação.
CREATE UNIQUE INDEX reservas_area_data_ativa
    ON reservas (area, data)
    WHERE NOT cancelada;
```

Em `criar_reserva`, no mesmo arquivo:

```python
        except errors.UniqueViolation:
            return None
```

`aurora/tools.py`, em `reservar_area`:

```python
    # A exclusividade é garantida pelo banco no INSERT (índice único parcial).
    codigo = await repositorio.criar_reserva(apartamento, area, dia)
    if codigo is None:
        return _ocupada(area, data)
```

Por que não depende do modelo: o índice único parcial faz o Postgres aceitar uma só reserva ativa por área e data no momento do `INSERT`. Quando duas aprovações chegam juntas, a segunda gravação falha com `UniqueViolation`, que vira `None` e depois `status: ocupada`, e a API responde 200 com uma mensagem normal. A verificação com `data_livre` antes da confirmação serve só para não pedir ao morador que aprove a cobrança de uma data já ocupada; a exclusividade não depende dela. Como o índice vale só para reservas não canceladas, uma data cancelada pode ser reservada de novo.

## Como rodar

### Pré-requisitos

- [uv](https://docs.astral.sh/uv/). O projeto pede Python 3.13 (`.python-version`).
- Docker com Docker Compose, para o Postgres.
- Uma chave da Gemini API criada no Google AI Studio.
- Portas livres: 5433 (Postgres no host) e 8000 (API).

### Variáveis do `.env`

```bash
cp .env.example .env
```

| Variável | O que é |
|---|---|
| `GOOGLE_API_KEY` | Chave da Gemini API do Google AI Studio. |

Duas variáveis opcionais têm valor padrão em `aurora/config.py`. Elas são lidas só do ambiente do shell, não do `.env`, e precisam ser as mesmas na restauração e na subida da API:

| Variável | Padrão |
|---|---|
| `DATABASE_URL` | `postgresql://aurora:aurora@localhost:5433/aurora`, o banco do `docker-compose.yml`. Usuário e senha `aurora` servem só para o banco local. |
| `ARQUIVO_SESSOES` | `.estado/sessoes.db`, o arquivo SQLite das sessões. |

### Instalar as dependências

```bash
uv sync
```

### Subir o banco

```bash
docker compose up -d --wait
```

Sobe o Postgres (serviço `db`) e espera o healthcheck. A API roda no host e fala com o banco por `localhost:5433`.

### Restaurar os dados iniciais

```bash
uv run python -m aurora.restaurar
```

Volta reservas e visitantes ao estado de `dados/`, reinicia a sequência de códigos e apaga as sessões. Rode com a API parada: com ela no ar, o arquivo de sessões que ela abriu é apagado e a criação de sessão passa a falhar.

### Subir a API

```bash
uv run uvicorn aurora.api:app --port 8000
```

A API responde em `http://localhost:8000`. Na subida, o ADK avisa que o app transfere entre agentes sem `context_cache_config`; o aviso é esperado, porque o cache de contexto não foi ligado (os prompts ficam abaixo do mínimo de 4096 tokens do cache e o Flash-Lite não tem cache no plano gratuito).

Para conferir os dados iniciais:

```bash
curl http://localhost:8000/apartamentos/101/reservas
```

```bash
curl http://localhost:8000/apartamentos/302/visitantes
```

### Rotas

| Rota | O que faz |
|---|---|
| `POST /sessoes` | Cria a sessão de um apartamento: `{"apartamento": "101"}` → `201 {"session_id"}`. Apartamento fora de `dados/apartamentos.json` recebe 422. |
| `POST /sessoes/{id}/mensagens` | Envia `{"texto"}` e devolve `{"resposta", "confirmacoes_pendentes"}`. |
| `POST /sessoes/{id}/confirmacoes` | Responde `{"id", "confirmado"}` a uma confirmação pendente da sessão; qualquer outro `id` recebe 409. |
| `GET /sessoes/{id}/eventos` | Todos os eventos da sessão, em ordem. |
| `GET /apartamentos/{n}/reservas` | Reservas ativas do apartamento, lidas do banco. |
| `GET /apartamentos/{n}/visitantes` | Visitantes autorizados do apartamento, lidos do banco. |

As rotas com `{id}` devolvem 404 para sessão inexistente.

### Cota do Gemini

No plano gratuito, o `gemini-3.5-flash-lite` aceita 15 chamadas por minuto, e cada mensagem gasta de duas a quatro. Numa sequência rápida de mensagens a cota pode estourar; a API espera e repete sozinha, então algumas respostas demoram mais.
