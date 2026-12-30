"""Configuración de la API leída desde variables de entorno."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _entero(nombre: str, por_defecto: int) -> int:
    valor = os.getenv(nombre, str(por_defecto))
    try:
        return int(valor)
    except ValueError as exc:
        raise RuntimeError(
            f"La variable {nombre} debe ser un número entero (valor recibido: {valor!r})"
        ) from exc


@dataclass(frozen=True)
class Settings:
    replica: str
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    redis_host: str
    redis_port: int
    redis_queue: str
    log_level: str

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            replica=os.getenv("REPLICA_NAME", "local"),
            db_host=os.getenv("POSTGRES_HOST", "db"),
            db_port=_entero("POSTGRES_PORT", 5432),
            db_name=os.getenv("POSTGRES_DB", "cloud_db"),
            db_user=os.getenv("POSTGRES_USER", "cloud_app"),
            db_password=os.getenv("POSTGRES_PASSWORD", "cloud_lab_2026"),
            redis_host=os.getenv("REDIS_HOST", "redis"),
            redis_port=_entero("REDIS_PORT", 6379),
            redis_queue=os.getenv("REDIS_QUEUE", "cola_eventos"),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        )


settings = Settings.from_env()
