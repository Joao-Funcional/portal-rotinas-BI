r"""
Portal web das Rotinas BI: acompanha as execuções e permite executar/reprocessar uma rotina.

    python painel.py            (http://<servidor>:<portal.porta do config.yaml>, só na rede interna)

Sem login (só acompanhamento, na rede interna). O agendamento continua no Agendador de Tarefas
(agendar.ps1); o portal lê o histórico gravado pelo executar.py (nucleo/historico.py) e o estado das tarefas.
"""
import json
import re
import secrets
import subprocess
import sys
import time
from datetime import date, datetime, timedelta

from flask import Flask, flash, redirect, render_template, request, url_for

from nucleo import calendario, historico
from nucleo.config import CONFIG, DADOS, LOGS, RAIZ

# Ordem = ordem da tabela do painel. "horarios" são os do agendar.ps1; quando o portal consegue ler o
# Agendador de Tarefas, usa os gatilhos cadastrados lá.
ROTINAS = {
    "chamados": dict(nome="Chamados Onvio", tarefa="Rotinas BI - Chamados", args=["chamados"], grupo="Diárias",
                     descricao="Sincroniza os chamados do Onvio e envia os 8 arquivos.", opcoes=["completa"],
                     horarios=["06:00"]),
    "gestta-completa": dict(nome="Gestta completa", tarefa="Rotinas BI - Gestta completa",
                            args=["gestta", "--modo", "completa"], grupo="Diárias",
                            descricao="Tarefas do mês, Tarefas/Horas/Clientes do semestre (+ histórico em jan/jul).",
                            opcoes=[], horarios=["07:00"]),
    "gestta-mes": dict(nome="Gestta Tarefas Diárias", tarefa="Rotinas BI - Gestta mes", args=["gestta", "--modo", "mes"],
                       grupo="Diárias", descricao="Tarefas do mês para o Monitor de Guias.", opcoes=[],
                       horarios=["09:00", "10:00", "11:00", "14:00", "15:00", "16:00", "17:00"]),
    "satisfacao": dict(nome="Satisfação Onvio", tarefa="Rotinas BI - Satisfacao", args=["satisfacao"],
                       grupo="Mensais (verificam todo dia)", descricao="8 PDFs de avaliação do mês anterior, no dia 1.",
                       opcoes=["competencia"], horarios=["06:30"]),
    "volumetria": dict(nome="Volumetria Tarefas TP", tarefa="Rotinas BI - Volumetria", args=["volumetria"],
                       grupo="Mensais (verificam todo dia)",
                       descricao="Tarefas do mês anterior por competência, no 6º dia útil.",
                       opcoes=["competencia", "forcar"], horarios=["06:45"]),
    "gestta-historico": dict(nome="Gestta histórico", tarefa=None, args=["gestta", "--modo", "historico"],
                             grupo="Semestrais",
                             descricao="Acrescenta o semestre anterior ao histórico (roda dentro da Gestta "
                                       "completa; não duplica).",
                             opcoes=[], horarios=[]),
}
MENSAIS = ("satisfacao", "volumetria")
STATUS = {"ok": "OK", "atencao": "Atenção", "erro": "Erro", "nada": "Sem ação", "executando": "Executando",
          "interrompida": "Interrompida", "sem_dados": "Sem dados", "pulado": "Não executado", "aviso": "Aviso",
          "entregue": "Entregue", "aguardando": "Aguardando", "pendente": "Pendente", "manual": "Só manual",
          "sem": "Sem execuções"}
MARCA = {"ok": "feita", "nada": "verificou", "erro": "erro", "interrompida": "erro", "atencao": "atencao",
         "executando": "rodando"}                    # status da execução -> marca na agenda de hoje

app = Flask(__name__, template_folder="web/templates", static_folder="web/static")
_chave = DADOS / "portal.chave"                      # assina as mensagens de aviso da tela
if not _chave.exists():
    _chave.write_text(secrets.token_hex(32), encoding="utf-8")
app.secret_key = _chave.read_text(encoding="utf-8").strip()


# ------------------------------ apoio ------------------------------
def quando(texto: str | None) -> datetime | None:
    return datetime.strptime(texto, historico.FORMATO) if texto else None


def data_hora(texto: str | None, formato: str = "%d/%m/%Y %H:%M") -> str:
    return quando(texto).strftime(formato) if texto else ""


