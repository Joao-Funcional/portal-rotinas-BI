r"""
Captura de rede para descobrir endpoints do Onvio (Portal do Cliente) e do Gestta.

Abre o Chromium VISÍVEL, já logado (mesma sessão do conectores\onvio_auth.py), e grava
toda requisição xhr/fetch/document que você provocar navegando no site. Você conduz
a navegação; o script só observa.

Enquanto navega, digite no console um rótulo e Enter para marcar o trecho no arquivo,
por exemplo:  satisfacao geral   |   chamados geral pagina 2   |   gestta competencia
Digite  fim  (ou feche o navegador) para encerrar.

Tokens JWT, valores longos sem espaço (ids, hashes) e senhas são mascarados.
Textos curtos (situações, nomes de campos, datas) aparecem, pois são o que interessa
para montar as rotinas. O arquivo fica só nesta máquina (portal\descoberta).
Arquivos baixados durante a captura são salvos em portal\descoberta\downloads.

Uso (na pasta portal):
    python ferramentas\captura_rede.py
"""
import base64
import json
import queue
import re
import sys
import threading
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse, parse_qsl, urljoin

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from conectores.onvio_auth import (  # noqa: E402
    URL_DASHBOARD,
    STATE_FILE,
    TIMEOUT_MS,
    _fazer_login,
    _parece_jwt,
)

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PASTA = Path(__file__).resolve().parent.parent / "descoberta"
SAIDA = PASTA / f"captura_{datetime.now():%Y%m%d_%H%M}.txt"
DOWNLOADS = PASTA / "downloads"

TIPOS_INTERESSE = ("document", "xhr", "fetch")
HOSTS_RUIDO = (
    "google", "gstatic", "doubleclick", "pendo", "newrelic", "nr-data", "launchdarkly",
    "walkme", "segment", "hotjar", "clarity", "appdynamics", "eum-", "qualtrics",
    "fullstory", "sentry", "datadog", "optimizely", "cookielaw", "onetrust",
)
HEADERS_RUIDO = {
    "user-agent", "accept-encoding", "accept-language", "cache-control",
    "pragma", "priority", "connection", "host", "content-length", "cookie", "referer",
}
CHAVES_SECRETAS = re.compile(r"pass|senha|secret|token|auth|cookie|session", re.I)
LIMITE_CORPO = 4000

linhas = []
estado = {"ligado": False}
downloads_pendentes = []


# ------------------------------ máscaras ------------------------------

def _alg_do_jwt(valor: str) -> str:
    try:
        cab = valor.split(".")[0]
        cab += "=" * (-len(cab) % 4)
        return json.loads(base64.urlsafe_b64decode(cab)).get("alg", "?")
    except Exception:
        return "?"


def mascarar(valor) -> str:
    v = str(valor)
    if _parece_jwt(v):
        return f"<JWT alg={_alg_do_jwt(v)} len={len(v)}>"
    if len(v) > 24 and " " not in v and not re.fullmatch(r"[\d\-:T.+Z/]+", v):
        return f"<{len(v)} chars>"
    return v if len(v) <= 60 else v[:60] + "…"


def _mascarar_consulta(consulta: str) -> str:
    pares = parse_qsl(consulta, keep_blank_values=True)
    return "&".join(
        f"{k}=<oculto>" if CHAVES_SECRETAS.search(k) else f"{k}={mascarar(v)}" for k, v in pares
    )


def mascarar_url(url: str) -> str:
    p = urlparse(url)
    caminho = "/".join(mascarar(s) if len(s) > 24 else s for s in p.path.split("/"))
    saida = f"{p.scheme}://{p.netloc}{caminho}"
    if p.query:
        saida += "?" + _mascarar_consulta(p.query)
    if p.fragment:
        rota, _, consulta = p.fragment.partition("?")
        saida += "#" + "/".join(mascarar(s) if len(s) > 24 else s for s in rota.split("/"))
        if consulta:
            saida += "?" + _mascarar_consulta(consulta)
    return saida


def mascarar_json(obj, nivel: int = 0):
    if nivel > 6:
        return "..."
    if isinstance(obj, dict):
        return {
            k: ("<oculto>" if CHAVES_SECRETAS.search(k) and isinstance(v, str) else mascarar_json(v, nivel + 1))
            for k, v in list(obj.items())[:60]
        }
    if isinstance(obj, list):
        itens = [mascarar_json(v, nivel + 1) for v in obj[:2]]
        return itens + ([f"... (+{len(obj) - 2} itens)"] if len(obj) > 2 else [])
    if isinstance(obj, str):
        return mascarar(obj)
    return obj


def mascarar_corpo(texto: str) -> str:
    try:
        return json.dumps(mascarar_json(json.loads(texto)), ensure_ascii=False)
    except ValueError:
        pass
    if "=" in texto and "&" in texto:
        return _mascarar_consulta(texto)
    return f"<{len(texto)} chars>"


# ------------------------------ registro ------------------------------

def registrar(texto: str) -> None:
    linhas.append(texto)
    print(texto)


def interessa(req) -> bool:
    host = urlparse(req.url).netloc
    return (
        estado["ligado"]
        and req.resource_type in TIPOS_INTERESSE
        and not any(r in host for r in HOSTS_RUIDO)
    )


