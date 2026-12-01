r"""
Explorador passo a passo do Onvio (uso no desenvolvimento).

Mantém um Chromium headless aberto em segundo plano (porta CDP 9333) para que cada
passo continue de onde o anterior parou. Cada passo grava as requisições de rede
(mascaradas, mesmas regras do captura_rede.py) em descoberta\explorar_log.txt,
tira uma captura de tela e lista os elementos clicáveis visíveis.

    python ferramentas\explorar.py iniciar            # abre o navegador e faz login
    python ferramentas\explorar.py rodar passo.py     # executa o código do arquivo com page/ctx
    python ferramentas\explorar.py parar
"""
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from conectores.onvio_auth import URL_DASHBOARD, STATE_FILE, DADOS, _fazer_login  # noqa: E402
from ferramentas import captura_rede as cap  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
cap.registrar = cap.linhas.append  # a rede vai só para o log, não para o console

PORTA = 9333
PERFIL = DADOS / "chrome_explorar"
PID_FILE = DADOS / "explorar.pid"
PASTA = cap.PASTA
LOG = PASTA / "explorar_log.txt"
TELA = PASTA / "tela.png"

SELETOR = "a, button, [role=button], [role=tab], [role=menuitem], [role=link], [role=option], select, input, label, li"
JS_ELEMENTOS = r"""
(els) => {
  const out = [];
  for (const el of els) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0 || r.bottom < 0 || r.top > 1000) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none') continue;
    let t = (el.innerText || el.value || el.getAttribute('aria-label') || el.title || el.placeholder || '').trim().replace(/\s+/g, ' ');
    if (!t && el.tagName !== 'INPUT') continue;
    if (el.tagName === 'LI' && el.querySelector('a, button')) continue;
    out.push(`${el.tagName.toLowerCase()}${el.type ? '['+el.type+']' : ''} "${t.slice(0, 70)}" @${Math.round(r.x)},${Math.round(r.y)}`);
  }
  return out.slice(0, 200);
}
"""


def iniciar() -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        exe = p.chromium.executable_path
    PERFIL.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [exe, f"--remote-debugging-port={PORTA}", f"--user-data-dir={PERFIL}", "--headless=new",
         "--window-size=1600,1000", "--no-first-run", "--no-default-browser-check", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    PID_FILE.write_text(str(proc.pid))
    time.sleep(3)

    def passo(page, ctx):
        if STATE_FILE.exists():
            ctx.add_cookies(json.loads(STATE_FILE.read_text(encoding="utf-8")).get("cookies", []))
        page.goto(URL_DASHBOARD)
        menu = page.get_by_role("link", name="Menu").first
        botao = page.get_by_role("button", name="Entrar").first
        email = page.get_by_role("textbox", name="E-mail").first
        menu.or_(botao).or_(email).first.wait_for(state="visible")
        if not menu.is_visible():
            _fazer_login(page)
            menu.wait_for(state="visible")
        page.wait_for_timeout(2000)

    executar(passo, "iniciar")


def executar(funcao, rotulo: str) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{PORTA}")
        ctx = browser.contexts[0]
        ctx.set_default_timeout(30_000)
        page = [pg for pg in ctx.pages if not pg.is_closed()][-1]
        cap.linhas.clear()
        cap.estado["ligado"] = True
        ctx.on("request", cap.ao_requisitar)
        ctx.on("response", cap.ao_responder)
        ctx.on("page", cap.ao_nova_pagina)
        for pg in ctx.pages:
            pg.on("download", cap.ao_baixar)
        erro = None
        try:
            funcao(page, ctx)
        except Exception as e:  # o passo pode falhar; ainda queremos tela e log
            erro = e
        page = [pg for pg in ctx.pages if not pg.is_closed()][-1]
        try:
            page.wait_for_timeout(1500)
            cap.salvar_downloads()
            page.screenshot(path=str(TELA))
            elementos = page.locator(SELETOR).evaluate_all(JS_ELEMENTOS)
        except Exception as e:
            elementos = [f"(falha ao listar: {e})"]
        ctx.storage_state(path=STATE_FILE)
        PASTA.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"\n\n########## {datetime.now():%H:%M:%S} {rotulo} ##########\n")
            f.write("\n".join(cap.linhas))
        print(f"URL: {cap.mascarar_url(page.url)}   abas: {len(ctx.pages)}")
        if erro:
            print(f"ERRO no passo: {type(erro).__name__}: {str(erro)[:500]}")
        print(f"requisições registradas: {sum(1 for l in cap.linhas if l.startswith('→'))} (log: {LOG})")
        print("--- elementos visíveis ---")
        print("\n".join(elementos))
        browser.close()  # só desconecta; o Chromium continua aberto


def rodar(arquivo: str) -> None:
    codigo = Path(arquivo).read_text(encoding="utf-8")

    def passo(page, ctx):
        exec(compile(codigo, arquivo, "exec"), {"page": page, "ctx": ctx, "cap": cap})

    executar(passo, Path(arquivo).stem)


def parar() -> None:
    if PID_FILE.exists():
        subprocess.run(["taskkill", "/PID", PID_FILE.read_text().strip(), "/T", "/F"], capture_output=True)
        PID_FILE.unlink()


if __name__ == "__main__":
    acao = sys.argv[1]
    if acao == "iniciar":
        iniciar()
    elif acao == "rodar":
        rodar(sys.argv[2])
    elif acao == "parar":
        parar()
