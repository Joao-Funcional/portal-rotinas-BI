r"""
Portal web das Rotinas BI: acompanha as execuções e permite executar/reprocessar uma rotina.

    python painel.py            (http://<servidor>:<portal.porta do config.yaml>, só na rede interna)

Senha de acesso: variável de ambiente PORTAL_SENHA. O agendamento continua no Agendador de Tarefas
(agendar.ps1); o portal lê o histórico gravado pelo executar.py (nucleo/historico.py) e o estado das tarefas.
"""
import json
import re
import secrets
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from functools import wraps

from flask import Flask, flash, redirect, render_template, request, session, url_for

from conectores.onvio_auth import variavel_ambiente
from nucleo import calendario, historico
from nucleo.config import CONFIG, DADOS, LOGS, RAIZ

ROTINAS = {
    "chamados": dict(nome="Chamados Onvio", tarefa="Rotinas BI - Chamados", args=["chamados"],
                     descricao="Sincroniza os chamados do Onvio e envia os 8 arquivos.", opcoes=["completa"]),
    "satisfacao": dict(nome="Satisfação Onvio", tarefa="Rotinas BI - Satisfacao", args=["satisfacao"],
                       descricao="8 PDFs de avaliação do mês anterior, no dia 1.", opcoes=["competencia"]),
    "volumetria": dict(nome="Volumetria Tarefas TP", tarefa="Rotinas BI - Volumetria", args=["volumetria"],
                       descricao="Tarefas do mês anterior por competência, no 6º dia útil.",
                       opcoes=["competencia", "forcar"]),
    "gestta-completa": dict(nome="Gestta completa", tarefa="Rotinas BI - Gestta completa",
                            args=["gestta", "--modo", "completa"],
                            descricao="Tarefas do mês, Tarefas/Horas/Clientes do semestre (+ histórico em jan/jul).",
                            opcoes=[]),
    "gestta-mes": dict(nome="Gestta Tarefas Diárias", tarefa="Rotinas BI - Gestta mes", args=["gestta", "--modo", "mes"],
                       descricao="Tarefas do mês para o Monitor de Guias, 7 vezes ao dia.", opcoes=[]),
    "gestta-historico": dict(nome="Gestta histórico", tarefa=None, args=["gestta", "--modo", "historico"],
                             descricao="Acrescenta o semestre anterior ao histórico (só manual; não duplica).",
                             opcoes=[]),
}
STATUS = {"ok": "OK", "atencao": "Atenção", "erro": "Erro", "nada": "Sem ação", "executando": "Executando",
          "interrompida": "Interrompida", "sem_dados": "Sem dados", "pulado": "Não executado", "aviso": "Aviso"}

app = Flask(__name__, template_folder="web/templates", static_folder="web/static")
_chave = DADOS / "portal.chave"
if not _chave.exists():
    _chave.write_text(secrets.token_hex(32), encoding="utf-8")
app.secret_key = _chave.read_text(encoding="utf-8").strip()
app.permanent_session_lifetime = timedelta(hours=12)


# ------------------------------ apoio ------------------------------
def data_hora(texto: str | None) -> str:
    return datetime.strptime(texto, historico.FORMATO).strftime("%d/%m/%Y %H:%M") if texto else ""


def duracao(e) -> str:
    """Duração da execução; a que ainda roda conta até agora e a interrompida fica em branco."""
    if e["fim"]:
        fim_dt = datetime.strptime(e["fim"], historico.FORMATO)
    elif situacao(e) == "executando":
        fim_dt = datetime.now()
    else:
        return ""
    s = int((fim_dt - datetime.strptime(e["inicio"], historico.FORMATO)).total_seconds())
    return f"{s // 3600}h{s % 3600 // 60:02d}" if s >= 3600 else f"{s // 60}min{s % 60:02d}s" if s >= 60 else f"{s}s"


def situacao(e) -> str:
    """Status para exibir: uma execução 'executando' cujo processo terminou foi interrompida."""
    if e["status"] == "executando" and not historico.processo_ativo(e["pid"]):
        return "interrompida"
    return e["status"]


app.jinja_env.filters.update(data_hora=data_hora, rotulo=lambda s: STATUS.get(s, s),
                             nome_rotina=lambda r: ROTINAS.get(r, {}).get("nome", r))
app.jinja_env.globals.update(duracao=duracao, situacao=situacao, ROTINAS=ROTINAS)

_tarefas = {"em": 0.0, "dados": {}}


def tarefas() -> dict:
    """Estado das tarefas da pasta 'Rotinas BI' do Agendador (cache de 60 s)."""
    if time.time() - _tarefas["em"] < 60:
        return _tarefas["dados"]
    script = ("Get-ScheduledTask -TaskPath '\\Rotinas BI\\' -ErrorAction SilentlyContinue | ForEach-Object { "
              "$i = $_ | Get-ScheduledTaskInfo; [pscustomobject]@{ Nome = $_.TaskName; Estado = \"$($_.State)\"; "
              "Proxima = if ($i.NextRunTime) { $i.NextRunTime.ToString('dd/MM/yyyy HH:mm') } else { '' } } } "
              "| ConvertTo-Json -Compress")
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