def duracao(e) -> str:
    """Duração da execução; a que ainda roda conta até agora e a interrompida fica em branco."""
    if e["fim"]:
        fim_dt = quando(e["fim"])
    elif situacao(e) == "executando":
        fim_dt = datetime.now()
    else:
        return ""
    s = int((fim_dt - quando(e["inicio"])).total_seconds())
    return f"{s // 3600}h{s % 3600 // 60:02d}" if s >= 3600 else f"{s // 60}min{s % 60:02d}s" if s >= 60 else f"{s}s"


def situacao(e) -> str:
    """Status para exibir: uma execução 'executando' cujo processo terminou foi interrompida."""
    if e["status"] == "executando" and not historico.processo_ativo(e["pid"]):
        return "interrompida"
    return e["status"]


_tarefas = {"em": 0.0, "dados": {}}


def tarefas() -> dict:
    """Tarefas da pasta 'Rotinas BI' do Agendador: estado, próxima execução e horários diários (cache de 60 s)."""
    if time.time() - _tarefas["em"] < 60:
        return _tarefas["dados"]
    script = ("Get-ScheduledTask -TaskPath '\\Rotinas BI\\' -ErrorAction SilentlyContinue | ForEach-Object { "
              "$i = $_ | Get-ScheduledTaskInfo; [pscustomobject]@{ Nome = $_.TaskName; Estado = \"$($_.State)\"; "
              "Proxima = if ($i.NextRunTime) { $i.NextRunTime.ToString('dd/MM/yyyy HH:mm') } else { '' }; "
              "Horarios = @($_.Triggers | Where-Object { $_.CimClass.CimClassName -eq 'MSFT_TaskDailyTrigger' } "
              "| ForEach-Object { ([datetime]$_.StartBoundary).ToString('HH:mm') }) } } "
              "| ConvertTo-Json -Compress -Depth 3")
    dados = {}
    try:
        saida = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                               timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
        itens = json.loads(saida) if saida else []
        dados = {t["Nome"]: t for t in (itens if isinstance(itens, list) else [itens])}
    except Exception:
        pass
    _tarefas.update(em=time.time(), dados=dados)
    return dados


def horarios(rid: str) -> list[str]:
    r = ROTINAS[rid]
    if not r["tarefa"]:
        return []
    return sorted((tarefas().get(r["tarefa"]) or {}).get("Horarios") or r["horarios"])


def proximo_historico(agora: datetime) -> datetime:
    """O histórico não tem tarefa própria: roda na Gestta completa (07:00) de 01/01 e 01/07, com o dia 2
    de repescagem (JANELA_HISTORICO_DIAS em rotinas/gestta.py)."""
    return min(d for ano in (agora.year, agora.year + 1) for mes in (1, 7)
               if (d := datetime(ano, mes, 1, 7, 0)) > agora)


def frequencia(rid: str) -> str:
    h = horarios(rid)
    if rid == "gestta-historico":
        return "Semestral · 01/01 e 01/07"
    if not ROTINAS[rid]["tarefa"]:
        return "Só manual"
    if len(h) > 1:
        return f"{len(h)} vezes ao dia"
    return f"{'Mensal · verifica' if rid in MENSAIS else 'Diária ·'} {h[0] if h else '?'}"


def agendador() -> dict:
    """Situação do Agendador, mostrada no cabeçalho de todas as páginas."""
    nossas = [t for t in tarefas().values() if t["Nome"] != "Rotinas BI - Portal"]
    paradas = [t["Nome"].removeprefix("Rotinas BI - ") for t in nossas if t["Estado"] == "Disabled"]
    if not nossas:
        return dict(classe="erro", texto="Agendador não lido")
    if paradas:
        return dict(classe="atencao", texto=f"Desabilitada no Agendador: {', '.join(paradas)}")
    return dict(classe="ok", texto="Agendador ativo")


