"""Gestta diário -> BI (Tarefas, Horas, Clientes). Migração de gestta\\gestta.py, com a mesma conversão e formatos.

Modos (agendar.ps1 cria as tarefas):
    completa   07:00  Tarefas do mês (Guias) + Tarefas, Horas e Clientes do semestre (Atividades)
                      + histórico do semestre anterior em 01 e 02 de janeiro e de julho
    mes        09:00 10:00 11:00 14:00 15:00 16:00 17:00  só as Tarefas do mês (Guias)
    historico  manual: acrescenta o histórico fora da janela de jan/jul

Histórico (Gestta_Tarefas_Historico / Gestta_Horas_Historico) é INCREMENTAL: o semestre que fechou é acrescentado
ao fim do arquivo atual do destino (editando o XML da planilha). Nada do que já está lá muda, e a tabela e a
consulta do Power Query do arquivo são preservadas. Se o período já estiver no arquivo, nada é feito.
Antes de acrescentar, o arquivo atual é copiado para pastas.dados/backup.

E-mails: um por relatório, como na rotina antiga. Falha no token vira "Gestta Token" e avisos que não são de
um relatório vão num e-mail "Gestta" à parte.
O destino vem de gestta.destino no config.yaml ("pasta" durante a validação em paralelo com a rotina antiga).
"""
import calendar
import io
import re
import warnings
import zipfile
from datetime import date, datetime, timedelta
from typing import NamedTuple
from xml.sax.saxutils import escape

import pandas as pd
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from conectores.gestta_api import Gestta, TokenInvalido, lista
from nucleo.config import CONFIG, DADOS, Resultado
from nucleo.destino import gravar, ler
from nucleo.registro import coletar, log
from rotinas.volumetria import montar as df_tarefas, para_data, unificar_caixa, xlsx as xlsx_tarefas

CFG = CONFIG["gestta"]
DESTINO = CFG["destino"]
ATIVIDADES, GUIAS = CFG["atividades"], CFG["guias"]
# Horários do Agendador (os mesmos do agendar.ps1): numeram as Tarefas Diárias (1x8, 2x8...).
# Uma execução até TOLERANCIA_MIN depois de um horário conta como dele; fora disso, sai como "manual".
HORARIOS = ["07:00", "09:00", "10:00", "11:00", "14:00", "15:00", "16:00", "17:00"]
TOLERANCIA_MIN = 30
JANELA_HISTORICO_DIAS = 2                            # dias de jan/jul com histórico na completa

ENDPOINT_RELATORIO = "/core/customer/task/report"    # Tarefas e Horas (muda só o "type")
ENDPOINT_CLIENTES = "/admin/customer/export"         # devolve o xlsx pronto do botão Exportar
TIPOS = {"tarefas": "CUSTOMER_TASK", "horas": "COMPANY_USER_TIMESHEET"}
ABAS = {"tarefas": "Gestta_Tarefas", "horas": "Gestta_Horas"}
TITULOS = {
    "tarefas-mes": "Gestta Tarefas Diárias", "tarefas-semestre": "Gestta Tarefas", "horas-semestre": "Gestta Horas",
    "clientes": "Gestta Clientes", "tarefas-historico": "Gestta Tarefas Histórico",
    "horas-historico": "Gestta Horas Histórico",
}

C_DATA, C_HORAS, C_MIN = ("Apontamento - Data do Apontamento (completa)",
                          "Apontamento - Tempo (em horas)", "Apontamento - Tempo (em minutos)")
COLUNAS_HORAS = {
    "customer.code": "Cliente - Código", "customer.cnpj": "Cliente - CNPJ", "customer.name": "Cliente - Nome",
    "company_department.name": "Empresa - Departamento", "customer_task.name": "Tarefa - Nome",
    "company_user.name": "Usuário - Nome", "_date": C_DATA, "time": C_HORAS,       # "time" = segundos
    "company_user.active": "Usuário - Ativo", "company_user.email": "Usuário - Email",
}
DATA_VENCIMENTO, DATA_CONCLUSAO = "Tarefa - Data de Vencimento (completa)", "Tarefa - Data de conclusão (completa)"


