"""Log em arquivo + console, e coleta dos avisos (WARNING) de cada entrega para o e-mail."""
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


coletor = Coletor()
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(LOGS / "rotinas.log", encoding="utf-8"), logging.StreamHandler(sys.stdout), coletor],
)
log = logging.getLogger("rotinas")


def coletar() -> list[str]:
    """Começa uma lista nova de avisos (uma por entrega) e a devolve."""
    coletor.avisos = []
    return coletor.avisos
