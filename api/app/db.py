"""Acceso a PostgreSQL para la API."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

import psycopg2
from psycopg2.extensions import connection as PgConnection
from psycopg2.extras import RealDictCursor

from .config import Settings

logger = logging.getLogger(__name__)


class Database:
    """Conexiones cortas con reintento ante caídas transitorias de PostgreSQL.

    No usamos un pool de conexiones a propósito: después de `docker compose restart db`
    las conexiones inactivas de un pool quedan muertas. Abrir una conexión por
    operación es suficientemente económico para este laboratorio y hace que la API
    se recupere sola en cuanto PostgreSQL vuelve a aceptar conexiones.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _conectar(self) -> PgConnection:
        return psycopg2.connect(
            host=self._settings.db_host,
            port=self._settings.db_port,
            dbname=self._settings.db_name,
            user=self._settings.db_user,
            password=self._settings.db_password,
            connect_timeout=3,
            application_name=f"api-{self._settings.replica}",
        )

    def _con_reintento(
        self,
        operacion: Callable[[PgConnection], Any],
        *,
        reintentos: int = 1,
    ) -> Any:
        ultimo_error: Exception | None = None

        for intento in range(reintentos + 1):
            conexion: PgConnection | None = None
            try:
                conexion = self._conectar()
                resultado = operacion(conexion)
                conexion.commit()
                return resultado
            except (psycopg2.OperationalError, psycopg2.InterfaceError) as exc:
                ultimo_error = exc
                if intento < reintentos:
                    logger.warning(
                        "reintento_postgres",
                        extra={
                            "intento": intento + 1,
                            "reintentos": reintentos,
                            "error": str(exc).strip(),
                        },
                    )
                    time.sleep(0.3)
            except Exception:
                if conexion is not None:
                    try:
                        conexion.rollback()
                    except psycopg2.Error:
                        pass
                raise
            finally:
                if conexion is not None:
                    conexion.close()

        if ultimo_error is not None:
            raise ultimo_error
        raise RuntimeError("No se pudo completar la operación en PostgreSQL")

    @staticmethod
    def _ping(conexion: PgConnection) -> None:
        with conexion.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()

    def ping(self) -> bool:
        try:
            self._con_reintento(self._ping, reintentos=0)
            return True
        except psycopg2.Error as exc:
            logger.debug("postgres_no_disponible", extra={"error": str(exc).strip()})
            return False

    def listar_eventos(self, limite: int) -> list[dict[str, Any]]:
        def operacion(conexion: PgConnection) -> list[dict[str, Any]]:
            with conexion.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT id, nodo, tipo, latencia_ms, severidad, estado, creado_en
                    FROM eventos
                    ORDER BY id DESC
                    LIMIT %s
                    """,
                    (limite,),
                )
                return [dict(fila) for fila in cursor.fetchall()]

        return self._con_reintento(operacion)

    def crear_evento(
        self,
        *,
        nodo: str,
        tipo: str,
        latencia_ms: float,
        severidad: str,
    ) -> dict[str, Any]:
        def operacion(conexion: PgConnection) -> dict[str, Any]:
            with conexion.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    INSERT INTO eventos (nodo, tipo, latencia_ms, severidad, estado)
                    VALUES (%s, %s, %s, %s, 'PENDIENTE')
                    RETURNING id, nodo, tipo, latencia_ms, severidad, estado, creado_en
                    """,
                    (nodo, tipo, latencia_ms, severidad),
                )
                return dict(cursor.fetchone())

        # Sin reintentos automáticos en escrituras: si la conexión se corta justo
        # después del commit, reintentar crearía un evento duplicado.
        return self._con_reintento(operacion, reintentos=0)

    def obtener_resumen(self) -> dict[str, Any]:
        def operacion(conexion: PgConnection) -> dict[str, Any]:
            # Las tres consultas ven la misma foto de la base, aunque el worker
            # esté procesando eventos en ese instante.
            conexion.set_session(readonly=True, isolation_level="REPEATABLE READ")

            with conexion.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT COUNT(*)::int AS total_eventos,
                           ROUND(AVG(latencia_ms), 2)::float8 AS latencia_promedio_ms,
                           ROUND(MAX(latencia_ms), 2)::float8 AS latencia_maxima_ms,
                           COUNT(*) FILTER (WHERE estado = 'PENDIENTE')::int AS pendientes,
                           COUNT(*) FILTER (WHERE estado = 'PROCESADO')::int AS procesados
                    FROM eventos
                    """
                )
                totales = dict(cursor.fetchone())

                cursor.execute(
                    """
                    SELECT severidad,
                           COUNT(*)::int AS total,
                           ROUND(AVG(latencia_ms), 2)::float8 AS latencia_promedio_ms,
                           ROUND(MAX(latencia_ms), 2)::float8 AS latencia_maxima_ms
                    FROM eventos
                    GROUP BY severidad
                    ORDER BY CASE severidad
                                 WHEN 'CRITICAL' THEN 1
                                 WHEN 'ERROR' THEN 2
                                 WHEN 'WARN' THEN 3
                                 ELSE 4
                             END,
                             severidad
                    """
                )
                por_severidad = [dict(fila) for fila in cursor.fetchall()]

                cursor.execute(
                    """
                    SELECT nodo,
                           COUNT(*)::int AS total,
                           ROUND(AVG(latencia_ms), 2)::float8 AS latencia_promedio_ms,
                           ROUND(MAX(latencia_ms), 2)::float8 AS latencia_maxima_ms
                    FROM eventos
                    GROUP BY nodo
                    ORDER BY nodo
                    """
                )
                por_nodo = [dict(fila) for fila in cursor.fetchall()]

            return {
                "total_eventos": totales["total_eventos"],
                "latencia_promedio_ms": totales["latencia_promedio_ms"],
                "latencia_maxima_ms": totales["latencia_maxima_ms"],
                "por_estado": {
                    "pendientes": totales["pendientes"],
                    "procesados": totales["procesados"],
                },
                "por_severidad": por_severidad,
                "por_nodo": por_nodo,
            }

        return self._con_reintento(operacion)
