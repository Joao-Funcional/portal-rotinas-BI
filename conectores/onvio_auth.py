r"""
Obtém o token (JWT) do GESTTA por REQUISIÇÃO HTTP, a partir da sessão do Onvio.

Cadeia (a mesma que o navegador faz quando você clica em Menu > Processos):

  1. POST onvio.com.br/api/security/v1/jwt/sessions
        Authorization: UDSLongToken <sessão do Onvio>
     -> {"token": "<JWT do Onvio, RS512>"}

  2. GET  api.gestta.com.br/dominio/auth/redirect?token=<JWT do Onvio>
     -> 302, Location: https://app.gestta.com.br/#/auth/redirect?token=<JWT do Gestta, HS256>

O <JWT do Gestta> é o token que você usa nas chamadas à API do Gestta
(header "Authorization: JWT <token>").

O UDSLongToken vem de um login. Ele fica em cache (onvio_cache.json) e o
navegador (Playwright) só abre quando não há cache ou quando o Onvio recusa a
sessão (401/403). O token do Gestta também fica no cache e é reaproveitado
enquanto valer (claim "exp"), então o login quase nunca acontece.

Quem usa: o gestta.py importa este módulo e chama obter_token_gestta() no início
de cada execução; se a API responder 401 no meio, ele pede outro token. Não há
mais gestta_token.txt nem tarefa separada para o token.

Instalação: o preparar_ambiente.ps1 monta tudo (Python portátil, pacotes e Chromium)
sem instalador e sem administrador. Fora dele, basta:
    pip install requests playwright
    playwright install chromium

Uso manual (diagnóstico):
    python obter_token_gestta.py            # reaproveita o token se ainda valer
    python obter_token_gestta.py --novo     # força gerar um token novo
    python obter_token_gestta.py --validar  # só confere o token em cache (código de saída 0 = válido)
    python obter_token_gestta.py --visivel  # mostra o navegador durante o login (para depurar)
    python obter_token_gestta.py --salvar-em C:\Gestta\gestta_token.txt
                                            # grava o token no arquivo (UTF-8, sem BOM) em vez de imprimir

Só o token vai para a saída padrão (stdout). As mensagens de andamento vão pelo
logging (logger "gestta.token"): dentro do gestta.py elas caem no gestta.log e
no e-mail-resumo; rodando este script sozinho, vão para stderr.
"""
import base64
import json
import logging
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse, parse_qs, urljoin

import requests

# ============================ CONFIGURAÇÃO ============================

# Login do Onvio. A mesma conta (e-mail e senha) envia o e-mail-resumo do gestta.py.
# Vêm das variáveis de ambiente GESTTA_USUARIO e GESTTA_SENHA da conta do Windows
# que roda as tarefas (nada de senha escrita no código).
def variavel_ambiente(nome: str) -> str:
    """Lê a variável do processo; se não houver, do registro do Windows (usuário, depois máquina).
    Programas abertos antes da variável ser criada (VS Code, serviços) não a recebem no ambiente."""
    valor = os.environ.get(nome)
    if valor:
        return valor
    try:
        import winreg
    except ImportError:
        return ""
    locais = (
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    )
    for raiz, caminho in locais:
        try:
            with winreg.OpenKey(raiz, caminho) as chave:
                valor, _ = winreg.QueryValueEx(chave, nome)
                if valor:
                    return os.path.expandvars(str(valor))
        except OSError:
            continue
    return ""


ONVIO_USER = variavel_ambiente("GESTTA_USUARIO")
ONVIO_PASS = variavel_ambiente("GESTTA_SENHA")

URL_SESSIONS = "https://onvio.com.br/api/security/v1/jwt/sessions"
URL_GESTTA_REDIRECT = "https://api.gestta.com.br/dominio/auth/redirect"
URL_DASHBOARD = "https://onvio.com.br/staff/#/dashboard-core-center"

