"""E-mails pelo SMTP da empresa. Credenciais nas variáveis de ambiente:
SMTP_HOST, SMTP_PORTA (587 = STARTTLS, 465 = SSL), SMTP_USUARIO, SMTP_SENHA e SMTP_REMETENTE (opcional).

Assunto sempre começa com [Rotinas BI] (para regras do Outlook), seguido de [Sucesso], [Sucesso][Atenção] ou [Erro].
O corpo vai em HTML (tabela por entrega) e em texto simples, para leitores sem HTML."""
import smtplib
import socket
from datetime import datetime
from email.message import EmailMessage
from html import escape

from conectores.onvio_auth import variavel_ambiente
from nucleo.config import CONFIG, LOGS, Resultado
from nucleo.registro import log

PARA = CONFIG["email"]["para"]
ERROS = CONFIG["email"]["erros"]
PREFIXO = "[Rotinas BI]"
ROTULOS = {"ok": "OK", "sem_dados": "Sem dados", "pulado": "Não executado", "erro": "Erro"}
CORES = {"ok": "#1e7e34", "sem_dados": "#8a6d00", "pulado": "#5f6368", "erro": "#c62828"}
SITUACAO = {"[Sucesso]": ("Tudo certo", "#1e7e34"), "[Sucesso][Atenção]": ("Concluída com avisos", "#8a6d00"),
            "[Erro]": ("Concluída com erro", "#c62828")}

Mensagem = tuple[str, str, str, list[str]]          # assunto, texto, html, destinatários


def montar(titulo: str, resultados: list[Resultado], gerais: list[str]) -> Mensagem:
    erro = any(r.status == "erro" for r in resultados)
    atencao = gerais or any(r.avisos or r.status == "sem_dados" for r in resultados)
    tag = "[Erro]" if erro else "[Sucesso][Atenção]" if atencao else "[Sucesso]"
    contagem = {s: sum(r.status == s for r in resultados) for s in ROTULOS}
    resumo = " · ".join(f"{n} {ROTULOS[s].lower()}" for s, n in contagem.items() if n)
    rodape = (f"Servidor {socket.gethostname()} · {datetime.now():%d/%m/%Y %H:%M} · "
              f"Registro completo: {LOGS / 'rotinas.log'}")
    para = PARA + [e for e in ERROS if e not in PARA] if erro else PARA
    return (f"{PREFIXO}{tag} {titulo}", _texto(titulo, tag, resumo, resultados, gerais, rodape),
            _html(titulo, tag, resumo, resultados, gerais, rodape), para)


def _ordem(r: Resultado) -> int:
    """Erros primeiro, depois o que tem aviso ou veio sem dados, por último o que deu certo."""
    return 0 if r.status == "erro" else 1 if r.avisos or r.status != "ok" else 2


def _texto(titulo, tag, resumo, resultados, gerais, rodape) -> str:
    linhas = [f"{titulo}: {SITUACAO[tag][0]} ({resumo})", ""]
    for r in sorted(resultados, key=_ordem):
        linhas.append(f"[{ROTULOS[r.status]}] {r.nome}: {r.detalhe}")
        if r.caminho:
            linhas.append(f"    {r.caminho}")
        linhas += [f"    Aviso: {a}" for a in r.avisos]
    if gerais:
        linhas += ["", "Avisos gerais:", *(f"- {a}" for a in gerais)]
    return "\n".join(linhas + ["", rodape])


def _html(titulo, tag, resumo, resultados, gerais, rodape) -> str:
    situacao, cor = SITUACAO[tag]
    celula = "padding:8px 10px;border-bottom:1px solid #e8eaed;vertical-align:top"
    linhas = []
    for r in sorted(resultados, key=_ordem):
        link = ""
        if r.caminho:
            rotulo = "Abrir no SharePoint" if r.caminho.startswith("http") else escape(r.caminho)
            link = f'<a href="{escape(r.caminho)}" style="color:#0b57d0;text-decoration:none">{rotulo}</a>'
        avisos = "".join(f'<div style="color:#8a6d00;font-size:12px;margin-top:4px">&#9888; {escape(a)}</div>'
                         for a in r.avisos)
        linhas.append(
            f'<tr><td style="{celula};white-space:nowrap">'
            f'<span style="background:{CORES[r.status]};color:#fff;border-radius:10px;padding:2px 9px;font-size:12px">'
            f'{ROTULOS[r.status]}</span></td>'
            f'<td style="{celula}"><b>{escape(r.nome)}</b>'
            f'<div style="color:#444;font-size:13px;margin-top:2px;word-break:break-word">{escape(r.detalhe)}</div>'
            f'{avisos}</td>'
            f'<td style="{celula};white-space:nowrap;font-size:13px">{link}</td></tr>')
    bloco_gerais = ""
    if gerais:
        itens = "".join(f"<li>{escape(a)}</li>" for a in gerais)
        bloco_gerais = (f'<div style="margin-top:16px;padding:10px 14px;background:#fff8e1;border-left:4px solid #8a6d00">'
                        f'<b>Avisos gerais</b><ul style="margin:6px 0 0 18px;padding:0">{itens}</ul></div>')
    return (
        f'<div style="font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#202124;max-width:820px">'
        f'<div style="border-left:6px solid {cor};padding:10px 16px;background:#f8f9fa">'
        f'<div style="font-size:18px;font-weight:600">{escape(titulo)}</div>'
        f'<div style="color:{cor};font-weight:600;margin-top:2px">{situacao}</div>'
        f'<div style="color:#5f6368;font-size:13px;margin-top:2px">{escape(resumo)}</div></div>'
        f'<table style="border-collapse:collapse;width:100%;margin-top:12px">{"".join(linhas)}</table>'
        f'{bloco_gerais}'
        f'<div style="color:#80868b;font-size:12px;margin-top:18px">{escape(rodape)}</div></div>')


def enviar(mensagens: list[Mensagem]) -> bool:
    """Envia as mensagens; devolve True se todas foram enviadas."""
    host, usuario, senha = (variavel_ambiente(n) for n in ("SMTP_HOST", "SMTP_USUARIO", "SMTP_SENHA"))
    if not (host and usuario and senha):
        log.error("E-mails não enviados: defina SMTP_HOST, SMTP_USUARIO e SMTP_SENHA.")
        return False
    porta = int(variavel_ambiente("SMTP_PORTA") or 587)
    remetente = variavel_ambiente("SMTP_REMETENTE") or usuario
    enviados = 0
    try:
        if porta == 465:
            smtp = smtplib.SMTP_SSL(host, porta, timeout=60)
        else:
            smtp = smtplib.SMTP(host, porta, timeout=60)
            smtp.starttls()
        with smtp:
            smtp.login(usuario, senha)
            for assunto, texto, html, para in mensagens:
                msg = EmailMessage()
                msg["Subject"], msg["From"], msg["To"] = assunto, remetente, ", ".join(para)
                msg.set_content(texto)
                msg.add_alternative(html, subtype="html")
                try:
                    smtp.send_message(msg)
                    log.info("E-mail enviado: %s", assunto)
                    enviados += 1
                except Exception as exc:
                    log.error("Falha ao enviar o e-mail '%s': %s", assunto, exc)
    except Exception as exc:
        log.error("Falha ao conectar no SMTP %s:%s: %s", host, porta, exc)
    return enviados == len(mensagens)