def entregas(hoje: date) -> dict[str, dict]:
    """Cartões das entregas mensais (competência = mês anterior) e da semestral (histórico do Gestta)."""
    from rotinas.volumetria import liberada
    ano, mes = calendario.competencia(None, hoje)
    comp = f"{mes:02d}/{ano}"
    minimo = CONFIG["volumetria"]["dia_util_minimo"]
    uteis = sum(calendario.dia_util(hoje.replace(day=d)) for d in range(1, hoje.day + 1))
    cartoes = {}
    for rid in MENSAIS:
        marca = DADOS / "entregas" / f"{rid}_{ano}-{mes:02d}.ok"
        espera = liberada(ano, mes, hoje) if rid == "volumetria" else None
        if marca.exists():
            c = dict(status="entregue", titulo=f"Entregue em {marca.read_text(encoding='utf-8').strip()}",
                     legenda=f"Competência {comp} · entrega concluída", partes=[True])
        elif espera:
            c = dict(status="aguardando", titulo=f"Liberada a partir de {espera:%d/%m/%Y}",
                     legenda=f"Competência {comp} · dia útil {uteis} de {minimo}, faltam {minimo - uteis}",
                     partes=[i < uteis for i in range(minimo)])
        else:
            c = dict(status="pendente", titulo="Ainda não entregue", partes=[False],
                     legenda=f"Competência {comp} · o Agendador tenta todos os dias até entregar")
        cartoes[rid] = dict(c, nome=ROTINAS[rid]["nome"], descricao=ROTINAS[rid]["descricao"], competencia=comp)
    proximo = proximo_historico(datetime.combine(hoje, datetime.now().time()))
    cartoes["gestta-historico"] = dict(
        nome="Gestta histórico", status="aguardando", partes=[False], titulo=f"Próxima: {proximo:%d/%m/%Y}",
        legenda="Semestral · 01/01 e 01/07 às 07:00, na Gestta completa (dia 2 repete se falhar)",
        descricao="Acrescenta o semestre anterior ao histórico. Não duplica; também pode ser executado à mão.")
    return cartoes


app.jinja_env.filters.update(data_hora=data_hora, rotulo=lambda s: STATUS.get(s, s),
                             nome_rotina=lambda r: ROTINAS.get(r, {}).get("nome", r))
app.jinja_env.globals.update(duracao=duracao, situacao=situacao, ROTINAS=ROTINAS)


@app.context_processor
def cabecalho():
    return dict(agendador=agendador(), agora=datetime.now())


