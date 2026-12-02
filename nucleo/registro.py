"""Log em arquivo + console, e coleta dos avisos (WARNING) de cada entrega para o e-mail."""
import getpass
import logging
import sys

from nucleo.config import LOGS


class Coletor(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.avisos: list[str] = []

    def emit(self, registro: logging.LogRecord) -> None:
        if registro.levelno == logging.WARNING:
            self.avisos.append(registro.getMessage())


def _arquivo() -> tuple[logging.Handler | None, str]:
    """rotinas.log; se estiver bloqueado ou sem permissão, um arquivo do usuário atual. A rotina nunca para por causa do log."""
    falhas = []
    for nome in ("rotinas.log", f"rotinas_{getpass.getuser()}.log"):
        try:
            return logging.FileHandler(LOGS / nome, encoding="utf-8"), "; ".join(falhas)
        except OSError as exc:
            falhas.append(f"{nome}: {exc}")
    return None, "; ".join(falhas)


coletor = Coletor()
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
arquivo, _falha = _arquivo()
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
    handlers=[h for h in (arquivo, logging.StreamHandler(sys.stdout)) if h],
)
log = logging.getLogger("rotinas")
if _falha:
    log.warning("Log sem acesso (%s); gravando em %s", _falha, arquivo.baseFilename if arquivo else "só na tela")
logging.getLogger().addHandler(coletor)


def log_da_execucao(execucao: int):
    """Grava também o log desta execução num arquivo só dela (o portal mostra na página da execução)."""
    pasta = LOGS / "execucoes"
    pasta.mkdir(exist_ok=True)
    h = logging.FileHandler(pasta / f"{execucao}.log", encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.getLogger().addHandler(h)
    return pasta / f"{execucao}.log"


def coletar() -> list[str]:
    """Começa uma lista nova de avisos (uma por entrega) e a devolve."""
    coletor.avisos = []
    return coletor.avisos
