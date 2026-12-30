"""Logs estructurados en JSON para la API."""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone

# Atributos que LogRecord ya trae por su cuenta. Todo lo que llegue por `extra`
# y no esté en esta lista se agrega al JSON como campo de primer nivel.
_RESERVADOS = {
    "name",
    "msg",
    "args",
    "levelname",
    "levelno",
    "pathname",
    "filename",
    "module",
    "exc_info",
    "exc_text",
    "stack_info",
    "lineno",
    "funcName",
    "created",
    "msecs",
    "relativeCreated",
    "thread",
    "threadName",
    "processName",
    "process",
    "message",
    "asctime",
    "taskName",
    # Uvicorn adjunta este campo con códigos ANSI; no aporta nada a nuestro JSON.
    "color_message",
}


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str, replica: str) -> None:
        super().__init__()
        self.service = service
        self.replica = replica

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.now(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "nivel": record.levelname,
            "servicio": self.service,
            "replica": self.replica,
            "logger": record.name,
            "mensaje": record.getMessage(),
        }

        for clave, valor in record.__dict__.items():
            if clave not in _RESERVADOS and clave not in payload:
                payload[clave] = valor

        if record.exc_info:
            payload["excepcion"] = self.formatException(record.exc_info)

        return json.dumps(payload, ensure_ascii=False, default=str)


def configurar_logging(service: str, replica: str, level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service=service, replica=replica))

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())

    # Uvicorn instala sus propios handlers al arrancar. Los quitamos para que sus
    # mensajes también salgan como JSON y no se dupliquen líneas.
    for nombre in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(nombre)
        logger.handlers.clear()
        logger.propagate = True
        logger.setLevel(level.upper())

    # El middleware de la app ya registra cada petición en JSON, incluido su código
    # de estado. Silenciamos el log de acceso de Uvicorn para no duplicar líneas y
    # para que los sondeos automáticos de /health no llenen la salida.
    access = logging.getLogger("uvicorn.access")
    access.disabled = True
    access.propagate = False
