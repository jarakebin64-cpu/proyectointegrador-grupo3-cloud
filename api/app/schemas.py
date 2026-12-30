"""Modelos de entrada y salida de la API."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Severidad = Literal["INFO", "WARN", "ERROR", "CRITICAL"]
EstadoEvento = Literal["PENDIENTE", "PROCESADO"]

# Los nombres de nodo y tipo son etiquetas cortas de telemetría. Restringimos los
# caracteres para evitar valores basura; la SQL sigue siendo parametrizada.
_PATRON_ETIQUETA = r"^[A-Za-z0-9][A-Za-z0-9._-]*$"


class EventoEntrada(BaseModel):
    model_config = ConfigDict(
        str_strip_whitespace=True,
        extra="forbid",
        json_schema_extra={
            "example": {
                "nodo": "router-lab-03",
                "tipo": "LATENCIA_ALTA",
                "latencia_ms": 185.5,
                "severidad": "WARN",
            }
        },
    )

    nodo: str = Field(min_length=2, max_length=80, pattern=_PATRON_ETIQUETA)
    tipo: str = Field(min_length=2, max_length=60, pattern=_PATRON_ETIQUETA)
    latencia_ms: float = Field(ge=0, le=60_000, description="Latencia medida en milisegundos")
    severidad: Severidad


class EventoSalida(BaseModel):
    id: int
    nodo: str
    tipo: str
    latencia_ms: float
    severidad: Severidad
    estado: EstadoEvento
    creado_en: datetime


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    replica: str
    db: Literal["ok", "error"]
    redis: Literal["ok", "error"]
    timestamp: str


class ResumenSeveridad(BaseModel):
    severidad: Severidad
    total: int
    latencia_promedio_ms: float
    latencia_maxima_ms: float


class ResumenNodo(BaseModel):
    nodo: str
    total: int
    latencia_promedio_ms: float
    latencia_maxima_ms: float


class ResumenEstado(BaseModel):
    pendientes: int
    procesados: int


class ResumenAnalitico(BaseModel):
    total_eventos: int
    latencia_promedio_ms: float | None
    latencia_maxima_ms: float | None
    por_estado: ResumenEstado
    por_severidad: list[ResumenSeveridad]
    por_nodo: list[ResumenNodo]
