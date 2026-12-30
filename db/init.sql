-- Esquema inicial de la Plataforma de Monitoreo y Eventos Telemáticos.
-- PostgreSQL ejecuta este archivo una sola vez, cuando el volumen pgdata está vacío.

CREATE TABLE IF NOT EXISTS eventos (
    id BIGSERIAL PRIMARY KEY,
    nodo VARCHAR(80) NOT NULL,
    tipo VARCHAR(60) NOT NULL,
    latencia_ms NUMERIC(10, 2) NOT NULL,
    severidad VARCHAR(10) NOT NULL,
    estado VARCHAR(12) NOT NULL DEFAULT 'PENDIENTE',
    creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT eventos_nodo_no_vacio CHECK (btrim(nodo) <> ''),
    CONSTRAINT eventos_tipo_no_vacio CHECK (btrim(tipo) <> ''),
    CONSTRAINT eventos_latencia_no_negativa CHECK (latencia_ms >= 0),
    CONSTRAINT eventos_severidad_valida CHECK (severidad IN ('INFO', 'WARN', 'ERROR', 'CRITICAL')),
    CONSTRAINT eventos_estado_valido CHECK (estado IN ('PENDIENTE', 'PROCESADO'))
);

COMMENT ON TABLE eventos IS 'Eventos de red reportados por los nodos y procesados por el worker';
COMMENT ON COLUMN eventos.estado IS 'PENDIENTE mientras espera en Redis; PROCESADO cuando el worker lo confirma';

-- Consultas habituales: últimos eventos y agrupaciones de la analítica.
CREATE INDEX IF NOT EXISTS idx_eventos_creado_en ON eventos (creado_en DESC);
CREATE INDEX IF NOT EXISTS idx_eventos_nodo ON eventos (nodo);
CREATE INDEX IF NOT EXISTS idx_eventos_severidad ON eventos (severidad);

-- Datos semilla: 12 eventos ya procesados de cuatro equipos de la red.
-- El WHERE evita duplicarlos si alguien vuelve a ejecutar el script a mano.
INSERT INTO eventos (nodo, tipo, latencia_ms, severidad, estado, creado_en)
SELECT semilla.nodo,
       semilla.tipo,
       semilla.latencia_ms,
       semilla.severidad,
       'PROCESADO',
       NOW() - semilla.hace
FROM (
    VALUES
        ('router-espoch-01', 'TRAFICO_NORMAL',    18.70, 'INFO',     INTERVAL '9 hours'),
        ('switch-core-02',   'TRAFICO_NORMAL',     7.90, 'INFO',     INTERVAL '8 hours 30 minutes'),
        ('ap-fie-piso3',     'LATENCIA_ALTA',     88.40, 'WARN',     INTERVAL '8 hours'),
        ('firewall-borde',   'ACCESO_BLOQUEADO',  14.20, 'WARN',     INTERVAL '7 hours'),
        ('router-espoch-01', 'LATENCIA_ALTA',    176.80, 'ERROR',    INTERVAL '6 hours'),
        ('switch-core-02',   'ENLACE_SATURADO',  142.60, 'ERROR',    INTERVAL '5 hours'),
        ('firewall-borde',   'ENLACE_CAIDO',       0.00, 'CRITICAL', INTERVAL '4 hours'),
        ('ap-fie-piso3',     'PERDIDA_PAQUETES', 231.50, 'CRITICAL', INTERVAL '3 hours'),
        ('switch-core-02',   'LATENCIA_ALTA',     64.30, 'WARN',     INTERVAL '2 hours'),
        ('router-espoch-01', 'CPU_ALTA',          36.10, 'INFO',     INTERVAL '90 minutes'),
        ('ap-fie-piso3',     'TRAFICO_NORMAL',    25.60, 'INFO',     INTERVAL '45 minutes'),
        ('firewall-borde',   'ACCESO_BLOQUEADO',  57.90, 'WARN',     INTERVAL '20 minutes')
) AS semilla (nodo, tipo, latencia_ms, severidad, hace)
WHERE NOT EXISTS (SELECT 1 FROM eventos);
