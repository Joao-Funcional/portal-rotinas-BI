"""Envio ao SharePoint pelo Microsoft Graph (app "Portal Rotinas BI", Sites.Selected com escrita no site).

Credenciais: GRAPH_TENANT_ID, GRAPH_CLIENT_ID e GRAPH_CLIENT_SECRET.
Confirmação: depois do envio, lê o item no SharePoint e compara tamanho e quickXorHash com o arquivo local.
"""
import base64
import io
import json
import time
import zipfile
from urllib.parse import quote

import numpy as np
import requests
from openpyxl import load_workbook

from conectores.onvio_auth import variavel_ambiente
from nucleo.registro import log

G = "https://graph.microsoft.com/v1.0"
ESPERA_BLOQUEIO = 15                        # minutos esperando um arquivo aberto por alguém ser liberado
LIMITE_PUT = 4 * 1024 * 1024                # acima disso, sessão de upload
PEDACO = 10 * 320 * 1024                    # múltiplo de 320 KiB, como o Graph exige


class FalhaNoSharePoint(Exception):
    pass


def quick_xor_hash(dados: bytes) -> str:
    """quickXorHash do OneDrive/SharePoint: cada byte i entra no bit (11*i) mod 160 de um registro circular
    de 160 bits; ao fim, o tamanho (int64 little-endian) é combinado nos últimos 8 bytes."""
    arr = np.frombuffer(dados, dtype=np.uint8)
    h = 0
    for k in range(min(160, len(arr))):       # bytes com o mesmo k (mod 160) caem na mesma posição
        b = int(np.bitwise_xor.reduce(arr[k::160]))
        pos = (11 * k) % 160
        v = b << pos
        h ^= (v & ((1 << 160) - 1)) | (v >> 160)
    saida = bytearray(h.to_bytes(20, "little"))
    for i, b in enumerate(len(dados).to_bytes(8, "little")):
        saida[12 + i] ^= b
    return base64.b64encode(bytes(saida)).decode()


def _sem_metadados(conteudo: bytes) -> dict | None:
    """Partes de um arquivo Office com o conteúdo (planilhas, textos, estilos), sem as que o SharePoint
    reescreve ao gravar: propriedades da biblioteca (customXml, docProps), [trash] e relacionamentos (.rels)."""
    try:
        with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
            return {n: z.read(n) for n in z.namelist()
                    if not n.startswith(("docProps/", "customXml/", "[trash]/")) and not n.endswith((".rels", "/"))
                    and n != "[Content_Types].xml"}         # "/": entradas de pasta, que o SharePoint descarta
    except zipfile.BadZipFile:
        return None


def _valores(conteudo: bytes) -> list | None:
    """Abas e valores de todas as células de uma planilha (None se não for xlsx)."""
    try:
        wb = load_workbook(io.BytesIO(conteudo), read_only=True)
    except Exception:
        return None
    try:
        return [(ws.title, list(ws.iter_rows(values_only=True))) for ws in wb.worksheets]
    finally:
        wb.close()


