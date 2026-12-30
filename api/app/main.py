"""API HTTP de la Plataforma de Monitoreo y Eventos Telemáticos."""

from __future__ import annotations

import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated, AsyncIterator

import psycopg2
import redis
from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse

from .config import settings
from .db import Database
from .logging_config import configurar_logging
from .schemas import (
    EventoEntrada,
    EventoSalida,
    HealthResponse,
    ResumenAnalitico,
)

configurar_logging(service="api", replica=settings.replica, level=settings.log_level)
logger = logging.getLogger("api.eventos")

database = Database(settings)
cache = redis.Redis(
    host=settings.redis_host,
    port=settings.redis_port,
    decode_responses=True,
    socket_connect_timeout=2,
    socket_timeout=2,
    health_check_interval=30,
)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    logger.info("api_iniciada", extra={"cola": settings.redis_queue})
    try:
        yield
    finally:
        cache.close()
        logger.info("api_detenida")


app = FastAPI(
    title="Plataforma de Monitoreo y Eventos Telemáticos",
    description=(
        "API del Proyecto Integrador Cloud del Grupo 3 (ESPOCH). "
        "Detrás de Nginx corren dos réplicas idénticas: api1 y api2."
    ),
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url=None,
)


def _ahora_utc() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _redis_disponible() -> bool:
    try:
        return bool(cache.ping())
    except redis.RedisError as exc:
        logger.debug("redis_no_disponible", extra={"error": str(exc).strip()})
        return False


@app.middleware("http")
async def registrar_peticiones(request: Request, call_next):
    # Los sondeos automáticos de Docker pegados a /health no se registran aquí para
    # no llenar la bitácora; si /health falla, el propio endpoint deja un warning.
    if request.method == "GET" and request.url.path == "/health":
        return await call_next(request)

    inicio = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception(
            "peticion_fallida",
            extra={
                "metodo": request.method,
                "ruta": request.url.path,
                "duracion_ms": round((time.perf_counter() - inicio) * 1000, 2),
            },
        )
        raise

    logger.info(
        "peticion_http",
        extra={
            "metodo": request.method,
            "ruta": request.url.path,
            "estado": response.status_code,
            "duracion_ms": round((time.perf_counter() - inicio) * 1000, 2),
        },
    )
    return response


@app.exception_handler(Exception)
async def manejar_error_no_controlado(_request: Request, _exc: Exception) -> JSONResponse:
    # El detalle técnico ya quedó en el log; al cliente solo le devolvemos un JSON sobrio.
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Error interno del servidor."},
    )


@app.get("/health", response_model=HealthResponse, tags=["salud"])
def health() -> HealthResponse | JSONResponse:
    """Comprueba con una operación real que PostgreSQL y Redis respondan.

    Es una función síncrona a propósito: psycopg2 y redis-py bloquean, y FastAPI
    las ejecuta en su pool de hilos para no frenar el event loop.
    """
    db_ok = database.ping()
    redis_ok = _redis_disponible()
    todo_ok = db_ok and redis_ok

    cuerpo = {
        "status": "ok" if todo_ok else "degraded",
        "replica": settings.replica,
        "db": "ok" if db_ok else "error",
        "redis": "ok" if redis_ok else "error",
        "timestamp": _ahora_utc(),
    }

    if not todo_ok:
        logger.warning(
            "health_degradado",
            extra={"db": cuerpo["db"], "redis": cuerpo["redis"]},
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=cuerpo,
        )

    return cuerpo


@app.get("/eventos", response_model=list[EventoSalida], tags=["eventos"])
def listar_eventos(
    limite: Annotated[
        int,
        Query(ge=1, le=200, description="Cantidad máxima de eventos a devolver"),
    ] = 50,
) -> list[EventoSalida]:
    """Devuelve los últimos eventos almacenados, del más reciente al más antiguo."""
    try:
        filas = database.listar_eventos(limite)
    except psycopg2.Error:
        logger.exception("no_se_pudieron_listar_eventos")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="La base de datos no está disponible; intenta nuevamente.",
        ) from None

    return [EventoSalida.model_validate(fila) for fila in filas]


@app.post(
    "/eventos",
    response_model=EventoSalida,
    status_code=status.HTTP_201_CREATED,
    tags=["eventos"],
)
def crear_evento(evento: EventoEntrada) -> EventoSalida:
    """Guarda el evento como PENDIENTE y lo publica en la cola de Redis."""
    try:
        registro = database.crear_evento(
            nodo=evento.nodo,
            tipo=evento.tipo,
            latencia_ms=evento.latencia_ms,
            severidad=evento.severidad,
        )
    except psycopg2.Error:
        logger.exception(
            "no_se_pudo_guardar_evento",
            extra={"nodo": evento.nodo, "tipo": evento.tipo},
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="La base de datos no está disponible; intenta nuevamente.",
        ) from None

    mensaje = json.dumps(
        {
            "evento_id": registro["id"],
            "nodo": registro["nodo"],
            "severidad": registro["severidad"],
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )

    try:
        cache.rpush(settings.redis_queue, mensaje)
    except redis.RedisError:
        logger.exception(
            "no_se_pudo_encolar_evento",
            extra={"evento_id": registro["id"], "cola": settings.redis_queue},
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "mensaje": (
                    "El evento quedó guardado como PENDIENTE, pero no se pudo "
                    "encolar en Redis."
                ),
                "evento_id": registro["id"],
            },
        ) from None

    logger.info(
        "evento_encolado",
        extra={
            "evento_id": registro["id"],
            "nodo": registro["nodo"],
            "tipo": registro["tipo"],
            "severidad": registro["severidad"],
            "latencia_ms": float(registro["latencia_ms"]),
            "cola": settings.redis_queue,
        },
    )
    return EventoSalida.model_validate(registro)


@app.get(
    "/analitica/resumen",
    response_model=ResumenAnalitico,
    tags=["analítica"],
)
def resumen_analitico() -> ResumenAnalitico:
    """Agregados por severidad y por nodo, siempre en el mismo orden."""
    try:
        datos = database.obtener_resumen()
    except psycopg2.Error:
        logger.exception("no_se_pudo_calcular_analitica")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="La base de datos no está disponible; intenta nuevamente.",
        ) from None

    return ResumenAnalitico.model_validate(datos)
