"""Chamados Onvio: base própria (SQLite) sincronizada com a API e os 8 xlsx gerados a partir dela.

Sincronização:
- 1ª execução (ou --completa): baixa todos os chamados, ordenados por identificador.
- Demais: lê por "último trâmite" decrescente até passar da marca da última sincronização (com 1 dia de
  margem). Traz os chamados novos e os antigos que tiveram movimentação; chamado parado não é consultado.
- Regra: "Concluído" é a única situação final; um chamado concluído nunca volta para outra situação.
"""
import io
import json
import sqlite3
from datetime import date, datetime, timedelta

import pandas as pd
from openpyxl import load_workbook

from conectores.onvio_portal import PortalOnvio
from nucleo.config import DADOS, SAIDA, Resultado
from nucleo.destino import gravar
from nucleo.registro import coletar, log

PASTA = "BI_SATISFACAO_ONVIO/CHAMADOS"
FINAL = "Concluído"
POR_PAGINA = 1000
MARGEM = timedelta(days=1)
FUSO = timedelta(hours=-3)                  # a API manda o último trâmite em UTC

# genericStatus -> Situação (os códigos variam por endpoint; conferidos com a tela em 01/12/2026)
ST_PADRAO = {1: "Sem análise", 2: "Em análise", 3: "Aguardando resposta", 4: "Respondido", 5: "Concluído",
             7: "Encaminhado para outro usuário", 8: "Em análise interna"}
ST_CADASTRO = {2: "Enviado para o escritório", 3: "Aguardando o cliente", 4: "Respondido pelo Cliente",
               5: "Cadastro efetuado", 6: "Concluído", 7: "Encaminhado para outro usuário"}
ST_RUBRICAS = {1: "Sem análise", 2: "Em análise", 3: "Importação realizada", 4: "Respondido", 5: "Aguardando resposta",
               6: "Aguardando correção", 8: "Concluído"}
TIPO_LANCAMENTO = {"MONTHLY": "Mensal", "WAGE_ADVANCE": "Adiantamento"}

EXP_CLI = "clientExpanded,staffResponsibleExpanded"
EXP_EMP = "clientEmployeeExpanded,clientExpanded,staffResponsibleExpanded"

# origem: (endpoint, expand, família de colunas, situações)
FONTES = {
    "geral": ("service-requesting/v1/tickets/generic", EXP_CLI + ",requesterExpanded", "geral", ST_PADRAO),
    "empregados": ("br-payroll-sr/v1/employees-registrations", EXP_CLI, "cadastro", ST_CADASTRO),
    "contribuintes": ("br-payroll-sr/v1/taxpayers-registrations", EXP_CLI, "cadastro", ST_CADASTRO),
    "estagiarios": ("br-payroll-sr/v1/interns-registrations", EXP_CLI, "cadastro", ST_CADASTRO),
    "aviso_ferias": ("br-payroll-sr/v1/prior-notice-vacations", EXP_EMP, "empregado", ST_PADRAO),
    "calculo_ferias": ("br-payroll-sr/v1/vacation-calculations", EXP_EMP, "empregado", ST_PADRAO),
    "aviso_rescisao": ("br-payroll-sr/v1/prior-notice-terminations", EXP_EMP, "empregado", ST_PADRAO),
    "calculo_rescisao": ("br-payroll-sr/v1/termination-calculations", EXP_EMP, "empregado", ST_PADRAO),
    "afastamento": ("br-payroll-sr/v1/employee-leave", EXP_EMP, "empregado", ST_PADRAO),
    "rubricas": ("br-payroll-sr/v1/payroll-entries", EXP_CLI, "rubricas", ST_RUBRICAS),
}

# arquivo de saída (.xlsx) -> origens que entram nele
ARQUIVOS = {
    "aviso_prévio_de_férias": ["aviso_ferias"],
    "aviso_prévio_de_rescisão": ["aviso_rescisao"],
    "calculo_férias": ["calculo_ferias"],
    "calculo_rescisão": ["calculo_rescisao"],
    "empregados": ["empregados", "contribuintes", "estagiarios"],
    "solicitações_de_afastamento_de_empregado": ["afastamento"],
    "solicitações_de_lançamento_de_rubricas_na_folha": ["rubricas"],
    "solicitações_gerais": ["geral"],
}