# Os arquivos ficam na pasta deste script, não na pasta de onde o Python foi chamado
# (o Agendador de Tarefas costuma rodar em C:\Windows\System32).
AQUI = Path(__file__).resolve().parent
# Credenciais e sessão ficam em portal\dados (ou em PORTAL_DADOS), fora do código.
DADOS = Path(os.environ.get("PORTAL_DADOS", AQUI.parent / "dados"))
DADOS.mkdir(parents=True, exist_ok=True)
CACHE_FILE = DADOS / "onvio_cache.json"   # UDSLongToken, cookies e token do Gestta. É CREDENCIAL: não versionar/compartilhar.
STATE_FILE = DADOS / "onvio_state.json"   # sessão do navegador. Idem.

# Chromium da instalação portátil (preparar_ambiente.ps1): ...\Gestta\ms-playwright, ao lado da
# pasta dos scripts. Se a pasta não existir (ex.: no seu computador), vale o padrão do Playwright.
PASTA_CHROMIUM = AQUI.parent / "ms-playwright"
if PASTA_CHROMIUM.is_dir():
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(PASTA_CHROMIUM))

# Campo do JSON de /jwt/sessions que traz o token (confirmado no diagnóstico).
CAMPO_JWT: Optional[str] = "token"

# Reaproveita o token do Gestta enquanto faltar mais que a margem abaixo para
# ele expirar (a data vem da claim "exp" do JWT). Se o JWT não tiver "exp",
# ele nunca é reaproveitado.
REUTILIZAR_TOKEN_GESTTA = True
MARGEM_EXPIRACAO_S = 30 * 60

# Antes de reaproveitar um token em cache, confirma no servidor do Gestta
# (1 requisição a /core/company/user/me) que ele não foi invalidado.
VALIDAR_NO_SERVIDOR = True
URL_API_GESTTA = "https://api.gestta.com.br"
URL_GESTTA_ME = f"{URL_API_GESTTA}/core/company/user/me"

# Agendador de Tarefas ("executar estando o usuário conectado ou não") não tem
# área de trabalho: o navegador precisa ser headless. Para ver o login na tela,
# rode manualmente com --visivel.
HEADLESS = True
SLOW_MO = 0           # ms entre ações do navegador (--visivel usa 300)
TIMEOUT_MS = 60_000   # tempo máximo de espera por etapa do navegador

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# ======================================================================

_log = logging.getLogger("gestta.token")


class SessaoExpirada(Exception):
    pass


class JwtNaoEncontrado(Exception):
    pass


class UdsNaoCapturado(Exception):
    pass


class TrocaGesttaFalhou(Exception):
    pass


def log(msg: str) -> None:
    _log.info(msg)


_JWT_EM_TEXTO = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+")


def ocultar_jwt(texto) -> str:
    """Troca qualquer JWT do texto por <jwt>. Mensagens de erro do requests trazem a URL
    completa (e a troca do passo 2 leva o JWT do Onvio na URL): isto evita que ele vá para
    o log ou para o e-mail."""
    return _JWT_EM_TEXTO.sub("<jwt>", str(texto))


# --------------------------- utilitários de JWT -----------------------

def _parece_jwt(valor) -> bool:
    return (
        isinstance(valor, str)
        and valor.startswith("eyJ")
        and valor.count(".") == 2
    )


def _achar_jwt(valor) -> Optional[str]:
    """Procura, em qualquer nível, a primeira string com cara de JWT."""
    if isinstance(valor, str):
        limpo = valor.strip().strip('"')
        return limpo if _parece_jwt(limpo) else None
    if isinstance(valor, dict):
        for v in valor.values():
            achado = _achar_jwt(v)
            if achado:
                return achado
    if isinstance(valor, list):
        for v in valor:
            achado = _achar_jwt(v)
            if achado:
                return achado
    return None


def extrair_jwt(resposta) -> Optional[str]:
    try:
        dados = resposta.json()
    except ValueError:
        dados = resposta.text
    if CAMPO_JWT and isinstance(dados, dict) and CAMPO_JWT in dados:
        achado = _achar_jwt(dados[CAMPO_JWT])
        if achado:
            return achado
    return _achar_jwt(dados)  # plano B: qualquer string com cara de JWT


