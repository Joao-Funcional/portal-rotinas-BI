"""Competência e dias úteis (feriados nacionais + os do config.yaml)."""
from datetime import date, timedelta

from nucleo.config import CONFIG

FIXOS = [(1, 1), (4, 21), (5, 1), (9, 7), (10, 12), (11, 2), (11, 15), (11, 20), (12, 25)]


def pascoa(ano: int) -> date:
    """Domingo de Páscoa (algoritmo de Meeus/Jones/Butcher)."""
    a, b, c = ano % 19, ano // 100, ano % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mes, dia = divmod(h + l - 7 * m + 114, 31)
    return date(ano, mes, dia + 1)


def feriados(ano: int) -> set[date]:
    p = pascoa(ano)
    moveis = {"carnaval": [p - timedelta(days=48), p - timedelta(days=47)],
              "sexta_santa": [p - timedelta(days=2)], "corpus_christi": [p + timedelta(days=60)]}
    cal = CONFIG.get("calendario", {})
    dias = {date(ano, m, d) for m, d in FIXOS}
    for nome in cal.get("feriados_moveis", []):
        dias.update(moveis[nome])
    dias.update(d for d in (date.fromisoformat(str(x)) for x in cal.get("feriados_extras", [])) if d.year == ano)
    return dias


def dia_util(d: date) -> bool:
    return d.weekday() < 5 and d not in feriados(d.year)


def nesimo_dia_util(ano: int, mes: int, n: int) -> date:
    d, contados = date(ano, mes, 1), 0
    while True:
        if dia_util(d):
            contados += 1
            if contados == n:
                return d
        d += timedelta(days=1)


def mes_anterior(hoje: date) -> tuple[int, int]:
    ultimo = hoje.replace(day=1) - timedelta(days=1)
    return ultimo.year, ultimo.month


def competencia(texto: str | None, hoje: date) -> tuple[int, int]:
    """'2026-11' ou '11/2026' -> (2026, 11). Sem texto: mês anterior a hoje."""
    if not texto:
        return mes_anterior(hoje)
    if "/" in texto:
        mes, ano = texto.split("/")
    else:
        ano, mes = texto.split("-")
    return int(ano), int(mes)
