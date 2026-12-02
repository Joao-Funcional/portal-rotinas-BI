r"""
Executa as rotinas pela linha de comando (validação manual no servidor).

    python executar.py satisfacao [--competencia 2026-11]
    python executar.py volumetria [--competencia 2026-11] [--forcar]
    python executar.py chamados [--completa]
    python executar.py todas
    python executar.py email          (só envia um e-mail de teste, sem rodar rotina)
Opções gerais: --data AAAA-MM-DD (trata essa data como "hoje") e --sem-email.

Sem --competencia, vale o mês anterior. Os arquivos vão para pastas.saida do config.yaml.
Código de saída: 0 = tudo certo, 1 = alguma entrega com erro.
"""
import argparse
import sys
from datetime import date

from nucleo import calendario, email
from nucleo.config import AMBIENTE, SAIDA, Resultado
from nucleo.registro import coletar, log


def rodar(nome: str, args, hoje: date) -> tuple[str, list[Resultado]]:
    if nome == "satisfacao":
        from rotinas import satisfacao
        ano, mes = calendario.competencia(args.competencia, hoje)
        return f"Satisfação Onvio {mes:02d}/{ano}", satisfacao.executar(ano, mes)
    if nome == "volumetria":
        from rotinas import volumetria
        ano, mes = calendario.competencia(args.competencia, hoje)
        return f"Volumetria Tarefas TP {mes:02d}/{ano}", volumetria.executar(ano, mes, hoje, args.forcar)
    from rotinas import chamados
    return f"Chamados Onvio {hoje:%d/%m/%Y}", chamados.executar(args.completa)


def main() -> None:
    ap = argparse.ArgumentParser(description="Rotinas BI (validação)")
    ap.add_argument("rotina", choices=["satisfacao", "volumetria", "chamados", "todas", "email"])
    ap.add_argument("--competencia", help="AAAA-MM ou MM/AAAA (padrão: mês anterior)")
    ap.add_argument("--forcar", action="store_true", help="volumetria: gera mesmo antes do 6º dia útil")
    ap.add_argument("--completa", action="store_true", help="chamados: baixa todos os chamados de novo")
    ap.add_argument("--data", help="AAAA-MM-DD; trata essa data como 'hoje'")
    ap.add_argument("--sem-email", action="store_true")
    args = ap.parse_args()

    if args.rotina == "email":
        ok = email.enviar([email.montar("Teste de e-mail", [Resultado("Teste", "ok", "SMTP configurado corretamente")], [])])
        print(f"E-mail de teste enviado para {', '.join(email.PARA)}" if ok else "E-mail de teste NÃO enviado; veja o erro acima")
        sys.exit(0 if ok else 1)

    hoje = date.fromisoformat(args.data) if args.data else date.today()
    nomes = ["satisfacao", "volumetria", "chamados"] if args.rotina == "todas" else [args.rotina]
    log.info("Início | ambiente=%s | rotinas=%s | saída=%s", AMBIENTE, ",".join(nomes), SAIDA)

    mensagens, erros = [], 0
    for nome in nomes:
        gerais = coletar()
        try:
            titulo, resultados = rodar(nome, args, hoje)
        except Exception as exc:                     # falha antes das entregas (ex.: login no Onvio)
            log.error("%s: %s", nome, exc)
            titulo, resultados = nome, [Resultado(nome, "erro", str(exc))]
            gerais = []
        erros += sum(r.status == "erro" for r in resultados)
        print(f"\n== {titulo}")
        for r in resultados:
            print(f"   {r.status:9} {r.nome}: {r.detalhe}")
        mensagens.append(email.montar(titulo, resultados, [g for g in gerais if not any(g in r.avisos for r in resultados)]))

    if not args.sem_email:
        email.enviar(mensagens)
    log.info("Fim | %d erro(s)", erros)
    sys.exit(1 if erros else 0)


if __name__ == "__main__":
    main()