def descrever_resposta(resposta) -> str:
    """Estrutura da resposta SEM mostrar valores (seguro para colar em chat)."""
    try:
        dados = resposta.json()
    except ValueError:
        return f"texto com {len(resposta.text)} caracteres"
    if isinstance(dados, dict):
        return f"JSON objeto com campos {sorted(dados)}"
    if isinstance(dados, list):
        return f"JSON lista com {len(dados)} itens"
    return f"JSON {type(dados).__name__}"


def validade_do_jwt(token: str) -> Optional[datetime]:
    """Lê só a claim 'exp' do JWT (sem validar assinatura)."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        dados = json.loads(base64.urlsafe_b64decode(payload))
        exp = dados.get("exp")
        return datetime.fromtimestamp(exp) if exp else None
    except Exception:
        return None


def url_sem_valores(url: str) -> str:
    """Host, caminho e NOMES dos parâmetros (sem valores), para logs seguros."""
    p = urlparse(url)
    nomes = set(parse_qs(p.query))
    rota, _, consulta = p.fragment.partition("?")
    nomes |= set(parse_qs(consulta or p.fragment))
    base = f"{p.scheme}://{p.netloc}{p.path}"
    return f"{base} (parâmetros: {sorted(nomes)})" if nomes else base


def token_do_location(location: str) -> Optional[str]:
    """Extrai o token de  https://app.gestta.com.br/#/auth/redirect?token=XXXX"""
    p = urlparse(location)
    _, _, consulta_do_fragmento = p.fragment.partition("?")
    for consulta in (consulta_do_fragmento, p.fragment, p.query):
        valores = parse_qs(consulta).get("token")
        if valores and valores[0]:
            return valores[0]
    return None


# ------------------------------- cache --------------------------------

def ler_cache() -> dict:
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            dados = json.load(f)
        return dados if isinstance(dados, dict) else {}
    except (OSError, ValueError):
        return {}


def salvar_cache(**campos) -> None:
    """Atualiza só os campos informados e mantém o resto."""
    dados = ler_cache()
    dados.update(campos)
    dados["salvo_em"] = datetime.now().isoformat(timespec="seconds")
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(dados, f)


def token_gestta_em_cache(cache: dict) -> Optional[str]:
    if not REUTILIZAR_TOKEN_GESTTA:
        return None
    token = cache.get("gestta_token")
    if not token:
        return None
    validade = validade_do_jwt(token)
    if validade and (validade - datetime.now()).total_seconds() > MARGEM_EXPIRACAO_S:
        log(f"Reutilizando o token do Gestta (expira em {validade:%d/%m/%Y %H:%M:%S}).")
        return token
    return None


# ----------------- passo 1: sessão do Onvio -> JWT do Onvio -----------

def obter_jwt_via_http(uds: str, cookies: Optional[dict] = None) -> str:
    """O mesmo POST que o Onvio faz quando você clica em "Processos"."""
    resp = requests.post(
        URL_SESSIONS,
        headers={
            "Authorization": f"UDSLongToken {uds}",
            "Accept": "*/*",
            "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Origin": "https://onvio.com.br",
            "Referer": "https://onvio.com.br/staff/",
            "User-Agent": USER_AGENT,
        },
        cookies=cookies or {},
        timeout=30,
    )

    if resp.status_code in (401, 403):
        raise SessaoExpirada(f"HTTP {resp.status_code} em /jwt/sessions")
    resp.raise_for_status()

    jwt = extrair_jwt(resp)
    if not jwt:
        log(
            "A resposta não trouxe um JWT reconhecível. "
            f"Status {resp.status_code}, "
            f"content-type {resp.headers.get('content-type')}, "
            f"estrutura: {descrever_resposta(resp)}"
        )
        raise JwtNaoEncontrado("JWT não encontrado na resposta de /jwt/sessions")
    return jwt