COLUNAS = {
    "geral": ["ID", "Situação", "Último Trâmite", "Departamento", "Assunto", "Apelido", "Cliente", "Responsável",
              "Expectativa de Conclusão"],
    "empregado": ["ID", "Situação", "Último Trâmite", "Empregado", "Apelido", "Cliente", "Responsável",
                  "Expectativa de Conclusão"],
    "cadastro": ["ID", "Situação", "Último Trâmite", "Apelido", "Empregado", "Cliente", "Responsável",
                 "Data de admissão"],
    "rubricas": ["ID", "Situação", "Último Trâmite", "Competência", "Tipo de Lançamento", "Apelido", "Cliente",
                 "Responsável"],
}
DATA_HORA = {"Último Trâmite"}
DATAS = {"Expectativa de Conclusão", "Data de admissão", "Competência"}


# --------------------------------- base ----------------------------------
def conectar() -> sqlite3.Connection:
    db = sqlite3.connect(DADOS / "chamados.db")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS chamados (
            origem TEXT, id INTEGER, situacao TEXT, ultimo_tramite TEXT, valores TEXT, atualizado_em TEXT,
            PRIMARY KEY (origem, id));
        CREATE TABLE IF NOT EXISTS sincronizacao (origem TEXT PRIMARY KEY, marca TEXT, total_api INTEGER, em TEXT);
    """)
    return db


# ---------------------------- item da API -> linha ----------------------------
def _nome(item: dict, chave: str, campo: str = "name"):
    valor = item.get(chave)
    return valor.get(campo) if isinstance(valor, dict) else None


def _data_hora(texto):
    """'2026-12-01T18:59:05.341867' (UTC) -> texto ISO no horário de Brasília, sem frações de segundo."""
    if not texto:
        return None
    return (pd.Timestamp(texto).tz_localize(None) + FUSO).floor("s").isoformat()


def _data(texto):
    return str(texto)[:10] if texto else None


def ultimo_tramite(item: dict) -> str | None:
    return item.get("lastUpdated") or item.get("genericLastUpdated")


def linha(origem: str, item: dict, departamentos: dict, avisos: set) -> dict:
    _, _, familia, situacoes = FONTES[origem]
    codigo = item.get("genericStatus")
    try:
        situacao = situacoes[int(codigo)]
    except (KeyError, TypeError, ValueError):
        situacao = f"Código desconhecido {codigo}"
        avisos.add(f"{origem}: situação com código desconhecido ({codigo}); verifique na tela do Onvio")
    v = {"ID": int(item["identifier"]), "Situação": situacao, "Último Trâmite": _data_hora(ultimo_tramite(item)),
         "Apelido": _nome(item, "clientExpanded", "nickname"), "Cliente": _nome(item, "clientExpanded"),
         "Responsável": _nome(item, "staffResponsibleExpanded")}
    if familia == "geral":
        dep = item.get("departmentId")
        if dep and dep not in departamentos:
            avisos.add(f"departamento sem nome cadastrado: {dep}")
        v.update({"Departamento": departamentos.get(dep, dep), "Assunto": item.get("subject"),
                  "Expectativa de Conclusão": _data(item.get("dueDate"))})
    elif familia == "empregado":
        v.update({"Empregado": _nome(item, "clientEmployeeExpanded"),
                  "Expectativa de Conclusão": _data(item.get("dueDate"))})
    elif familia == "cadastro":
        # Na planilha manual antiga, do ID 3720 em diante, o nome do funcionário estava na coluna
        # "Apelido" (colunas trocadas). Aqui todas as linhas seguem o padrão correto dos IDs 1 a 3719.
        v.update({"Empregado": item.get("name"), "Data de admissão": _data(item.get("admissionDate"))})
    else:
        tipo = item.get("entryType")
        if tipo and tipo not in TIPO_LANCAMENTO:
            avisos.add(f"tipo de lançamento sem tradução: {tipo}")
        v.update({"Competência": _data(item.get("effectiveDate")), "Tipo de Lançamento": TIPO_LANCAMENTO.get(tipo, tipo)})
    return v


# ------------------------------ sincronização ------------------------------
def departamentos(onvio: PortalOnvio) -> dict:
    r = onvio.get("br-default-department/v1/department", params={"itemsPerPage": 100, "pageIndex": 1})
    r.raise_for_status()
    return {d["departmentId"]: d["name"] for d in r.json().get("content", [])}


def sincronizar(onvio: PortalOnvio, db: sqlite3.Connection, origem: str, completa: bool, deps: dict) -> dict:
    endpoint, expand, _, _ = FONTES[origem]
    marca = (db.execute("SELECT marca FROM sincronizacao WHERE origem=?", (origem,)).fetchone() or [None])[0]
    completa = completa or marca is None
    limite = None if completa else (datetime.fromisoformat(marca[:19]) - MARGEM).isoformat()
    agora = datetime.now().isoformat(timespec="seconds")
    est = {"lidos": 0, "novos": 0, "atualizados": 0, "congelados": 0, "total_api": None, "completa": completa}
    avisos: set[str] = set()
    maior = marca
    pagina = 1
    while True:
        params = {"itemsPerPage": POR_PAGINA, "pageIndex": pagina, "startIndex": (pagina - 1) * POR_PAGINA,
                  "orderBy": "identifier desc" if completa else "lastUpdated desc", "expand": expand}
        if origem != "rubricas":
            params["assignedtome"] = "false"
        r = onvio.get(endpoint, params=params)
        r.raise_for_status()
        j = r.json()
        itens = j.get("items", [])
        if est["total_api"] is None:
            est["total_api"] = j.get("totalItems")
        for item in itens:
            v = linha(origem, item, deps, avisos)
            lu = ultimo_tramite(item)
            if lu and (maior is None or lu[:19] > maior[:19]):
                maior = lu
            anterior = db.execute("SELECT situacao, valores FROM chamados WHERE origem=? AND id=?",
                                  (origem, v["ID"])).fetchone()
            est["lidos"] += 1
            if anterior and anterior[0] == FINAL and v["Situação"] != FINAL:
                est["congelados"] += 1          # concluído não reabre
                continue
            valores = json.dumps(v, ensure_ascii=False)
            if anterior and anterior[1] == valores:
                continue
            est["novos" if anterior is None else "atualizados"] += 1
            db.execute("INSERT OR REPLACE INTO chamados VALUES (?,?,?,?,?,?)",
                       (origem, v["ID"], v["Situação"], v["Último Trâmite"], valores, agora))
        fim_paginas = not itens or pagina >= (j.get("totalPages") or 1)
        mais_antigo = ultimo_tramite(itens[-1]) if itens else None
        passou_marca = not completa and (not mais_antigo or mais_antigo[:19] < limite)
        if fim_paginas or passou_marca:
            break
        pagina += 1
    db.execute("INSERT OR REPLACE INTO sincronizacao VALUES (?,?,?,?)", (origem, maior, est["total_api"], agora))
    db.commit()
    for a in sorted(avisos):
        log.warning(a)
    if est["congelados"]:
        log.warning("%s: %d chamado(s) concluído(s) aparecem com outra situação na API; mantidos como Concluído.",
                    origem, est["congelados"])
    log.info("%s: %s | lidos %d, novos %d, atualizados %d (total na API: %s)", origem,
             "carga completa" if completa else "incremental", est["lidos"], est["novos"], est["atualizados"],
             est["total_api"])
    return est


# ------------------------------- arquivos --------------------------------
def montar(db: sqlite3.Connection, arquivo: str) -> pd.DataFrame:
    origens = ARQUIVOS[arquivo]
    familia = FONTES[origens[0]][2]
    marcas = ",".join("?" * len(origens))
    valores = [json.loads(v) for (v,) in
               db.execute(f"SELECT valores FROM chamados WHERE origem IN ({marcas}) ORDER BY id", origens)]
    df = pd.DataFrame(valores).reindex(columns=COLUNAS[familia])
    # datetime/date do Python, e não do pandas: há datas digitadas com ano errado no Onvio (ex.: 5202)
    for c in df.columns:
        if c in DATA_HORA:
            df[c] = df[c].map(lambda t: datetime.fromisoformat(t) if isinstance(t, str) else None).astype(object)
        elif c in DATAS:
            df[c] = df[c].map(lambda t: date.fromisoformat(t) if isinstance(t, str) else None).astype(object)
    return df


def xlsx(df: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df.to_excel(w, index=False, sheet_name="Sheet1")
        ws = w.sheets["Sheet1"]
        for nome in df.columns:
            formato = ("dd/mm/yyyy hh:mm:ss" if nome in DATA_HORA else "mm/yyyy" if nome == "Competência"
                       else "dd/mm/yyyy" if nome in DATAS else None)
            if formato:
                col = df.columns.get_loc(nome) + 1
                for (cel,) in ws.iter_rows(min_row=2, min_col=col, max_col=col):
                    cel.number_format = formato
        for row in ws.iter_rows():
            for cel in row:
                if cel.value == "":
                    cel.value = None
    return buf.getvalue()


def ids_do_arquivo_anterior(relativo: str) -> set[int]:
    caminho = SAIDA / relativo
    if not caminho.exists():
        return set()
    wb = load_workbook(caminho, read_only=True)          # read_only mantém o arquivo aberto até o close()
    try:
        return {int(r[0]) for r in wb.active.iter_rows(min_row=2, max_col=1, values_only=True) if r[0] is not None}
    finally:
        wb.close()


def validar(db: sqlite3.Connection, arquivo: str, df: pd.DataFrame, relativo: str) -> None:
    origens = ARQUIVOS[arquivo]
    marcas = ",".join("?" * len(origens))
    total_api = db.execute(f"SELECT SUM(total_api) FROM sincronizacao WHERE origem IN ({marcas})", origens).fetchone()[0]
    if total_api is not None and len(df) < total_api:
        raise ValueError(f"a base tem {len(df)} chamados e a API informa {total_api}; rode com --completa")
    if total_api is not None and len(df) > total_api:
        log.warning("%d chamado(s) da base não aparecem mais na API (excluídos no Onvio?); mantidos no arquivo.",
                    len(df) - total_api)
    dup = df["ID"][df["ID"].duplicated()]
    if len(dup):
        log.warning("IDs repetidos entre as origens %s: %s", origens, sorted(set(dup))[:20])
    sumiram = ids_do_arquivo_anterior(relativo) - set(df["ID"])
    if sumiram:
        raise ValueError(f"{len(sumiram)} ID(s) do arquivo anterior não estão no novo (ex.: {sorted(sumiram)[:10]})")


def executar(completa: bool = False) -> list[Resultado]:
    onvio = PortalOnvio()
    db = conectar()
    resultados = []
    deps = departamentos(onvio)
    falhas, avisos_sync = {}, {}
    for origem in FONTES:
        avisos_sync[origem] = coletar()
        try:
            sincronizar(onvio, db, origem, completa, deps)
        except Exception as exc:
            log.error("%s: falha na sincronização: %s", origem, exc)
            falhas[origem] = str(exc)
    for arquivo, origens in ARQUIVOS.items():
        avisos = coletar()
        avisos.extend(a for o in origens for a in avisos_sync[o])
        relativo = f"{PASTA}/{arquivo}.xlsx"
        try:
            erros = [f"{o}: {falhas[o]}" for o in origens if o in falhas]
            if erros:
                raise RuntimeError("sincronização falhou; arquivo não atualizado (" + "; ".join(erros) + ")")
            df = montar(db, arquivo)
            validar(db, arquivo, df, relativo)
            caminho = gravar(xlsx(df), relativo)
            log.info("%s OK: %d linhas em %s", arquivo, len(df), caminho)
            resultados.append(Resultado(arquivo, "ok", f"{len(df):,} linhas".replace(",", "."), caminho, tuple(avisos)))
        except Exception as exc:
            log.error("%s ERRO: %s", arquivo, exc)
            resultados.append(Resultado(arquivo, "erro", str(exc), None, tuple(avisos)))
    db.close()
    return resultados