class SharePoint:
    def __init__(self, site: str, biblioteca: str, raiz: str):
        self.raiz = raiz.strip("/")
        self.s = requests.Session()
        self._token_ate = 0.0
        self._autenticar()
        site_id = self._get(f"{G}/sites/{site}").json()["id"]
        drives = self._get(f"{G}/sites/{site_id}/drives").json()["value"]
        drive = next((d for d in drives if d["name"] == biblioteca), None)
        if not drive:
            raise FalhaNoSharePoint(f"biblioteca '{biblioteca}' não encontrada no site {site}")
        self.drive = f"{G}/drives/{drive['id']}"

    def _autenticar(self) -> None:
        tenant, cliente, segredo = (variavel_ambiente(n) for n in
                                    ("GRAPH_TENANT_ID", "GRAPH_CLIENT_ID", "GRAPH_CLIENT_SECRET"))
        if not (tenant and cliente and segredo):
            raise FalhaNoSharePoint("defina GRAPH_TENANT_ID, GRAPH_CLIENT_ID e GRAPH_CLIENT_SECRET")
        r = requests.post(f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token", timeout=60, data={
            "grant_type": "client_credentials", "client_id": cliente, "client_secret": segredo,
            "scope": "https://graph.microsoft.com/.default"})
        if not r.ok:
            raise FalhaNoSharePoint(f"token do Graph recusado: {r.json().get('error_description', r.text)[:300]}")
        j = r.json()
        self.s.headers["Authorization"] = f"Bearer {j['access_token']}"
        self._token_ate = time.time() + int(j.get("expires_in", 3600)) - 300

    def _pedir(self, metodo: str, url: str, **kw) -> requests.Response:
        if time.time() > self._token_ate:
            self._autenticar()
        for i in range(3):
            r = self.s.request(metodo, url, timeout=300, **kw)
            if r.status_code not in (429, 500, 502, 503, 504):
                return r
            time.sleep(int(r.headers.get("Retry-After", 10 * (i + 1))))
        return r

    def _get(self, url: str) -> requests.Response:
        r = self._pedir("GET", url)
        if not r.ok:
            raise FalhaNoSharePoint(f"HTTP {r.status_code} em {url.split('?')[0]}: {r.text[:300]}"
                                    + (f"\nToken: {self._quem()}" if r.status_code == 403 else ""))
        return r

    def _quem(self) -> str:
        """App, locatário e permissões do token atual (nenhum segredo), para diagnosticar acesso negado."""
        try:
            corpo = self.s.headers["Authorization"].split()[1].split(".")[1]
            c = json.loads(base64.urlsafe_b64decode(corpo + "=" * (-len(corpo) % 4)))
            return (f"app={c.get('app_displayname')} appid=...{str(c.get('appid'))[-4:]} "
                    f"tenant=...{str(c.get('tid'))[-4:]} roles={c.get('roles')}")
        except Exception as e:
            return f"não foi possível ler ({e})"

    def _caminho(self, relativo: str) -> str:
        return quote(f"{self.raiz}/{relativo.strip('/')}")

    def enviar(self, conteudo: bytes, relativo: str) -> dict:
        """Envia (substituindo) e confirma. Devolve o item do SharePoint (webUrl, size...).
        Arquivo aberto por alguém (HTTP 423, ex.: no Excel): espera ser liberado, por até ESPERA_BLOQUEIO minutos."""
        for minuto in range(ESPERA_BLOQUEIO + 1):
            r = self._subir(conteudo, self._caminho(relativo))
            if r is None:
                return self.confirmar(conteudo, relativo)
            if r.status_code != 423:
                raise FalhaNoSharePoint(f"envio recusado (HTTP {r.status_code}): {r.text[:300]}")
            if minuto == 0:
                log.warning("%s está aberto no SharePoint (bloqueado); aguardando a liberação.", relativo)
            if minuto < ESPERA_BLOQUEIO:
                time.sleep(60)
        raise FalhaNoSharePoint(f"o arquivo ficou bloqueado no SharePoint por mais de {ESPERA_BLOQUEIO} minutos "
                                f"(aberto por alguém, ex.: no Excel). Feche o arquivo; a próxima execução envia de novo.")

    def _subir(self, conteudo: bytes, caminho: str) -> requests.Response | None:
        """Envia o conteúdo; devolve None se deu certo ou a resposta da recusa."""
        if len(conteudo) <= LIMITE_PUT:
            r = self._pedir("PUT", f"{self.drive}/root:/{caminho}:/content", data=conteudo,
                            headers={"Content-Type": "application/octet-stream"})
            return None if r.ok else r
        r = self._pedir("POST", f"{self.drive}/root:/{caminho}:/createUploadSession",
                        json={"item": {"@microsoft.graph.conflictBehavior": "replace"}})
        if not r.ok:
            return r
        url = r.json()["uploadUrl"]                         # URL pré-autenticada: sem o Authorization
        for ini in range(0, len(conteudo), PEDACO):
            parte = conteudo[ini:ini + PEDACO]
            fim = ini + len(parte) - 1
            r = requests.put(url, data=parte, timeout=300, headers={
                "Content-Length": str(len(parte)), "Content-Range": f"bytes {ini}-{fim}/{len(conteudo)}"})
            if not r.ok:
                requests.delete(url, timeout=60)
                return r
        return None

    def confirmar(self, conteudo: bytes, relativo: str) -> dict:
        url = f"{self.drive}/root:/{self._caminho(relativo)}?$select=name,size,file,webUrl,lastModifiedDateTime"
        esperado = quick_xor_hash(conteudo)
        for _ in range(5):                                  # o hash pode demorar alguns segundos
            item = self._get(url).json()
            hash_remoto = (item.get("file") or {}).get("hashes", {}).get("quickXorHash")
            if hash_remoto:
                break
            time.sleep(3)
        if item.get("size") == len(conteudo) and hash_remoto == esperado:
            return item
        # Arquivos Office: o SharePoint pode regravar as propriedades do documento ao salvar.
        # Nesse caso confere o conteúdo (planilhas e estilos), ignorando só as propriedades.
        local = _sem_metadados(conteudo)
        if local is not None:
            baixado = self._get(f"{self.drive}/root:/{self._caminho(relativo)}:/content").content
            if _sem_metadados(baixado) == local:
                item["_observacao"] = "o SharePoint atualizou as propriedades do documento; conteúdo idêntico"
                return item
            # Planilha que vem pronta de fora (ex.: exportação de clientes do Gestta) pode ser regravada inteira
            # pelo SharePoint; o que importa para o BI são as abas e os valores, que precisam ser idênticos.
            valores = _valores(conteudo)
            if valores is not None and _valores(baixado) == valores:
                item["_observacao"] = "o SharePoint regravou a estrutura da planilha; abas e valores idênticos"
                return item
        raise FalhaNoSharePoint(f"o arquivo no SharePoint não confere com o gerado "
                                f"(tamanho {item.get('size')} x {len(conteudo)}, hash {hash_remoto} x {esperado})")

    def baixar(self, relativo: str) -> bytes | None:
        """Conteúdo atual do arquivo; None se ele não existe."""
        r = self._pedir("GET", f"{self.drive}/root:/{self._caminho(relativo)}:/content")
        if r.status_code == 404:
            return None
        if not r.ok:
            raise FalhaNoSharePoint(f"download recusado (HTTP {r.status_code}): {r.text[:300]}")
        return r.content

    def excluir(self, relativo: str) -> None:
        r = self._pedir("DELETE", f"{self.drive}/root:/{self._caminho(relativo)}")
        if r.status_code not in (204, 404):
            raise FalhaNoSharePoint(f"exclusão recusada (HTTP {r.status_code}): {r.text[:300]}")