class Etapa(NamedTuple):
    nome: str
    relatorio: str                 # "tarefas" | "horas" | "clientes"
    inicio: date | None
    fim: date | None
    arquivo: str                   # caminho dentro de "Fontes de Dados"
    historico: bool = False        # True = acrescentar ao histórico em vez de substituir o arquivo


def planejar(hoje: date, modo: str) -> list[Etapa]:
    fim_mes = hoje.replace(day=calendar.monthrange(hoje.year, hoje.month)[1])
    ini_sem = date(hoje.year, 1 if hoje.month <= 6 else 7, 1)
    fim_ant = ini_sem - timedelta(days=1)                                   # 30/06 ou 31/12
    ini_ant = date(fim_ant.year, 1 if fim_ant.month <= 6 else 7, 1)

    mes = Etapa("tarefas-mes", "tarefas", hoje.replace(day=1), fim_mes, f"{GUIAS}/Gestta_Tarefas.xlsx")
    semestre = [
        Etapa("tarefas-semestre", "tarefas", ini_sem, fim_mes, f"{ATIVIDADES}/Gestta_Tarefas.xlsx"),
        Etapa("horas-semestre", "horas", ini_sem, fim_mes, f"{ATIVIDADES}/Gestta_Horas.xlsx"),
        Etapa("clientes", "clientes", None, None, f"{ATIVIDADES}/gestta-clientes.xlsx"),
    ]
    historico = [
        Etapa("tarefas-historico", "tarefas", ini_ant, fim_ant, f"{ATIVIDADES}/Gestta_Tarefas_Historico.xlsx", True),
        Etapa("horas-historico", "horas", ini_ant, fim_ant, f"{ATIVIDADES}/Gestta_Horas_Historico.xlsx", True),
    ]
    if modo == "mes":
        return [mes]
    if modo == "historico":
        return historico
    janela_historico = hoje.month in (1, 7) and hoje.day <= JANELA_HISTORICO_DIAS
    return [mes, *semestre, *(historico if janela_historico else [])]


def periodo(e: Etapa) -> str:
    return "todos" if e.inicio is None else f"{e.inicio:%d/%m/%Y} a {e.fim:%d/%m/%Y}"


def rodada(agora: datetime) -> tuple[str, str]:
    """('09:00', '2x8') se a execução é a de um horário agendado; senão (hora atual, 'manual')."""
    for n, h in enumerate(HORARIOS, 1):
        inicio = datetime.combine(agora.date(), datetime.strptime(h, "%H:%M").time())
        if inicio <= agora < inicio + timedelta(minutes=TOLERANCIA_MIN):
            return h, f"{n}x{len(HORARIOS)}"
    return f"{agora:%H:%M}", "manual"


# ----------------------- Horas (igual ao Excel do site) -----------------------
def df_horas(dados: list[dict], totais: bool = True) -> pd.DataFrame:
    """Tempo em horas = segundos/60/60 (e NÃO /3600: erra a última casa decimal em ~22% das linhas).
    Logo abaixo do cabeçalho vai uma linha de totais, como no Excel do site (o histórico não tem)."""
    df = pd.DataFrame(dados)
    faltando = [c for c in COLUNAS_HORAS if c not in df.columns]
    if faltando and len(df):
        log.warning("Chaves não encontradas no JSON (colunas ficam vazias): %s", faltando)
    df = df.reindex(columns=list(COLUNAS_HORAS)).rename(columns=COLUNAS_HORAS)
    seg = pd.to_numeric(df[C_HORAS], errors="coerce")
    df[C_DATA] = para_data(df[C_DATA])
    df[C_HORAS] = seg / 60 / 60
    df["Usuário - Ativo"] = df["Usuário - Ativo"].map({True: "Sim", False: "Não", "true": "Sim", "false": "Não"})
    df[C_MIN] = seg / 60
    df["Tarefa - Nome"] = unificar_caixa(df["Tarefa - Nome"])
    dup = df.groupby("Cliente - Nome")["Cliente - Código"].transform("nunique") > 1
    df.loc[dup, "Cliente - Nome"] += " (" + df.loc[dup, "Cliente - Código"].astype(str) + ")"
    if totais and len(df):
        linha = pd.DataFrame([{C_HORAS: seg.sum() / 60 / 60, C_MIN: seg.sum() / 60}])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FutureWarning)
            df = pd.concat([linha.reindex(columns=df.columns), df], ignore_index=True)
        df[C_DATA] = pd.to_datetime(df[C_DATA])
    return df