# --------------- passo 2: JWT do Onvio -> JWT do Gestta ---------------

def trocar_por_token_gestta(jwt_onvio: str) -> str:
    """O Gestta valida o JWT do Onvio e responde 302 com o token dele no Location."""
    resp = requests.get(
        URL_GESTTA_REDIRECT,
        params={"token": jwt_onvio},
        headers={
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": "https://onvio.com.br/",
            "Upgrade-Insecure-Requests": "1",
            "User-Agent": USER_AGENT,
        },
        allow_redirects=False,  # o token está no cabeçalho Location do 302
        timeout=30,
    )

    location = resp.headers.get("Location")
    if resp.status_code in (301, 302, 303, 307, 308) and location:
        token = token_do_location(urljoin(URL_GESTTA_REDIRECT, location))
        if _parece_jwt(token):
            return token

    log(
        "A troca no Gestta não devolveu o token esperado. "
        f"Status {resp.status_code}; "
        f"location: {url_sem_valores(location) if location else None}"
    )
    raise TrocaGesttaFalhou(f"HTTP {resp.status_code} em {URL_GESTTA_REDIRECT}")


# ----------------------- validação do token do Gestta -----------------

def token_gestta_valido(token: str) -> Optional[bool]:
    """Pergunta ao Gestta se o token ainda vale (mesma chamada que o app faz ao abrir).

    True  -> 200: o servidor aceitou o token.
    False -> 401/403: o servidor recusou (expirado ou invalidado).
    None  -> indeterminado (erro de rede, 5xx, outro status): não dá para afirmar.
    """
    try:
        resp = requests.get(
            URL_GESTTA_ME,
            headers={
                "Authorization": f"JWT {token}",
                "Accept": "application/json, text/plain, */*",
                "Origin": "https://app.gestta.com.br",
                "Referer": "https://app.gestta.com.br/",
                "User-Agent": USER_AGENT,
            },
            timeout=30,
        )
    except requests.RequestException as e:
        log(f"Não consegui validar o token no Gestta ({type(e).__name__}).")
        return None

    if resp.status_code == 200:
        return True
    if resp.status_code in (401, 403):
        return False
    log(f"Validação inconclusiva: o Gestta respondeu HTTP {resp.status_code}.")
    return None


# ------------------- navegador (só para o login) ----------------------

def _fazer_login(page) -> None:
    if not (ONVIO_USER and ONVIO_PASS):
        raise RuntimeError("defina as variáveis de ambiente GESTTA_USUARIO e GESTTA_SENHA")
    log("Fazendo login no Onvio...")
    # A página tem formulários escondidos (troca de senha, login antigo): vale só o campo visível.
    campo_email = page.get_by_role("textbox", name="E-mail").and_(page.locator("input:visible")).first
    campo_senha = page.locator("input[type=password]:visible").first

    # Tela inicial: o botão "Entrar" leva ao formulário. Se o campo de
    # e-mail (ou o de senha) já estiver na tela, esse clique é pulado.
    if not (campo_email.is_visible() or campo_senha.is_visible()):
        page.get_by_role("button", name="Entrar").click()
        campo_email.or_(campo_senha).first.wait_for(state="visible")

    # Quando a Thomson Reuters lembra o e-mail, a tela já abre pedindo só a senha.
    if not campo_senha.is_visible():
        campo_email.fill(ONVIO_USER)
        page.get_by_role("button", name="Entrar").click()

    campo_senha.fill(ONVIO_PASS)
    page.get_by_role("button", name="Entrar").click()


