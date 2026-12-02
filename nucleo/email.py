"""E-mails pelo SMTP da empresa. Credenciais nas variáveis de ambiente:
SMTP_HOST, SMTP_PORTA (587 = STARTTLS, 465 = SSL), SMTP_USUARIO, SMTP_SENHA e SMTP_REMETENTE (opcional)."""
import smtplib
import socket
from email.message import EmailMessage

from conectores.onvio_auth import variavel_ambiente
from nucleo.config import CONFIG, LOGS, Resultado
from nucleo.registro import log

PARA = CONFIG["email"]["para"]
ERROS = CONFIG["email"]["erros"]
ROTULOS = {"ok": "OK", "sem_dados": "SEM DADOS", "pulado": "NÃO EXECUTADO", "erro": "ERRO"}


def montar(titulo: str, resultados: list[Resultado], gerais: list[str]) -> tuple[str, str, list[str]]:
    erro = any(r.status == "erro" for r in resultados)
    atencao = gerais or any(r.avisos or r.status == "sem_dados" for r in resultados)
    tag = "[Erro]" if erro else "[Sucesso][Atenção]" if atencao else "[Sucesso]"
    linhas = []
    for r in resultados:
        linhas.append(f"{ROTULOS[r.status]:13} {r.nome}: {r.detalhe}")
        if r.caminho:
            linhas.append(f"{'':14}{r.caminho}")
        linhas += [f"{'':14}! {a}" for a in r.avisos]
    if gerais:
        linhas += ["", "Atenção:", *(f"- {a}" for a in gerais)]
    linhas += ["", f"Servidor: {socket.gethostname()} | Registro completo: {LOGS / 'rotinas.log'}"]
    return f"{tag} {titulo}", "\n".join(linhas), PARA + [e for e in ERROS if e not in PARA] if erro else PARA


def enviar(mensagens: list[tuple[str, str, list[str]]]) -> bool:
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
            for assunto, corpo, para in mensagens:
                msg = EmailMessage()
                msg["Subject"], msg["From"], msg["To"] = assunto, remetente, ", ".join(para)
                msg.set_content(corpo)
                try:
                    smtp.send_message(msg)
                    log.info("E-mail enviado: %s", assunto)
                    enviados += 1
                except Exception as exc:
                    log.error("Falha ao enviar o e-mail '%s': %s", assunto, exc)
    except Exception as exc:
        log.error("Falha ao conectar no SMTP %s:%s: %s", host, porta, exc)
    return enviados == len(mensagens)