def xlsx_horas(df: pd.DataFrame) -> bytes:
    """Data em data curta (a partir da 3ª linha, abaixo dos totais), horas com 2 casas e vazios realmente vazios."""
    totais = len(df) > 0
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df.to_excel(w, index=False, sheet_name=ABAS["horas"])
        ws = w.sheets[ABAS["horas"]]
        col = df.columns.get_loc(C_DATA) + 1
        for (cel,) in ws.iter_rows(min_row=3 if totais else 2, min_col=col, max_col=col):
            cel.number_format = "mm-dd-yy"
        col = df.columns.get_loc(C_HORAS) + 1
        for (cel,) in ws.iter_rows(min_row=2, min_col=col, max_col=col):
            cel.number_format = "#,##0.00;-#,##0.00"
        for linha in ws.iter_rows():                 # o site não grava células vazias; o pandas grava ""
            for cel in linha:
                if cel.value == "":
                    cel.value = None
    return buf.getvalue()


def contar_linhas_xlsx(conteudo: bytes) -> int:
    if not conteudo.startswith(b"PK"):
        raise ValueError(f"a API não devolveu um xlsx (início: {conteudo[:80]!r})")
    wb = load_workbook(io.BytesIO(conteudo), read_only=True)
    try:
        linhas = sum(1 for _ in wb.active.iter_rows(values_only=True)) - 1
    finally:
        wb.close()
    if linhas < 1:
        raise ValueError("o arquivo de clientes veio sem nenhuma linha de dados")
    return linhas


# ------------------------------- histórico --------------------------------
COL_PERIODO = {"tarefas": DATA_VENCIMENTO, "horas": C_DATA}   # coluna que define o período do bloco
VAZIO_COMO_TEXTO = {DATA_CONCLUSAO}        # no histórico, conclusão vazia é texto "" (como nos blocos anteriores)
ORIGEM_SERIAL = datetime(1899, 12, 30)     # dia 0 do Excel
_CONTROLE_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f]")


def celula_xml(ref: str, v, estilo: str | None, vazio_texto: bool) -> str:
    s = f' s="{estilo}"' if estilo else ""
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return f'<c r="{ref}"{s} t="inlineStr"><is><t></t></is></c>' if vazio_texto else f'<c r="{ref}"{s}/>'
    if isinstance(v, datetime):
        dias = (v - ORIGEM_SERIAL).total_seconds() / 86400
        return f'<c r="{ref}"{s}><v>{int(dias) if dias.is_integer() else repr(dias)}</v></c>'
    if isinstance(v, (int, float)):
        return f'<c r="{ref}"{s}><v>{int(v) if float(v).is_integer() else repr(float(v))}</v></c>'
    texto = escape(_CONTROLE_XML.sub("", str(v)))
    return f'<c r="{ref}"{s} t="inlineStr"><is><t xml:space="preserve">{texto}</t></is></c>'


