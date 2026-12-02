"""Histórico das execuções (pastas.dados/portal.db), gravado pelo executar.py e lido pelo portal.

execucoes: uma linha por execução (rotina, origem, início, fim, status, pid).
entregas:  o que cada execução entregou, na mesma forma dos e-mails (título, arquivo, status, detalhe, link, avisos).
Status da execução: executando | ok | atencao | erro | nada (agendada, mas não havia o que fazer).
"""
import ctypes
import json
import os
import sqlite3
from datetime import datetime

from nucleo.config import DADOS, Resultado

BANCO = DADOS / "portal.db"
ROTULOS = {"ok": "ok", "sem_dados": "sem dados", "pulado": "não executado", "erro": "erro"}   # como no e-mail
FORMATO = "%Y-%m-%d %H:%M:%S"


class JaEmExecucao(Exception):
    pass


def conectar() -> sqlite3.Connection:
    c = sqlite3.connect(BANCO, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript("""
        CREATE TABLE IF NOT EXISTS execucoes (
            id INTEGER PRIMARY KEY, rotina TEXT, argumentos TEXT, origem TEXT,
            inicio TEXT, fim TEXT, status TEXT, pid INTEGER, resumo TEXT);
        CREATE INDEX IF NOT EXISTS execucoes_rotina ON execucoes (rotina, id);
        CREATE TABLE IF NOT EXISTS entregas (
            execucao INTEGER, ordem INTEGER, titulo TEXT, nome TEXT, status TEXT,
            detalhe TEXT, caminho TEXT, avisos TEXT);
        CREATE INDEX IF NOT EXISTS entregas_execucao ON entregas (execucao);
    """)
    return c


def processo_ativo(pid: int | None) -> bool:
    """O processo ainda existe? (sem os.kill, que no Windows encerra o processo)."""
    if not pid:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        codigo = ctypes.c_ulong()
        return bool(k.GetExitCodeProcess(h, ctypes.byref(codigo))) and codigo.value == 259   # STILL_ACTIVE
    finally:
        k.CloseHandle(h)


def em_execucao(c: sqlite3.Connection, rotina: str) -> sqlite3.Row | None:
    for r in c.execute("SELECT * FROM execucoes WHERE rotina = ? AND status = 'executando' ORDER BY id DESC", (rotina,)):
        if processo_ativo(r["pid"]):
            return r
    return None


def iniciar(rotina: str, argumentos: str, origem: str) -> int:
    """Registra o início; recusa se a mesma rotina já estiver rodando (ex.: Agendador e portal ao mesmo tempo)."""
    with conectar() as c:
        atual = em_execucao(c, rotina)
        if atual:
            raise JaEmExecucao(f"{rotina} já está em execução (nº {atual['id']}, desde {atual['inicio']})")
        cur = c.execute("INSERT INTO execucoes (rotina, argumentos, origem, inicio, status, pid) "
                        "VALUES (?, ?, ?, ?, 'executando', ?)",
                        (rotina, argumentos, origem, datetime.now().strftime(FORMATO), os.getpid()))
        return cur.lastrowid


def finalizar(execucao: int, blocos: list[tuple[str, list[Resultado], list[str]]]) -> str:
    """Grava as entregas e o status final. blocos: (título, resultados, avisos gerais), um por e-mail."""
    linhas, ordem = [], 0
    for titulo, resultados, gerais in blocos:
        for r in resultados:
            linhas.append((execucao, ordem, titulo, r.nome, r.status, r.detalhe, r.caminho, json.dumps(list(r.avisos))))
            ordem += 1
        for a in gerais:
            linhas.append((execucao, ordem, titulo, "Aviso", "aviso", a, None, "[]"))
            ordem += 1
    todos = [r for _, rs, _ in blocos for r in rs]
    if not blocos:
        status = "nada"
    elif any(r.status == "erro" for r in todos):
        status = "erro"
    elif any(r.avisos or r.status != "ok" for r in todos) or any(g for _, _, g in blocos):
        status = "atencao"
    else:
        status = "ok"
    contagem = {s: sum(r.status == s for r in todos) for s in ROTULOS}
    resumo = " · ".join(f"{n} {ROTULOS[s]}" for s, n in contagem.items() if n) or "nada a fazer"
    with conectar() as c:
        c.executemany("INSERT INTO entregas VALUES (?, ?, ?, ?, ?, ?, ?, ?)", linhas)
        c.execute("UPDATE execucoes SET fim = ?, status = ?, resumo = ? WHERE id = ?",
                  (datetime.now().strftime(FORMATO), status, resumo, execucao))
    return status