def pendencias() -> list[dict]:
    """Competência mensal (mês anterior) de Satisfação e Volumetria: entregue ou não."""
    from rotinas.volumetria import liberada
    hoje = date.today()
    ano, mes = calendario.competencia(None, hoje)
    itens = []
    for rotina, nome in (("satisfacao", "Satisfação Onvio"), ("volumetria", "Volumetria Tarefas TP")):
        marca = DADOS / "entregas" / f"{rotina}_{ano}-{mes:02d}.ok"
        if marca.exists():
            itens.append(dict(nome=nome, competencia=f"{mes:02d}/{ano}", status="ok",
                              texto=f"Entregue em {marca.read_text(encoding='utf-8').strip()}"))
            continue
        espera = liberada(ano, mes, hoje) if rotina == "volumetria" else None
        if espera:
            itens.append(dict(nome=nome, competencia=f"{mes:02d}/{ano}", status="nada",
                              texto=f"Liberada a partir de {espera:%d/%m/%Y}"))
        else:
            itens.append(dict(nome=nome, competencia=f"{mes:02d}/{ano}", status="atencao",
                              texto="Pendente: o Agendador tenta todos os dias até entregar"))
    return itens


def exige_login(fn):
    @wraps(fn)
    def interno(*a, **kw):
        if not session.get("ok"):
            return redirect(url_for("entrar", proximo=request.path))
        return fn(*a, **kw)
    return interno


# ------------------------------ páginas ------------------------------
@app.route("/entrar", methods=["GET", "POST"])
def entrar():
    senha = variavel_ambiente("PORTAL_SENHA")
    if request.method == "POST":
        time.sleep(1)                                   # freia tentativas repetidas
        if senha and secrets.compare_digest(request.form.get("senha", ""), senha):
            session.permanent = True
            session["ok"] = True
            proximo = request.args.get("proximo", "/")
            return redirect(proximo if proximo.startswith("/") and not proximo.startswith("//") else "/")
        flash("Senha incorreta.", "erro")
    return render_template("entrar.html", sem_senha=not senha)


@app.route("/sair")
def sair():
    session.clear()
    return redirect(url_for("entrar"))


@app.route("/")
@exige_login
def painel():
    agenda = tarefas()
    cartoes = []
    with historico.conectar() as c:
        for rid, r in ROTINAS.items():
            ultima = c.execute("SELECT * FROM execucoes WHERE rotina = ? AND status != 'nada' ORDER BY id DESC LIMIT 1",
                               (rid,)).fetchone()
            verificada = c.execute("SELECT * FROM execucoes WHERE rotina = ? ORDER BY id DESC LIMIT 1",
                                   (rid,)).fetchone()
            cartoes.append(dict(id=rid, **r, ultima=ultima, verificada=verificada, tarefa_info=agenda.get(r["tarefa"])))
        recentes = c.execute("SELECT * FROM execucoes WHERE status != 'nada' ORDER BY id DESC LIMIT 12").fetchall()
        erros_24h = c.execute("SELECT COUNT(*) FROM execucoes WHERE status = 'erro' AND inicio >= ?",
                              ((datetime.now() - timedelta(days=1)).strftime(historico.FORMATO),)).fetchone()[0]
    return render_template("painel.html", cartoes=cartoes, recentes=recentes, pendencias=pendencias(),
                           erros_24h=erros_24h, agenda_ok=bool(agenda))


@app.route("/execucoes")
@exige_login
def execucoes():
    rotina, status = request.args.get("rotina", ""), request.args.get("status", "")
    todas = request.args.get("todas") == "1"
    pagina = max(1, int(request.args.get("pagina", "1") or 1))
    filtros, valores = [], []
    if rotina:
        filtros.append("rotina = ?")
        valores.append(rotina)
    if status:
        filtros.append("status = ?")
        valores.append(status)
    elif not todas:
        filtros.append("status != 'nada'")
    where = f"WHERE {' AND '.join(filtros)}" if filtros else ""
    with historico.conectar() as c:
        linhas = c.execute(f"SELECT * FROM execucoes {where} ORDER BY id DESC LIMIT 51 OFFSET ?",
                           (*valores, (pagina - 1) * 50)).fetchall()
    return render_template("execucoes.html", linhas=linhas[:50], mais=len(linhas) > 50, pagina=pagina,
                           rotina=rotina, status=status, todas=todas)


@app.route("/execucoes/<int:eid>")
@exige_login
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
@exige_login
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
    flash(f"{r['nome']}: a execução não começou (código {p.poll()}). Veja o log geral.", "erro")
    return redirect(url_for("log_geral"))


@app.route("/log")
@exige_login
def log_geral():
    nivel = request.args.get("nivel", "")
    arquivo = LOGS / "rotinas.log"
    linhas = arquivo.read_text(encoding="utf-8", errors="replace").splitlines()[-3000:] if arquivo.exists() else []
    if nivel:
        linhas = [l for l in linhas if f" {nivel} " in l]
    return render_template("log.html", linhas=linhas[-500:], nivel=nivel)


if __name__ == "__main__":
    from waitress import serve
    porta = int(CONFIG.get("portal", {}).get("porta", 8080))
    print(f"Portal Rotinas BI em http://0.0.0.0:{porta}  (Ctrl+C encerra)")
    serve(app, host="0.0.0.0", port=porta, threads=8)
