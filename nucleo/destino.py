"""Grava o arquivo no destino e confirma que ele chegou íntegro.

Validação: pasta local (pastas.saida do config.yaml) espelhando "Fontes de Dados" do SharePoint.
A confirmação relê o arquivo gravado e compara tamanho e SHA-256 com o conteúdo gerado.
"""
import hashlib
import os
from pathlib import Path

from nucleo.config import SAIDA


class FalhaNoDestino(Exception):
    pass


def gravar(conteudo: bytes, relativo: str) -> Path:
    """relativo: caminho dentro de "Fontes de Dados", ex. BI_SATISFACAO_ONVIO/RELATORIO_GERAL/112026.pdf"""
    destino = SAIDA / relativo
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_name(destino.name + ".tmp")
    tmp.write_bytes(conteudo)
    os.replace(tmp, destino)                 # o arquivo antigo só é trocado quando o novo está completo

    gravado = destino.read_bytes()
    if len(gravado) != len(conteudo) or hashlib.sha256(gravado).digest() != hashlib.sha256(conteudo).digest():
        raise FalhaNoDestino(f"o arquivo gravado em {destino} não confere com o gerado")
    return destino
