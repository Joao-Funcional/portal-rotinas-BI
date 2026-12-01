"""Cliente HTTP do Portal do Cliente do Onvio (Authorization: UDSLongToken + cookies da sessão).

A sessão vem do onvio_auth (cache; login pelo navegador só quando expira). Se a API responder 401,
a sessão é renovada e a chamada repetida uma vez.
"""
import time

import requests

from conectores import onvio_auth as auth
from nucleo.registro import log

API = "https://onvio.com.br/api/"
TENTATIVAS, ESPERAS = 3, (30, 120)


class SessaoOnvioInvalida(Exception):
    pass


class PortalOnvio:
    def __init__(self):
        self.s = requests.Session()
        self._autenticar()

    def _autenticar(self, renovar: bool = False) -> None:
        if renovar:
            auth.salvar_cache(uds=None, gestta_token=None)    # obriga um login novo
        try:
            auth.obter_jwt_onvio()                            # confirma (ou renova) a sessão do cache
        except Exception as exc:
            raise SessaoOnvioInvalida(f"não foi possível obter a sessão do Onvio ({type(exc).__name__}: "
                                      f"{auth.ocultar_jwt(exc)})") from exc
        cache = auth.ler_cache()
        self.s.headers.clear()
        self.s.headers.update({"Authorization": f"UDSLongToken {cache['uds']}",
                               "Accept": "application/json, text/plain, */*", "User-Agent": auth.USER_AGENT,
                               "Referer": "https://onvio.com.br/br-portal-do-cliente/"})
        self.s.cookies.clear()
        for nome, valor in (cache.get("cookies") or {}).items():
            self.s.cookies.set(nome, valor, domain="onvio.com.br")

    def get(self, caminho: str, **kw) -> requests.Response:
        """GET com renovação da sessão em 401 e até 3 tentativas em falhas de rede/5xx.
        Devolve a resposta mesmo com 4xx (quem chama decide, ex.: EmptyReport = 400)."""
        url = caminho if caminho.startswith("http") else API + caminho
        kw.setdefault("timeout", 300)
        for i in range(TENTATIVAS):
            try:
                r = self.s.get(url, **kw)
                if r.status_code == 401:
                    log.info("O Onvio recusou a sessão (HTTP 401); renovando e repetindo.")
                    self._autenticar(renovar=True)
                    r = self.s.get(url, **kw)
                    if r.status_code == 401:
                        raise SessaoOnvioInvalida("o Onvio recusou também a sessão nova (HTTP 401)")
                if r.status_code < 500:
                    return r
                erro = f"HTTP {r.status_code}"
            except SessaoOnvioInvalida:
                raise
            except requests.RequestException as exc:
                erro = type(exc).__name__
            if i == TENTATIVAS - 1:
                raise RuntimeError(f"falha ao chamar {url.split('?')[0]}: {erro}")
            log.warning("Tentativa %d de %d falhou (%s); nova tentativa em %ss", i + 1, TENTATIVAS, erro, ESPERAS[i])
            time.sleep(ESPERAS[i])
