"""Worker de la Plataforma de Monitoreo y Eventos Telemáticos.

Escucha la cola `cola_eventos` en Redis con BLPOP. Por cada mensaje recibido
actualiza en PostgreSQL el evento correspondiente de PENDIENTE a PROCESADO.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import psycopg2
import redis


def _entero(nombre: str, por_defecto: int) -> int:
    valor = os.getenv(nombre, str(por_defecto))
    try:
        return int(valor)
    except ValueError as exc:
        raise RuntimeError(
            f"La variable {nombre} debe ser un número entero (valor recibido: {valor!r})"
        ) from exc


@dataclass(frozen=True)
class Config:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    redis_host: str
    redis_port: int
    redis_queue: str
    heartbeat_key: str
    heartbeat_ttl: int
    log_level: str
    blpop_timeout: int = 3
    db_retries: int = 3

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            db_host=os.getenv("POSTGRES_HOST", "db"),
            db_port=_entero("POSTGRES_PORT", 5432),
            db_name=os.getenv("POSTGRES_DB", "cloud_db"),
            db_user=os.getenv("POSTGRES_USER", "cloud_app"),
            db_password=os.getenv("POSTGRES_PASSWORD", "cloud_lab_2026"),
            redis_host=os.getenv("REDIS_HOST", "redis"),
            redis_port=_entero("REDIS_PORT", 6379),
            redis_queue=os.getenv("REDIS_QUEUE", "cola_eventos"),
            heartbeat_key=os.getenv("WORKER_HEARTBEAT_KEY", "worker:latido"),
            heartbeat_ttl=_entero("WORKER_HEARTBEAT_TTL", 30),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        )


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
}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "nivel": record.levelname,
            "servicio": "worker",
            "logger": record.name,
            "mensaje": record.getMessage(),
        }
        for clave, valor in record.__dict__.items():
            if clave not in _RESERVADOS and clave not in payload:
                payload[clave] = valor
        if record.exc_info:
            payload["excepcion"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def configurar_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())


logger = logging.getLogger("worker.eventos")


class Worker:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.activo = True
        self.redis = redis.Redis(
            host=config.redis_host,
            port=config.redis_port,
            decode_responses=True,
            socket_connect_timeout=3,
            socket_timeout=10,
            health_check_interval=15,
        )

    def solicitar_detencion(self, signum: int, _frame: Any) -> None:
        self.activo = False
        logger.info("senal_recibida", extra={"signal": signum})

    def _conectar_db(self):
        return psycopg2.connect(
            host=self.config.db_host,
            port=self.config.db_port,
            dbname=self.config.db_name,
            user=self.config.db_user,
            password=self.config.db_password,
            connect_timeout=2,
            application_name="worker-eventos",
        )

    def _registrar_latido(self) -> None:
        """Deja una marca con expiración en Redis; el healthcheck consulta esa marca."""
        try:
            ahora = (
                datetime.now(timezone.utc)
                .isoformat(timespec="seconds")
                .replace("+00:00", "Z")
            )
            self.redis.set(self.config.heartbeat_key, ahora, ex=self.config.heartbeat_ttl)
        except redis.RedisError as exc:
            logger.warning("latido_no_registrado", extra={"error": str(exc).strip()})

    def _esperar(self, segundos: float) -> None:
        fin = time.monotonic() + segundos
        while self.activo and time.monotonic() < fin:
            time.sleep(min(0.25, max(0.0, fin - time.monotonic())))

    def _procesar(self, item_crudo: str) -> None:
        try:
            mensaje = json.loads(item_crudo)
        except json.JSONDecodeError:
            logger.error("mensaje_json_invalido", extra={"contenido": item_crudo[:200]})
            return

        evento_id = mensaje.get("evento_id") if isinstance(mensaje, dict) else None
        if not isinstance(evento_id, int) or isinstance(evento_id, bool):
            logger.error("mensaje_sin_evento_id", extra={"contenido": item_crudo[:200]})
            return

        for intento in range(1, self.config.db_retries + 1):
            conexion = None
            try:
                conexion = self._conectar_db()
                with conexion.cursor() as cursor:
                    cursor.execute(
                        """
                        UPDATE eventos
                           SET estado = 'PROCESADO'
                         WHERE id = %s
                           AND estado = 'PENDIENTE'
                        RETURNING id, nodo, tipo, severidad
                        """,
                        (evento_id,),
                    )
                    fila = cursor.fetchone()
                conexion.commit()

                if fila:
                    logger.info(
                        "evento_procesado",
                        extra={
                            "evento_id": fila[0],
                            "nodo": fila[1],
                            "tipo": fila[2],
                            "severidad": fila[3],
                            "intento": intento,
                        },
                    )
                else:
                    # El evento ya estaba procesado o el id no existe.
                    logger.info("evento_sin_cambios", extra={"evento_id": evento_id})
                return

            except (psycopg2.OperationalError, psycopg2.InterfaceError) as exc:
                logger.warning(
                    "reintento_db",
                    extra={
                        "evento_id": evento_id,
                        "intento": intento,
                        "error": str(exc).strip(),
                    },
                )
                if intento < self.config.db_retries:
                    time.sleep(0.5 * (2 ** (intento - 1)))
            except psycopg2.Error:
                # Un error de SQL o de datos no se arregla reintentando el mismo UPDATE.
                logger.exception("error_sql_al_procesar", extra={"evento_id": evento_id})
                return
            finally:
                if conexion is not None:
                    conexion.close()

        # Si PostgreSQL sigue caído, devolvemos el mensaje al frente de la cola para
        # que otro ciclo (o el mismo worker al reconectar) lo intente de nuevo.
        try:
            self.redis.lpush(self.config.redis_queue, item_crudo)
            logger.error(
                "evento_devuelto_a_cola",
                extra={"evento_id": evento_id, "cola": self.config.redis_queue},
            )
        except redis.RedisError:
            logger.exception("evento_no_se_pudo_devolver_a_cola", extra={"evento_id": evento_id})
        time.sleep(1)

    def ejecutar(self) -> None:
        logger.info(
            "worker_iniciado",
            extra={
                "cola": self.config.redis_queue,
                "latido": self.config.heartbeat_key,
                "heartbeat_ttl_s": self.config.heartbeat_ttl,
            },
        )
        self._registrar_latido()

        while self.activo:
            self._registrar_latido()
            try:
                resultado = self.redis.blpop(
                    [self.config.redis_queue],
                    timeout=self.config.blpop_timeout,
                )
            except redis.RedisError as exc:
                logger.warning("redis_no_disponible", extra={"error": str(exc).strip()})
                self._esperar(2)
                continue

            # Si justo llegó SIGTERM mientras había un mensaje, lo terminamos de
            # procesar antes de salir para no dejarlo a medias.
            if resultado is None:
                continue

            self._registrar_latido()
            _, item_crudo = resultado
            self._procesar(item_crudo)

        logger.info("worker_detenido")


def main() -> int:
    config = Config.from_env()
    configurar_logging(config.log_level)
    worker = Worker(config)
    signal.signal(signal.SIGTERM, worker.solicitar_detencion)
    signal.signal(signal.SIGINT, worker.solicitar_detencion)
    try:
        worker.ejecutar()
    except Exception:
        logger.exception("worker_finalizado_por_error")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