def obter_uds_via_navegador() -> tuple:
    """Faz login e captura o UDSLongToken (e cookies) usados pelo próprio Onvio."""
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

    capturado = {}

    def ao_requisitar(req) -> None:
        if "onvio.com.br" not in req.url:
            return
        auth = req.headers.get("authorization", "")
        if auth.startswith("UDSLongToken "):
            capturado["uds"] = auth.split(" ", 1)[1].strip()

    def esperar_captura(page, tentativas: int) -> None:
        for _ in range(tentativas):
            if "uds" in capturado:
                return
            page.wait_for_timeout(500)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=HEADLESS, slow_mo=SLOW_MO)
        ctx = browser.new_context(
            storage_state=STATE_FILE if os.path.exists(STATE_FILE) else None,
            # o headless se apresenta como "HeadlessChrome"; usamos o mesmo agente das requisições
            user_agent=USER_AGENT if HEADLESS else None,
        )
        ctx.set_default_timeout(TIMEOUT_MS)
        ctx.on("request", ao_requisitar)
        page = ctx.new_page()

        try:
            log("Abrindo o Onvio no navegador...")
            page.goto(URL_DASHBOARD)

            menu = page.get_by_role("link", name="Menu").first
            botao_entrar = page.get_by_role("button", name="Entrar").first
            campo_email = page.get_by_role("textbox", name="E-mail").first

            # Espera aparecer o dashboard (sessão válida) OU a tela de login
            menu.or_(botao_entrar).or_(campo_email).first.wait_for(state="visible")

            if not menu.is_visible():
                _fazer_login(page)
                try:
                    menu.wait_for(state="visible", timeout=20_000)
                except PWTimeout:
                    # Depois do login o Onvio pode cair em outra tela
                    page.goto(URL_DASHBOARD)
                    menu.wait_for(state="visible")

            # O dashboard costuma chamar a API sozinho; damos uns segundos.
            esperar_captura(page, 10)

            # Se ainda não apareceu, provoca a mesma chamada do clique em "Processos"
            if "uds" not in capturado:
                menu.click()
                with page.expect_popup():
                    page.get_by_role("link", name="Processos ").click()
                esperar_captura(page, 40)

            if "uds" not in capturado:
                raise UdsNaoCapturado(
                    "Nenhuma requisição com 'Authorization: UDSLongToken' foi vista."
                )

            cookies = {
                c["name"]: c["value"] for c in ctx.cookies("https://onvio.com.br")
            }
            ctx.storage_state(path=STATE_FILE)
            return capturado["uds"], cookies

        except (PWTimeout, UdsNaoCapturado):
            try:
                page.screenshot(path=str(DADOS / "erro_onvio.png"))
                log(f"Screenshot salvo em {DADOS / 'erro_onvio.png'}")
            except Exception:
                pass
            raise
        finally:
            browser.close()


# ------------------------------- principal ----------------------------

def obter_jwt_onvio() -> str:
    """JWT do Onvio: usa a sessão em cache; se expirou, renova pelo navegador."""
    cache = ler_cache()
    if cache.get("uds"):
        try:
            log("Usando a sessão do Onvio em cache...")
            return obter_jwt_via_http(cache["uds"], cache.get("cookies"))
        except SessaoExpirada:
            log("A sessão do Onvio em cache expirou.")

    # Renova a sessão pelo navegador (no máximo 2 tentativas)
    for _ in (1, 2):
        uds, cookies = obter_uds_via_navegador()
        salvar_cache(uds=uds, cookies=cookies)
        try:
            return obter_jwt_via_http(uds, cookies)
        except SessaoExpirada:
            log("O Onvio recusou a sessão capturada; limpando sessão salva...")
            if os.path.exists(STATE_FILE):
                os.remove(STATE_FILE)

    raise SessaoExpirada("Não foi possível obter uma sessão válida no Onvio.")


def obter_token_gestta(forcar_novo: bool = False) -> str:
    """Devolve um token do Gestta válido: o do cache enquanto valer, senão um novo."""
    if not forcar_novo:
        reaproveitado = token_gestta_em_cache(ler_cache())
        if reaproveitado:
            if not VALIDAR_NO_SERVIDOR:
                return reaproveitado
            if token_gestta_valido(reaproveitado) is not False:
                return reaproveitado
            log("O Gestta recusou o token em cache; gerando um novo...")

    log("Gerando um novo token do Gestta...")
    jwt_onvio = obter_jwt_onvio()
    token = trocar_por_token_gestta(jwt_onvio)
    salvar_cache(gestta_token=token)

    validade = validade_do_jwt(token)
    if validade:
        log(f"Token do Gestta expira em: {validade:%d/%m/%Y %H:%M:%S}")
    else:
        log("O token do Gestta não informa data de expiração (claim 'exp').")
    return token