# ------------------------------ páginas ------------------------------
@app.route("/")
def painel():
    agora = datetime.now()
    agora_min = agora.hour * 60 + agora.minute
    agenda = tarefas()
    cartoes = entregas(agora.date())
    with historico.conectar() as c:
        do_dia = c.execute("SELECT * FROM execucoes WHERE inicio >= ? ORDER BY id",
                           (agora.strftime("%Y-%m-%d 00:00:00"),)).fetchall()
        erros_24h = c.execute("SELECT COUNT(*) FROM execucoes WHERE status = 'erro' AND inicio >= ?",
                              ((agora - timedelta(days=1)).strftime(historico.FORMATO),)).fetchone()[0]
        rotinas = []
        for rid, r in ROTINAS.items():
            ultima = c.execute("SELECT * FROM execucoes WHERE rotina = ? AND status != 'nada' ORDER BY id DESC LIMIT 1",
                               (rid,)).fetchone()
            verificada = c.execute("SELECT * FROM execucoes WHERE rotina = ? ORDER BY id DESC LIMIT 1",
                                   (rid,)).fetchone()
            rotinas.append(dict(id=rid, **r, ultima=ultima, verificada=verificada, frequencia=frequencia(rid),
                                tarefa_info=agenda.get(r["tarefa"])))

    for x in rotinas:
        # status: em andamento > falha/aviso da última > entrega do mês (mensais) > última execução
        st_ultima = situacao(x["ultima"]) if x["ultima"] else None
        if x["verificada"] and situacao(x["verificada"]) == "executando":
            x["status"] = "executando"
        elif st_ultima in ("erro", "interrompida", "atencao"):
            x["status"] = st_ultima
        elif x["id"] in MENSAIS:
            x["status"] = cartoes[x["id"]]["status"]
        elif x["id"] == "gestta-historico":
            x["status"] = "ok" if st_ultima else "aguardando"
        else:
            x["status"] = "ok" if st_ultima else "manual" if not x["tarefa"] else "sem"
        info = x["tarefa_info"]
        if x["id"] == "gestta-historico":              # segue a tarefa da Gestta completa
            info = agenda.get(ROTINAS["gestta-completa"]["tarefa"])
            x["proxima"] = "Desabilitada" if info and info["Estado"] == "Disabled" else \
                f"{proximo_historico(agora):%d/%m/%Y %H:%M}"
        else:
            x["proxima"] = ("Sem agendamento" if not x["tarefa"] else "Desabilitada"
                            if info and info["Estado"] == "Disabled" else (info or {}).get("Proxima") or "—")

    # agenda de hoje: execuções reais + horários agendados ainda por vir (ou que passaram sem rodar)
    linhas = []
    for x in rotinas:
        execs = [e for e in do_dia if e["rotina"] == x["id"]]
        hs = horarios(x["id"])
        if not hs and not execs:
            continue
        marcas = []
        for e in execs:
            ini, st = quando(e["inicio"]), situacao(e)
            marcas.append(dict(minuto=ini.hour * 60 + ini.minute, tipo=MARCA.get(st, "feita"),
                               link=url_for("execucao", eid=e["id"]),
                               titulo=f"{ini:%H:%M} · {STATUS.get(st, st)} · {e['origem']}"
                                      + (f" · {e['resumo']}" if e["resumo"] else "")))
        for h in hs:
            m = int(h[:2]) * 60 + int(h[3:])
            if any(0 <= mk["minuto"] - m < 30 for mk in marcas):
                continue
            passou = m < agora_min - 5
            marcas.append(dict(minuto=m, tipo="perdida" if passou else "proxima", link=None,
                               titulo=f"{h} · {'não executou' if passou else 'agendada'}"))
        linhas.append(dict(nome=x["nome"], sub=x["frequencia"] if x["tarefa"] else "manual", marcas=marcas))

    proximas = [(datetime.strptime(x["tarefa_info"]["Proxima"], "%d/%m/%Y %H:%M"), x["nome"]) for x in rotinas
                if x["tarefa_info"] and x["tarefa_info"].get("Proxima") and x["tarefa_info"]["Estado"] != "Disabled"]
    feitas = [e for e in do_dia if e["status"] != "nada"]
    ok_hoje = [e for e in feitas if e["status"] == "ok"]
    return render_template(
        "painel.html", rotinas=rotinas, cartoes=list(cartoes.values()), linhas=linhas, agora_min=agora_min,
        problemas=[x for x in rotinas if x["status"] in ("erro", "interrompida")],
        avisos=[x for x in rotinas if x["status"] in ("atencao", "pendente")],
        proxima=min(proximas) if proximas else None, erros_24h=erros_24h, feitas=feitas, ok_hoje=ok_hoje,
        rodando=sum(situacao(e) == "executando" for e in feitas),
        atualizado=max(ok_hoje, key=lambda e: e["fim"] or "", default=None),
        entregues=sum(cartoes[r]["status"] == "entregue" for r in MENSAIS),
        competencia=cartoes["satisfacao"]["competencia"], agenda_ok=bool(agenda))


@app.route("/execucoes")
def execucoes():
    rotina, status = request.args.get("rotina", ""), request.args.get("status", "")
    pagina = max(1, int(request.args.get("pagina", "1") or 1))
    filtros, valores = [], []
    if rotina:
        filtros.append("rotina = ?")
        valores.append(rotina)
    if status:
        filtros.append("status = ?")
        valores.append(status)
    else:
        filtros.append("status != 'nada'")
    where = f"WHERE {' AND '.join(filtros)}"
    with historico.conectar() as c:
        total = c.execute(f"SELECT COUNT(*) FROM execucoes {where}", valores).fetchone()[0]
        linhas = c.execute(f"SELECT * FROM execucoes {where} ORDER BY id DESC LIMIT 50 OFFSET ?",
                           (*valores, (pagina - 1) * 50)).fetchall()
    return render_template("execucoes.html", linhas=linhas, total=total, mais=total > pagina * 50, pagina=pagina,
                           rotina=rotina, status=status)


@app.route("/execucoes/<int:eid>")
def execucao(eid: int):
    with historico.conectar() as c:
        e = c.execute("SELECT * FROM execucoes WHERE id = ?", (eid,)).fetchone()
        if not e:
            flash(f"Execução {eid} não encontrada.", "erro")
            return redirect(url_for("execucoes"))
        entregas = c.execute("SELECT * FROM entregas WHERE execucao = ? ORDER BY ordem", (eid,)).fetchall()
    grupos: dict[str, list] = {}
    for x in entregas:
        grupos.setdefault(x["titulo"], []).append(dict(x, avisos=json.loads(x["avisos"] or "[]")))
    arquivo = LOGS / "execucoes" / f"{eid}.log"
    texto = arquivo.read_text(encoding="utf-8", errors="replace").splitlines()[-600:] if arquivo.exists() else []
    return render_template("execucao.html", e=e, grupos=grupos, log=texto)


