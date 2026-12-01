"""Cliente da API do Gestta (mesma lógica de gestta\\gestta.py: token do cache, renovação em 401)."""
import time

import requests

from conectores.onvio_auth import obter_token_gestta, ocultar_jwt
from nucleo.registro import log

BASE_URL = "https://api.gestta.com.br"
TENTATIVAS, ESPERAS = 3, (30, 120)


class TokenInvalido(Exception):
    pass


class Gestta:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({"Accept": "application/json, text/plain, */*",
                               "Origin": "https://app.gestta.com.br", "Referer": "https://app.gestta.com.br/"})
        self._autenticar()

    def _autenticar(self, forcar_novo: bool = False) -> None:
        try:
            token = obter_token_gestta(forcar_novo=forcar_novo)
        except Exception as exc:
            raise TokenInvalido(f"não foi possível obter o token ({type(exc).__name__}: {ocultar_jwt(exc)})") from exc
        self.s.headers["Authorization"] = f"JWT {token}"

    def _chamar(self, metodo: str, caminho: str, **kw) -> requests.Response:
        for tentativa in (1, 2):
            r = self.s.request(metodo, BASE_URL + caminho, timeout=300, **kw)
            if r.status_code == 401 and tentativa == 1:
                log.info("A API do Gestta recusou o token (HTTP 401); gerando outro e repetindo.")
                self._autenticar(forcar_novo=True)
                continue
            if r.status_code in (401, 403):
                raise TokenInvalido(f"token recusado pela API (HTTP {r.status_code})")
            r.raise_for_status()
            return r

    def chamar(self, metodo: str, caminho: str, **kw) -> requests.Response:
        for i in range(TENTATIVAS):
            try:
                return self._chamar(metodo, caminho, **kw)
            except TokenInvalido:
                raise
            except Exception as exc:
                if i == TENTATIVAS - 1:
                    raise
                log.warning("Tentativa %d de %d falhou (%s); nova tentativa em %ss", i + 1, TENTATIVAS, exc, ESPERAS[i])
                time.sleep(ESPERAS[i])


def lista(dados) -> list[dict]:
    if isinstance(dados, dict):
        for chave in ("data", "items", "docs", "results", "content"):
            if isinstance(dados.get(chave), list):
                return dados[chave]
        return next((v for v in dados.values() if isinstance(v, list)), [])
    return dados