def requisicao_gestta(metodo: str, caminho_ou_url: str, **kwargs) -> requests.Response:
    """Chama a API do Gestta com o token; se vier 401, renova o token e tenta 1 vez.

    Aceita os mesmos argumentos do requests (json=, params=, headers=, timeout=...).
    O caminho pode ser relativo ("/core/dashboard/task/all") ou a URL completa.
    Só o 401 renova o token: um 403 costuma ser falta de permissão, não token ruim.
    """
    if caminho_ou_url.startswith("http"):
        url = caminho_ou_url
    else:
        url = f"{URL_API_GESTTA}/{caminho_ou_url.lstrip('/')}"
    extras = dict(kwargs.pop("headers", None) or {})
    kwargs.setdefault("timeout", 60)

    resp = None
    for tentativa in (1, 2):
        token = obter_token_gestta(forcar_novo=(tentativa == 2))
        resp = requests.request(
            metodo,
            url,
            headers={**extras, "Authorization": f"JWT {token}"},
            **kwargs,
        )
        if resp.status_code != 401:
            return resp
        if tentativa == 1:
            log("A API do Gestta respondeu 401; renovando o token e tentando de novo...")
    return resp


def gravar_token(token: str, caminho) -> None:
    """Grava o token em UTF-8 SEM BOM e de forma atômica (arquivo temporário + os.replace),
    para quem lê o arquivo nunca pegar um token pela metade.

    Prefira isto a "python ... > arquivo.txt": no PowerShell 5 o ">" grava em UTF-16 com BOM.
    """
    destino = Path(caminho)
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_name(destino.name + ".tmp")
    tmp.write_text(token, encoding="utf-8")
    os.replace(tmp, destino)


def valor_do_argumento(nome: str) -> Optional[str]:
    if nome in sys.argv:
        i = sys.argv.index(nome)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return None


def validar_token_em_cache() -> bool:
    """Confere o token salvo em cache (data de expiração + resposta do servidor)."""
    token = ler_cache().get("gestta_token")
    if not token:
        log("Não há token do Gestta em cache.")
        return False

    validade = validade_do_jwt(token)
    if validade:
        restante = validade - datetime.now()
        if restante.total_seconds() <= 0:
            log(f"Token expirado em {validade:%d/%m/%Y %H:%M:%S}.")
            return False
        log(f"Expira em {validade:%d/%m/%Y %H:%M:%S} (faltam {int(restante.total_seconds() // 60)} min).")
    else:
        log("O token não informa data de expiração; vale só a resposta do servidor.")

    resultado = token_gestta_valido(token)
    if resultado is True:
        log("O Gestta aceitou o token: VÁLIDO.")
    elif resultado is False:
        log("O Gestta recusou o token: INVÁLIDO.")
    return resultado is True


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    if "--visivel" in sys.argv:
        HEADLESS, SLOW_MO = False, 300
    try:
        if "--validar" in sys.argv:
            sys.exit(0 if validar_token_em_cache() else 1)
        destino = valor_do_argumento("--salvar-em")
        if "--salvar-em" in sys.argv and not destino:
            log("Informe o caminho do arquivo depois de --salvar-em.")
            sys.exit(2)
        token = obter_token_gestta(forcar_novo="--novo" in sys.argv)
        if destino:
            gravar_token(token, destino)
            log(f"Token gravado em {destino}")
        else:
            print(token)
    except SystemExit:
        raise
    except Exception as e:
        log(f"Falha ao obter o token: {type(e).__name__}: {ocultar_jwt(e)}")
        sys.exit(1)