@app.route("/executar", methods=["POST"])
def executar():
    rid = request.form.get("rotina", "")
    r = ROTINAS.get(rid)
    if not r:
        flash("Rotina desconhecida.", "erro")
        return redirect(url_for("painel"))
    args = [*r["args"], "--origem", "portal"]
    competencia = request.form.get("competencia", "").strip()
    if competencia:
        if "competencia" not in r["opcoes"] or not re.fullmatch(r"\d{4}-\d{2}|\d{2}/\d{4}", competencia):
            flash("Competência inválida: use AAAA-MM ou MM/AAAA.", "erro")
            return redirect(url_for("painel"))
        args += ["--competencia", competencia]
    for opcao in ("forcar", "completa"):
        if request.form.get(opcao) and opcao in r["opcoes"]:
            args.append(f"--{opcao}")
    if request.form.get("sem_email"):
        args.append("--sem-email")

    with historico.conectar() as c:
        atual = historico.em_execucao(c, rid)
    if atual:
        flash(f"{r['nome']} já está em execução.", "atencao")
        return redirect(url_for("execucao", eid=atual["id"]))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    p = subprocess.Popen([sys.executable, "executar.py", *args], cwd=RAIZ, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
    for _ in range(40):                                 # espera a execução aparecer no histórico (até ~10 s)
        with historico.conectar() as c:
            e = c.execute("SELECT id FROM execucoes WHERE pid = ? ORDER BY id DESC LIMIT 1", (p.pid,)).fetchone()
        if e:
            flash(f"{r['nome']} iniciada.", "ok")
            return redirect(url_for("execucao", eid=e["id"]))
        if p.poll() is not None:
            break
        time.sleep(0.25)
    flash(f"{r['nome']}: a execução não começou (código {p.poll()}). Veja o arquivo de log.", "erro")
    return redirect(url_for("log_geral", ver="arquivo"))


@app.route("/log")
def log_geral():
    """Eventos de um dia (uma linha por execução, inclusive as verificações sem ação) ou o arquivo rotinas.log."""
    if request.args.get("ver") == "arquivo":
        nivel = request.args.get("nivel", "")
        arquivo = LOGS / "rotinas.log"
        linhas = arquivo.read_text(encoding="utf-8", errors="replace").splitlines()[-3000:] if arquivo.exists() else []
        if nivel:
            linhas = [l for l in linhas if f" {nivel} " in l]
        return render_template("log.html", arquivo=True, linhas=linhas[-500:], nivel=nivel)

    try:
        dia = date.fromisoformat(request.args.get("dia", ""))
    except ValueError:
        dia = date.today()
    with historico.conectar() as c:
        execs = c.execute("SELECT * FROM execucoes WHERE inicio >= ? AND inicio < ? ORDER BY id DESC",
                          (f"{dia} 00:00:00", f"{dia + timedelta(days=1)} 00:00:00")).fetchall()
    niveis = {"ok": "OK", "nada": "Info", "atencao": "Atenção", "executando": "Rodando"}
    textos = {"ok": "Concluída", "atencao": "Concluída com avisos", "erro": "Falhou", "executando": "Em andamento",
              "interrompida": "Interrompida (o processo terminou sem registrar o fim)"}
    eventos = []
    for e in execs:
        st = situacao(e)
        partes = ["Verificação · nada a fazer"] if st == "nada" else \
            [textos.get(st, st), e["resumo"] or "", duracao(e)]
        eventos.append(dict(id=e["id"], hora=data_hora(e["inicio"], "%H:%M"), nivel=niveis.get(st, "Erro"),
                            rotina=e["rotina"], msg=" · ".join(p for p in [*partes, e["origem"]] if p)))
    so_erros = request.args.get("nivel") == "erro"
    if so_erros:
        eventos = [x for x in eventos if x["nivel"] == "Erro"]
    return render_template("log.html", arquivo=False, eventos=eventos, dia=dia, so_erros=so_erros,
                           anterior=dia - timedelta(days=1),
                           seguinte=dia + timedelta(days=1) if dia < date.today() else None)


if __name__ == "__main__":
    from waitress import serve
    porta = int(CONFIG.get("portal", {}).get("porta", 8080))
    print(f"Portal Rotinas BI em http://0.0.0.0:{porta}  (Ctrl+C encerra)")
    serve(app, host="0.0.0.0", port=porta, threads=8)
