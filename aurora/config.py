"""Configuração lida do ambiente, com valores padrão para rodar localmente."""

import os
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PASTA_DADOS = RAIZ / "dados"

DATABASE_URL = os.environ.get("DATABASE_URL") or "postgresql://aurora:aurora@localhost:5433/aurora"
ARQUIVO_SESSOES = Path(os.environ.get("ARQUIVO_SESSOES") or RAIZ / ".estado" / "sessoes.db")