def ao_requisitar(req) -> None:
    if not interessa(req):
        return
    registrar(f"→ {req.method} [{req.resource_type}] {mascarar_url(req.url)}")
    try:
        cab = {h: v for h, v in req.headers.items() if h not in HEADERS_RUIDO and not h.startswith("sec-")}
        auth = cab.pop("authorization", None)
        if auth:
            registrar(f"    authorization: {auth.split(' ', 1)[0]} <...>")
        if cab:
            registrar(f"    headers: { {h: mascarar(v) for h, v in cab.items()} }")
        corpo = req.post_data
        if corpo:
            registrar(f"    corpo: {mascarar_corpo(corpo)[:LIMITE_CORPO]}")
    except Exception:
        pass


def ao_responder(resp) -> None:
    req = resp.request
    if not interessa(req):
        return
    try:
        tipo = resp.headers.get("content-type", "")
        registrar(f"← {resp.status} {mascarar_url(resp.url)}  [{tipo.split(';')[0]}]")
        loc = resp.headers.get("location")
        if loc:
            registrar(f"    location: {mascarar_url(urljoin(resp.url, loc))}")
        disp = resp.headers.get("content-disposition")
        if disp:
            registrar(f"    content-disposition: {disp}")
        extras = {h: v for h, v in resp.headers.items() if h.startswith("x-") and "total" in h.lower()}
        if extras:
            registrar(f"    {extras}")
        if req.resource_type in ("xhr", "fetch") and "json" in tipo:
            registrar(f"    corpo: {mascarar_corpo(resp.text())[:LIMITE_CORPO]}")
    except Exception:
        pass


def ao_baixar(download) -> None:
    downloads_pendentes.append(download)


def ao_nova_pagina(pg) -> None:
    if estado["ligado"]:
        registrar("◆ nova aba aberta")
    pg.on("download", ao_baixar)

    def ao_navegar(frame) -> None:
        if estado["ligado"] and frame == pg.main_frame:
            registrar(f"◆ navegou: {mascarar_url(frame.url)}")

    pg.on("framenavigated", ao_navegar)


def salvar_downloads() -> None:
    while downloads_pendentes:
        d = downloads_pendentes.pop(0)
        DOWNLOADS.mkdir(parents=True, exist_ok=True)
        destino = DOWNLOADS / f"{datetime.now():%H%M%S}_{d.suggested_filename}"
        try:
            d.save_as(destino)
            registrar(f"⬇ download: {d.suggested_filename} ({destino.stat().st_size} bytes) de {mascarar_url(d.url)}")
        except Exception as e:
            registrar(f"⬇ download falhou: {d.suggested_filename}: {e}")


def ler_console(fila: "queue.Queue[str]") -> None:
    for linha in sys.stdin:
        fila.put(linha.strip())
    fila.put("fim")


# ------------------------------- principal ----------------------------

def main() -> None:
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout, Error as PWError

    PASTA.mkdir(parents=True, exist_ok=True)
    fila: "queue.Queue[str]" = queue.Queue()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        ctx = browser.new_context(
            storage_state=STATE_FILE if STATE_FILE.exists() else None,
            accept_downloads=True,
        )
        ctx.set_default_timeout(TIMEOUT_MS)
        ctx.on("request", ao_requisitar)
        ctx.on("response", ao_responder)
        ctx.on("page", ao_nova_pagina)
        page = ctx.new_page()

        try:
            page.goto(URL_DASHBOARD)
            menu = page.get_by_role("link", name="Menu").first
            botao = page.get_by_role("button", name="Entrar").first
            email = page.get_by_role("textbox", name="E-mail").first
            menu.or_(botao).or_(email).first.wait_for(state="visible")
            if not menu.is_visible():
                _fazer_login(page)
                try:
                    menu.wait_for(state="visible", timeout=20_000)
                except PWTimeout:
                    page.goto(URL_DASHBOARD)
                    menu.wait_for(state="visible")
            ctx.storage_state(path=STATE_FILE)

            estado["ligado"] = True
            print("\n>>> Navegador pronto. Navegue no site; digite um rótulo + Enter para marcar, 'fim' para encerrar.\n")
            threading.Thread(target=ler_console, args=(fila,), daemon=True).start()

            while True:
                abertas = [pg for pg in ctx.pages if not pg.is_closed()]
                if not abertas:
                    registrar("=== navegador fechado ===")
                    break
                try:
                    abertas[-1].wait_for_timeout(500)
                except PWError:
                    continue
                salvar_downloads()
                encerrar = False
                while not fila.empty():
                    rotulo = fila.get()
                    if rotulo.lower() == "fim":
                        encerrar = True
                    elif rotulo:
                        registrar(f"\n########## {rotulo} ##########")
                if encerrar:
                    break
            salvar_downloads()
            ctx.storage_state(path=STATE_FILE)
        finally:
            try:
                browser.close()
            except Exception:
                pass
            SAIDA.write_text("\n".join(linhas), encoding="utf-8")
            print(f"\nSaída gravada em {SAIDA}", file=sys.stderr)


if __name__ == "__main__":
    main()
