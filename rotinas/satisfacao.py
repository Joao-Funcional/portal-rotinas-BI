"""Satisfação Onvio: 8 PDFs "Solicitação de Serviço por Avaliação" do mês da competência.

Cada PDF vai para a pasta do seu relatório com o nome MMAAAA.pdf (ex.: 112026.pdf).
Mês sem avaliações (HTTP 400 EmptyReport): só informa e encerra, sem gerar arquivo.
"""
import io
import json
from calendar import monthrange

from pypdf import PdfReader

from conectores.onvio_portal import PortalOnvio
from nucleo.config import Resultado
from nucleo.destino import gravar
from nucleo.registro import coletar, log

PASTA = "BI_SATISFACAO_ONVIO"
URL_GERAL = "service-requesting/v1/tickets/generic/service-requests-group-by/evaluation"
URL_FOLHA = "br-payroll-sr/v1/reports/service-requests-group-by/evaluation"

# pasta de destino, requestType da API e o "Tipo de solicitação" impresso no PDF
RELATORIOS = [
    ("RELATORIO_GERAL", None, None),
    ("RELATORIO_AFASTAMENTO_EMPREGADO", "EMPLOYEE_LEAVE", "Afastamento de Empregado"),
    ("RELATORIO_AVISO_PREVIO_FERIAS", "PRIOR_NOTICE_OF_VACATION", "Aviso Prévio de Férias"),
    ("RELATORIO_AVISO_PREVIO_RESCISAO", "PRIOR_NOTICE_OF_TERMINATION", "Aviso Prévio de Rescisão"),
    ("RELATORIO_CADASTRO_FUNCIONARIOS_FOLHA", "PAYROLL_REGISTRATION", "Cadastro de Empregados"),
    ("RELATORIO_CALCULO_FERIAS", "VACATION_CALCULATION", "Cálculo de Férias"),
    ("RELATORIO_CALCULO_RESCISAO", "TERMINATION_CALCULATION", "Cálculo de Rescisão"),
    ("RELATORIO_LANCAMENTOS_RUBRICAS_FOLHA", "PAYROLL_ENTRIES", "Lançamento de Eventos"),
]


def validar(pdf: bytes, tipo: str | None, periodo: str) -> None:
    """Confere que é um PDF e que traz o período e o tipo esperados (evita arquivo na pasta errada)."""
    if not pdf.startswith(b"%PDF"):
        raise ValueError(f"a API não devolveu um PDF (início: {pdf[:60]!r})")
    texto = PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
    if periodo not in texto:
        raise ValueError(f"o PDF não traz o período {periodo}")
    if tipo and f"Tipo de solicitação: {tipo}" not in texto:
        raise ValueError(f"o PDF não é do tipo '{tipo}'")
    if not tipo and "Tipo de solicitação:" in texto:
        raise ValueError("o relatório Geral veio com um tipo de solicitação")


def executar(ano: int, mes: int) -> list[Resultado]:
    ultimo = monthrange(ano, mes)[1]
    periodo = f"01/{mes:02d}/{ano} até {ultimo:02d}/{mes:02d}/{ano}"
    nome_arquivo = f"{mes:02d}{ano}.pdf"
    onvio = PortalOnvio()
    resultados = []
    for pasta, request_type, tipo in RELATORIOS:
        avisos = coletar()
        itens = [{"by": "created", "op": "GE", "value": f"{ano}-{mes:02d}-01T00:00:00"},
                 {"by": "created", "op": "LE", "value": f"{ano}-{mes:02d}-{ultimo:02d}T23:59:59"}]
        if request_type:
            itens.insert(0, {"by": "requestType", "op": "EQ", "value": request_type})
        filtro = json.dumps({"groups": [{"useOr": False, "items": itens}]}, separators=(",", ":"))
        try:
            r = onvio.get(URL_FOLHA if request_type else URL_GERAL, params={"filter": filtro, "timezone": "-3"})
            if r.status_code == 400 and "EmptyReport" in r.text:
                log.info("%s: sem avaliações em %02d/%d; nenhum arquivo gerado.", pasta, mes, ano)
                resultados.append(Resultado(pasta, "sem_dados", f"sem avaliações em {mes:02d}/{ano}; pendência encerrada"))
                continue
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            validar(r.content, tipo, periodo)
            caminho = gravar(r.content, f"{PASTA}/{pasta}/{nome_arquivo}")
            log.info("%s OK: %d bytes em %s", pasta, len(r.content), caminho)
            resultados.append(Resultado(pasta, "ok", f"{len(r.content):,} bytes".replace(",", "."), caminho, tuple(avisos)))
        except Exception as exc:
            log.error("%s ERRO: %s", pasta, exc)
            resultados.append(Resultado(pasta, "erro", str(exc), None, tuple(avisos)))
    return resultados
