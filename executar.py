r"""
Executa as rotinas (pelo Agendador de Tarefas ou manualmente).

    python executar.py satisfacao [--competencia 2026-11]
    python executar.py volumetria [--competencia 2026-11] [--forcar]
    python executar.py chamados [--completa]
    python executar.py todas                      (Satisfação, Volumetria e Chamados)
    python executar.py gestta --modo completa|mes|historico
    python executar.py email          (só envia um e-mail de teste, sem rodar rotina)
Opções gerais: --sem-email e --agendado.

Sem --competencia, vale o mês anterior. Cada competência entregue de Satisfação e Volumetria fica registrada
em pastas.dados/entregas; com --agendado (uso do Agendador, que roda todo dia), a rotina não faz nada nem envia
e-mail quando a competência já foi entregue ou ainda não foi liberada. Se der erro, tenta de novo no dia seguinte.
Código de saída: 0 = tudo certo, 1 = alguma entrega com erro.
"""
import argparse
import sys
from datetime import date, datetime

from conectores.onvio_auth import variavel_ambiente
from nucleo import calendario, email
from nucleo.config import AMBIENTE, DADOS, SAIDA, Resultado
from nucleo.registro import coletar, log

ENTREGAS = DADOS / "entregas"


def marca(nome: str, ano: int, mes: int):
    return ENTREGAS / f"{nome}_{ano}-{mes:02d}.ok"


def rodar(nome: str, args, hoje: date) -> tuple[str, list[Resultado]] | None:
    """Executa uma rotina; devolve None quando, no modo agendado, não havia nada a fazer."""
    if nome == "chamados":
        from rotinas import chamados
        return f"Chamados Onvio {hoje:%d/%m/%Y}", chamados.executar(args.completa)

    ano, mes = calendario.competencia(args.competencia, hoje)
    if args.agendado and marca(nome, ano, mes).exists():
        log.info("%s %02d/%d: já entregue.", nome, mes, ano)
        return None
    if nome == "satisfacao":
        from rotinas import satisfacao
        titulo, resultados = f"Satisfação Onvio {mes:02d}/{ano}", satisfacao.executar(ano, mes)
    else:
        from rotinas import volumetria
        titulo, resultados = f"Volumetria Tarefas TP {mes:02d}/{ano}", volumetria.executar(ano, mes, hoje, args.forcar)
    if args.agendado and all(r.status == "pulado" for r in resultados):
        return None
    if not args.forcar and all(r.status in ("ok", "sem_dados") for r in resultados):
        ENTREGAS.mkdir(exist_ok=True)
        marca(nome, ano, mes).write_text(f"{date.today():%d/%m/%Y}\n", encoding="utf-8")
    return titulo, resultados


def gestta(args) -> None:
    """Gestta diário: um e-mail por relatório, como na rotina antiga."""
    from rotinas import gestta as rotina
    log.info("Início | ambiente=%s | gestta modo=%s | destino=%s", AMBIENTE, args.modo, rotina.DESTINO)
    try:
        emails = rotina.executar(args.modo, datetime.now())
    except Exception as exc:
        log.error("gestta: %s", exc)
        emails = [("Gestta", [Resultado("Gestta", "erro", str(exc))], [])]
    erros = 0
    for titulo, resultados, gerais in emails:
        erros += sum(r.status == "erro" for r in resultados)
        print(f"\n== {titulo}")
        for r in resultados:
            print(f"   {r.status:9} {r.nome}: {r.detalhe}")
    if not args.sem_email:
        conta = variavel_ambiente("GESTTA_USUARIO")      # a rotina antiga também avisava a conta do Gestta
        mensagens = [email.montar(*m) for m in emails]
        email.enviar([(a, t, h, para + [conta] if conta and conta not in para else para) for a, t, h, para in mensagens])
    log.info("Fim | %d erro(s)", erros)
    sys.exit(1 if erros else 0)


def main() -> None:
    ap = argparse.ArgumentParser(description="Rotinas BI")
    ap.add_argument("rotina", choices=["satisfacao", "volumetria", "chamados", "todas", "gestta", "email"])
    ap.add_argument("--modo", choices=["completa", "mes", "historico"], default="completa", help="gestta")
    ap.add_argument("--competencia", help="AAAA-MM ou MM/AAAA (padrão: mês anterior)")
    ap.add_argument("--forcar", action="store_true", help="volumetria: gera mesmo antes do 6º dia útil")
    ap.add_argument("--completa", action="store_true", help="chamados: baixa todos os chamados de novo")
    ap.add_argument("--agendado", action="store_true",
                    help="não faz nada (nem e-mail) se a competência já foi entregue ou ainda não foi liberada")
    ap.add_argument("--sem-email", action="store_true")
    args = ap.parse_args()

    if args.rotina == "email":
        ok = email.enviar([email.montar("Teste de e-mail", [Resultado("Teste", "ok", "SMTP configurado corretamente")], [])])
        print(f"E-mail de teste enviado para {', '.join(email.PARA)}" if ok else "E-mail de teste NÃO enviado; veja o erro acima")
        sys.exit(0 if ok else 1)

    if args.rotina == "gestta":
        gestta(args)

    hoje = date.today()
    nomes = ["satisfacao", "volumetria", "chamados"] if args.rotina == "todas" else [args.rotina]
    log.info("Início | ambiente=%s | rotinas=%s | saída=%s", AMBIENTE, ",".join(nomes), SAIDA)

    mensagens, erros = [], 0
    for nome in nomes:
        gerais = coletar()
        try:
            execucao = rodar(nome, args, hoje)
            if execucao is None:
                continue
            titulo, resultados = execucao
        except Exception as exc:                     # falha antes das entregas (ex.: login no Onvio)
            log.error("%s: %s", nome, exc)
            titulo, resultados = nome, [Resultado(nome, "erro", str(exc))]
            gerais = []
        erros += sum(r.status == "erro" for r in resultados)
        print(f"\n== {titulo}")
        for r in resultados:
            print(f"   {r.status:9} {r.nome}: {r.detalhe}")
        mensagens.append(email.montar(titulo, resultados, [g for g in gerais if not any(g in r.avisos for r in resultados)]))

    if mensagens and not args.sem_email:
        email.enviar(mensagens)
    log.info("Fim | %d erro(s)", erros)
    sys.exit(1 if erros else 0)


if __name__ == "__main__":
    main()
