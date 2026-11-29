"""Dados fixos do condomínio, lidos dos arquivos de `dados/` (somente leitura)."""

import json
import re
from functools import cache

from aurora.config import PASTA_DADOS


def _ler_json(nome: str) -> list[dict]:
    return json.loads((PASTA_DADOS / nome).read_text(encoding="utf-8"))


@cache
def areas() -> dict[str, dict]:
    """Áreas comuns indexadas pelo `id`."""
    return {area["id"]: area for area in _ler_json("areas.json")}


@cache
def apartamentos() -> set[str]:
    return {apto["numero"] for apto in _ler_json("apartamentos.json")}


def reservas_iniciais() -> list[dict]:
    return _ler_json("reservas.json")


def visitantes_iniciais() -> list[dict]:
    return _ler_json("visitantes.json")


@cache
def capitulos_regulamento() -> dict[str, dict]:
    """Capítulos do regulamento, indexados pelo numeral romano.

    Cada capítulo começa num título `## Capítulo <numeral>: <assunto>` e vai até
    o título seguinte. O título geral (`# ...`) fica de fora.
    """
    texto = (PASTA_DADOS / "regulamento.md").read_text(encoding="utf-8")
    capitulos: dict[str, dict] = {}
    for bloco in re.split(r"^(?=## )", texto, flags=re.MULTILINE)[1:]:
        titulo = bloco.splitlines()[0].removeprefix("## ").strip()
        numeral, assunto = titulo.removeprefix("Capítulo ").split(":", 1)
        capitulos[numeral.strip()] = {"titulo": titulo, "assunto": assunto.strip(), "texto": bloco.strip()}
    return capitulos
