"""Volumetria Tarefas TP: relatório de Tarefas do Gestta do mês da competência, com "Competência" marcada.

Só roda a partir do 6º dia útil do mês seguinte (depois do 5º), para pegar o mês fechado.
Arquivo: BI_SATISFACAO_ONVIO/VOLUMETRIA_TAREFAS/Gestta_Tarefas MM-AAAA.xlsx, aba Gestta_Tarefas,
mesmas 16 colunas e formatação do Excel do site (mesma conversão do gestta.py).
"""
import io
from calendar import monthrange
from datetime import date

import pandas as pd

from conectores.gestta_api import Gestta, lista
from nucleo import calendario
from nucleo.config import CONFIG, Resultado
from nucleo.destino import gravar
from nucleo.registro import coletar, log

PASTA = "BI_SATISFACAO_ONVIO/VOLUMETRIA_TAREFAS"
ABA = "Gestta_Tarefas"
TZ = "America/Sao_Paulo"

COLUNAS = {
    "name": "Tarefa - Nome", "id": "Tarefa - ID", "customer.cnpj": "Cliente - CNPJ",
    "customer.code": "Cliente - Código", "customer.name": "Cliente - Nome",
    "company_department.name": "Empresa - Departamento", "company.name": "Empresa - Nome",
    "concluded_by.name": "Tarefa - Concluído por", "conclusion_date": "Tarefa - Data de conclusão (completa)",
    "_due_date": "Tarefa - Data de Vencimento (completa)", "owner.name": "Tarefa - Responsável",
    "status": "Tarefa - Status", "subtype": "Tarefa - Subtipo", "type": "Tarefa - Tipo",
    "customer.monthly_payment": "Cliente - Valor da Mensalidade", "value": "Tarefa - Valor",
}
DATAS = ["Tarefa - Data de conclusão (completa)", "Tarefa - Data de Vencimento (completa)"]
TRADUCAO = {
    "Tarefa - Status": {"OPEN": "Abertas", "DONE": "Concluídas", "DISCONSIDERED": "Desconsideradas",
                        "IMPEDIMENT": "Impedimentos"},
    "Tarefa - Tipo": {"RECURRENT": "Recorrentes", "SERVICE_ORDER": "Solicitações de serviço"},
    "Tarefa - Subtipo": {"MANUAL": "Recorrentes manuais", "AUTOMATIC": "Recorrentes automáticas",
                         "WORKFLOW": "Workflows", "TEMPLATE": "Ordens de serviço padronizadas",
                         "FREE": "Ordens de serviço livres"},
}


def para_data(serie: pd.Series) -> pd.Series:
    """A API manda UTC; o Excel do site mostra a data no fuso -03:00."""
    return pd.to_datetime(serie, utc=True).dt.tz_convert(TZ).dt.tz_localize(None).dt.normalize()


def unificar_caixa(serie: pd.Series) -> pd.Series:
    """Nomes que diferem só por maiúscula/minúscula usam a grafia da 1ª ocorrência (como o site)."""
    if not serie.notna().any():
        return serie
    return serie.groupby(serie.str.casefold()).transform("first").fillna(serie)


def montar(dados: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(dados)
    faltando = [c for c in COLUNAS if c not in df.columns]
    if faltando and len(df):
        log.warning("Chaves não encontradas no JSON (colunas ficam vazias): %s", faltando)
    df = df.reindex(columns=list(COLUNAS)).rename(columns=COLUNAS)
    for c in DATAS:
        df[c] = para_data(df[c])
    for col, mapa in TRADUCAO.items():
        novos = sorted(set(df[col].dropna()) - set(mapa) - set(mapa.values()))
        if novos:
            log.warning("Valores sem tradução em '%s': %s", col, novos)
        df[col] = df[col].map(mapa).fillna(df[col])
    df["Tarefa - Nome"] = unificar_caixa(df["Tarefa - Nome"])
    df["Tarefa - Concluído por"] = df["Tarefa - Concluído por"].fillna("(Vazio)")
    # o site acrescenta " (código)" ao cliente quando o mesmo nome aparece com mais de um código
    dup = df.groupby("Cliente - Nome")["Cliente - Código"].transform("nunique") > 1
    df.loc[dup, "Cliente - Nome"] += " (" + df.loc[dup, "Cliente - Código"].astype(str) + ")"
    return df


def xlsx(df: pd.DataFrame) -> bytes:
    """Datas em data curta e células vazias realmente vazias, como no Excel do site."""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df.to_excel(w, index=False, sheet_name=ABA)
        ws = w.sheets[ABA]
        for nome in DATAS:
            col = df.columns.get_loc(nome) + 1
            for (cel,) in ws.iter_rows(min_row=2, min_col=col, max_col=col):
                cel.number_format = "mm-dd-yy"
        for linha in ws.iter_rows():
            for cel in linha:
                if cel.value == "":
                    cel.value = None
    return buf.getvalue()


def liberada(ano: int, mes: int, hoje: date) -> date | None:
    """Data a partir da qual a competência pode ser gerada, ou None se já pode."""
    seguinte = date(ano + mes // 12, mes % 12 + 1, 1)
    minimo = calendario.nesimo_dia_util(seguinte.year, seguinte.month, CONFIG["volumetria"]["dia_util_minimo"])
    return None if hoje >= minimo else minimo


def executar(ano: int, mes: int, hoje: date, forcar: bool = False) -> list[Resultado]:
    nome = f"Gestta_Tarefas {mes:02d}-{ano}"
    espera = liberada(ano, mes, hoje)
    if espera and not forcar:
        log.info("%s: só pode ser gerado a partir de %s.", nome, f"{espera:%d/%m/%Y}")
        return [Resultado(nome, "pulado", f"liberado a partir de {espera:%d/%m/%Y} "
                                          f"({CONFIG['volumetria']['dia_util_minimo']}º dia útil)")]
    avisos = coletar()
    try:
        if espera:
            log.warning("Gerado antes do %sº dia útil (--forcar): o mês pode não estar fechado.",
                        CONFIG["volumetria"]["dia_util_minimo"])
        ultimo = monthrange(ano, mes)[1]
        payload = {"type": "CUSTOMER_TASK", "filter": "CURRENT_MONTH", "based_on_competence": True,
                   "dates": {"startDate": f"{ano}-{mes:02d}-01T00:00:00-03:00",
                             "endDate": f"{ano}-{mes:02d}-{ultimo:02d}T23:59:59-03:00"}}
        r = Gestta().chamar("post", "/core/customer/task/report", json=payload)
        dados = lista(r.json())
        total = r.headers.get("X-Total-Records")
        if total is not None and int(total) != len(dados):
            raise ValueError(f"a API informou {total} registros, mas vieram {len(dados)}")
        if not dados:
            raise ValueError("a API não devolveu nenhuma tarefa para a competência")
        caminho = gravar(xlsx(montar(dados)), f"{PASTA}/{nome}.xlsx")
        log.info("%s OK: %d linhas em %s", nome, len(dados), caminho)
        return [Resultado(nome, "ok", f"{len(dados):,} linhas".replace(",", "."), caminho, tuple(avisos))]
    except Exception as exc:
        log.error("%s ERRO: %s", nome, exc)
        return [Resultado(nome, "erro", str(exc), None, tuple(avisos))]
