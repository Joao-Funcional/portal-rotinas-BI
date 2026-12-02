r"""
Executa as rotinas (pelo Agendador de Tarefas, pelo portal ou manualmente).

    python executar.py satisfacao [--competencia 2026-11]
    python executar.py volumetria [--competencia 2026-11] [--forcar]
    python executar.py chamados [--completa]
    python executar.py todas                      (Satisfação, Volumetria e Chamados)
    python executar.py gestta --modo completa|mes|historico
    python executar.py email          (só envia um e-mail de teste, sem rodar rotina)
Opções gerais: --sem-email, --agendado e --origem (agendador | portal | manual).

Sem --competencia, vale o mês anterior. Cada competência entregue de Satisfação e Volumetria fica registrada
em pastas.dados/entregas; com --agendado (uso do Agendador, que roda todo dia), a rotina não faz nada nem envia
e-mail quando a competência já foi entregue ou ainda não foi liberada. Se der erro, tenta de novo no dia seguinte.
Cada execução fica no histórico do portal (nucleo/historico.py); a mesma rotina não roda duas vezes ao mesmo tempo.
Código de saída: 0 = tudo certo, 1 = alguma entrega com erro.
"""
import argparse
import sys
from datetime import date, datetime

from conectores.onvio_auth import variavel_ambiente
from nucleo import calendario, email, historico
from nucleo.config import AMBIENTE, DADOS, SAIDA, Resultado
from nucleo.registro import coletar, log, log_da_execucao

ENTREGAS = DADOS / "entregas"
Bloco = tuple[str, list[Resultado], list[str]]      # título, resultados, avisos gerais (um e-mail)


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


def mensais(args) -> list[Bloco]:
    """Satisfação, Volumetria e Chamados: um e-mail por rotina."""
    hoje = date.today()
    nomes = ["satisfacao", "volumetria", "chamados"] if args.rotina == "todas" else [args.rotina]
    blocos = []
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
        blocos.append((titulo, resultados, [g for g in gerais if not any(g in r.avisos for r in resultados)]))
    return blocos


def gestta(args) -> list[Bloco]:
    """Gestta diário: um e-mail por relatório, como na rotina antiga."""
    from rotinas import gestta as rotina
    log.info("Gestta | modo=%s | destino=%s", args.modo, rotina.DESTINO)
    try:
        return rotina.executar(args.modo, datetime.now())
    except Exception as exc:
        log.error("gestta: %s", exc)
        return [("Gestta", [Resultado("Gestta", "erro", str(exc))], [])]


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
    ap.add_argument("--origem", choices=["agendador", "portal", "manual"], default="manual")
    args = ap.parse_args()

    if args.rotina == "email":
        ok = email.enviar([email.montar("Teste de e-mail", [Resultado("Teste", "ok", "SMTP configurado corretamente")], [])])
        print(f"E-mail de teste enviado para {', '.join(email.PARA)}" if ok else "E-mail de teste NÃO enviado; veja o erro acima")
        sys.exit(0 if ok else 1)

    rotina = f"gestta-{args.modo}" if args.rotina == "gestta" else args.rotina
    try:
        execucao = historico.iniciar(rotina, " ".join(sys.argv[1:]), args.origem)
    except historico.JaEmExecucao as exc:
        log.warning("Não executado: %s", exc)
        sys.exit(0)
    log_da_execucao(execucao)
    log.info("Início | execução %d | %s | origem=%s | ambiente=%s | saída=%s",
             execucao, " ".join(sys.argv[1:]), args.origem, AMBIENTE, SAIDA)

    try:
        blocos = gestta(args) if args.rotina == "gestta" else mensais(args)
    except Exception as exc:                         # proteção: a execução nunca fica "executando" para sempre
        log.exception("Falha inesperada")
        blocos = [(rotina, [Resultado(rotina, "erro", f"falha inesperada: {exc}")], [])]
    status = historico.finalizar(execucao, blocos)

    erros = 0
    for titulo, resultados, _ in blocos:
        erros += sum(r.status == "erro" for r in resultados)
        print(f"\n== {titulo}")
        for r in resultados:
            print(f"   {r.status:9} {r.nome}: {r.detalhe}")
    if blocos and not args.sem_email:
        mensagens = [email.montar(*b) for b in blocos]
        conta = variavel_ambiente("GESTTA_USUARIO") if args.rotina == "gestta" else ""   # como na rotina antiga
        email.enviar([(a, t, h, para + [conta] if conta and conta not in para else para) for a, t, h, para in mensagens])
    log.info("Fim | execução %d | %s | %d erro(s)", execucao, status, erros)
    sys.exit(1 if erros else 0)


if __name__ == "__main__":
    main()
