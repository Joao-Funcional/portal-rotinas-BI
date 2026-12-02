"""Configuração (config.yaml) e tipos comuns às rotinas."""
from pathlib import Path
from typing import NamedTuple

import yaml

RAIZ = Path(__file__).resolve().parent.parent

with open(RAIZ / "config.yaml", encoding="utf-8") as _f:
    CONFIG = yaml.safe_load(_f)

AMBIENTE = CONFIG["ambiente"]
SAIDA = Path(CONFIG["pastas"]["saida"])
LOGS = Path(CONFIG["pastas"]["logs"])
DADOS = Path(CONFIG["pastas"]["dados"])
for _p in (SAIDA, LOGS, DADOS):
    _p.mkdir(parents=True, exist_ok=True)


class Resultado(NamedTuple):
    """Uma entrega da rotina (um arquivo)."""
    nome: str
    status: str                 # ok | sem_dados | pulado | erro
    detalhe: str
    caminho: str | None = None              # link do SharePoint ou caminho local
    avisos: tuple[str, ...] = ()