def anexar_historico(atual: bytes, e: Etapa, df: pd.DataFrame) -> tuple[bytes | None, int]:
    """Acrescenta o bloco ao fim do histórico editando o XML da planilha: as linhas que já estão lá,
    a tabela e a consulta do Power Query do arquivo ficam intactas. Nunca substitui nem duplica:
    se o período já estiver no arquivo, devolve (None, 0). Senão, (arquivo novo, linhas acrescentadas)."""
    aba, planilha, tabela_xml = ABAS[e.relatorio], "xl/worksheets/sheet1.xml", "xl/tables/table1.xml"
    wb = load_workbook(io.BytesIO(atual), read_only=True)
    try:
        cab = [c.value for c in next(wb[aba].iter_rows(max_row=1))]
        unica = wb.sheetnames == [aba]
    finally:
        wb.close()
    if cab != list(df.columns) or not unica:
        raise ValueError(f"estrutura do histórico diferente da esperada (aba '{aba}', mesmas colunas do relatório)")

    with zipfile.ZipFile(io.BytesIO(atual)) as z:
        xml = z.read(planilha)
        tabela = z.read(tabela_xml).decode("utf-8") if tabela_xml in z.namelist() else None

    # o período já está no histórico? (as datas são números seriais do Excel, em qualquer bloco antigo)
    col = get_column_letter(cab.index(COL_PERIODO[e.relatorio]) + 1)
    ini, fim = ((d - ORIGEM_SERIAL.date()).days for d in (e.inicio, e.fim))
    padrao = re.compile(rb'<c r="%s\d+"(?: s="\d+")?><v>(\d+)(?:\.\d+)?</v></c>' % col.encode())
    if any(ini <= int(m.group(1)) <= fim for m in padrao.finditer(xml)):
        return None, 0

    # última linha existente e o estilo de cada coluna (copiado dela, para o bloco novo ficar igual)
    fim_dados = xml.rfind(b"</sheetData>")
    ini_ultima = xml.rfind(b'<row r="', 0, fim_dados)
    ultima = int(re.match(rb'<row r="(\d+)"', xml[ini_ultima:ini_ultima + 30]).group(1))
    estilos = {m.group(1).decode(): m.group(2).decode()
               for m in re.finditer(rb'<c r="([A-Z]+)\d+"(?: s="(\d+)")?', xml[ini_ultima:fim_dados]) if m.group(2)}
    letras = [get_column_letter(i + 1) for i in range(len(cab))]
    vazio_texto = [c in VAZIO_COMO_TEXTO for c in cab]
    dados = df.astype(object).where(df.notna(), None)
    linhas = "".join(
        f'<row r="{n}" spans="1:{len(letras)}">'
        + "".join(celula_xml(f"{l}{n}", v, estilos.get(l), vt) for l, v, vt in zip(letras, linha, vazio_texto))
        + "</row>"
        for n, linha in enumerate(dados.itertuples(index=False), start=ultima + 1)
    ).encode("utf-8")

    antiga, nova = f"A1:{letras[-1]}{ultima}", f"A1:{letras[-1]}{ultima + len(df)}"
    dimensao = f'<dimension ref="{antiga}"/>'.encode()
    if dimensao not in xml[:5000]:
        raise ValueError(f"estrutura inesperada na planilha (dimensão diferente de {antiga})")
    novo_xml = (xml[:fim_dados] + linhas + xml[fim_dados:]).replace(dimensao, f'<dimension ref="{nova}"/>'.encode(), 1)
    nova_tabela = tabela.replace(f'ref="{antiga}"', f'ref="{nova}"') if tabela else None   # tabela e filtro

    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(atual)) as z, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as saida:
        for item in z.infolist():
            if item.filename == planilha:
                conteudo = novo_xml
            elif item.filename == tabela_xml and nova_tabela:
                conteudo = nova_tabela.encode("utf-8")
            else:
                conteudo = z.read(item.filename)
            saida.writestr(item, conteudo, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue(), len(df)


# ------------------------------- execução --------------------------------
def executar_etapa(g: Gestta, e: Etapa) -> tuple[str, str]:
    """Baixa, converte e grava no destino. Devolve (detalhe, onde ficou)."""
    if e.relatorio == "clientes":
        r = g.chamar("get", ENDPOINT_CLIENTES, headers={"Accept": "*/*"},
                     params={"active": "true", "format": "XLSX", "search": ""})
        linhas = contar_linhas_xlsx(r.content)
        return f"{linhas:,} clientes".replace(",", "."), gravar(r.content, e.arquivo, DESTINO)

    payload = {"type": TIPOS[e.relatorio], "filter": "CURRENT_MONTH",     # as datas é que definem o período
               "dates": {"startDate": f"{e.inicio:%Y-%m-%d}T00:00:00-03:00",
                         "endDate": f"{e.fim:%Y-%m-%d}T23:59:59-03:00"}}
    r = g.chamar("post", ENDPOINT_RELATORIO, json=payload)
    dados = lista(r.json())
    total = r.headers.get("X-Total-Records")
    if total is not None and int(total) != len(dados):
        log.warning("X-Total-Records=%s, mas vieram %d registros.", total, len(dados))
    df = df_tarefas(dados) if e.relatorio == "tarefas" else df_horas(dados, totais=not e.historico)
    registros = f"{len(dados):,}".replace(",", ".")

    if e.historico:
        if not dados:
            raise RuntimeError("a API não devolveu registros; nada foi acrescentado ao histórico")
        atual = ler(e.arquivo, DESTINO)
        if atual is None:
            raise FileNotFoundError(f"histórico não encontrado no destino: {e.arquivo}")
        novo, linhas = anexar_historico(atual, e, df)
        if novo is None:
            return f"Período {periodo(e)} já estava no histórico; nada foi acrescentado", ""
        copia = DADOS / "backup" / f"{e.arquivo.rsplit('/', 1)[-1][:-5]}_{date.today():%Y%m%d}.xlsx"
        copia.parent.mkdir(exist_ok=True)
        copia.write_bytes(atual)
        return (f"Período {periodo(e)} · {linhas:,} linhas acrescentadas".replace(",", "."),
                gravar(novo, e.arquivo, DESTINO))

    if not dados:
        log.warning("A API não devolveu registros; arquivo gravado só com o cabeçalho.")
    conteudo = xlsx_tarefas(df) if e.relatorio == "tarefas" else xlsx_horas(df)
    return f"Período {periodo(e)} · {registros} registros", gravar(conteudo, e.arquivo, DESTINO)


def executar(modo: str, agora: datetime) -> list[tuple[str, list[Resultado], list[str]]]:
    """Executa o modo e devolve um e-mail por relatório: (título, [resultado], avisos gerais)."""
    etapas = planejar(agora.date(), modo)
    hora, contador = rodada(agora)
    emails: list[tuple[str, list[Resultado], list[str]]] = []
    gerais = coletar()
    try:
        g = Gestta()
        for e in etapas:
            avisos = coletar()
            titulo = TITULOS[e.nome] + (f" {contador}" if e.nome == "tarefas-mes" and contador != "manual" else "")
            nome = e.arquivo.replace("/", " / ")
            try:
                detalhe, onde = executar_etapa(g, e)
                if e.nome == "tarefas-mes":
                    detalhe += f" · execução das {hora} ({contador})"
                log.info("%s OK: %s", e.nome, detalhe)
                emails.append((titulo, [Resultado(nome, "ok", detalhe, onde or None, tuple(avisos))], []))
            except TokenInvalido:
                raise
            except Exception as exc:                 # uma etapa com erro não impede as outras
                log.error("%s ERRO (%s): %s", e.nome, periodo(e), exc)
                emails.append((titulo, [Resultado(nome, "erro", f"Período {periodo(e)} · {exc}", None,
                                                  tuple(avisos))], []))
    except TokenInvalido as exc:
        log.error("TOKEN: %s. Relatórios restantes não executados.", exc)
        feitos = {r.nome for _, rs, _ in emails for r in rs}
        pendentes = [Resultado(e.arquivo.replace("/", " / "), "pulado", f"Período {periodo(e)} · não atualizado")
                     for e in etapas if e.arquivo.replace("/", " / ") not in feitos]
        erro = Resultado("Token do Gestta", "erro",
                         f"{exc}. A próxima execução agendada tenta de novo; se o erro se repetir, rode no servidor: "
                         f"python conectores\\onvio_auth.py --novo --visivel")
        emails.append(("Gestta Token", [erro, *pendentes], []))
    if gerais:                                       # avisos de antes dos relatórios (ex.: no login)
        emails.append(("Gestta", [], gerais))
    return emails
