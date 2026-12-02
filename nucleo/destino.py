"""Grava o arquivo e confirma que ele chegou íntegro.

Sempre grava a cópia local em pastas.saida (mesma estrutura de "Fontes de Dados"), conferindo tamanho e
SHA-256. Com destino: sharepoint no config.yaml, envia também ao SharePoint e confere tamanho e
quickXorHash no próprio SharePoint. A entrega só é dada como feita depois dessa confirmação.
"""
import hashlib
import os

from nucleo.config import CONFIG, SAIDA
from nucleo.registro import log

DESTINO = CONFIG.get("destino", "pasta")
_sharepoint = None


class FalhaNoDestino(Exception):
    pass


def sharepoint():
    global _sharepoint
    if _sharepoint is None:
        from destinos.sharepoint import SharePoint
        sp = CONFIG["sharepoint"]
        _sharepoint = SharePoint(sp["site"], sp["biblioteca"], sp["raiz"])
    return _sharepoint


def gravar(conteudo: bytes, relativo: str) -> str:
    """relativo: caminho dentro de "Fontes de Dados", ex. BI_SATISFACAO_ONVIO/RELATORIO_GERAL/112026.pdf.
    Devolve onde o arquivo foi confirmado (link do SharePoint ou caminho local)."""
    destino = SAIDA / relativo
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_name(destino.name + ".tmp")
    tmp.write_bytes(conteudo)
    os.replace(tmp, destino)                 # o arquivo antigo só é trocado quando o novo está completo
    gravado = destino.read_bytes()
    if len(gravado) != len(conteudo) or hashlib.sha256(gravado).digest() != hashlib.sha256(conteudo).digest():
        raise FalhaNoDestino(f"o arquivo gravado em {destino} não confere com o gerado")
    if DESTINO != "sharepoint":
        return str(destino)

    item = sharepoint().enviar(conteudo, relativo)
    if item.get("_observacao"):
        log.info("%s: %s", relativo, item["_observacao"])
    return item["webUrl"]
