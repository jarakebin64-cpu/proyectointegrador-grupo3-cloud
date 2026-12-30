# Plataforma de Monitoreo y Eventos Telemáticos

Proyecto Integrador Cloud del **Grupo 3** para la asignatura **Sistemas en la Nube (ETL1TP35)** de la **ESPOCH**.

La idea es sencilla: simulamos los eventos que reportan equipos de una red (routers, switches, access points y firewalls), los guardamos en PostgreSQL, los pasamos por una cola en Redis y dejamos que un worker los marque como procesados. Todo corre en contenedores locales con Docker Compose; no hace falta contratar ningún servicio en la nube.

**Integrantes:** Gabriela Arcos, Kevin Jara y Luis Vizuete.

## Arquitectura

```text
                         http://localhost:8080
                                  │
                                  ▼
                         ┌─────────────────┐
                         │  nginx (8080)   │  round-robin
                         └───┬─────────┬───┘
                             │         │
                    ┌────────▼──┐  ┌───▼───────┐
                    │   api1    │  │   api2    │  FastAPI + Uvicorn
                    │  :8000    │  │  :8000    │
                    └──┬─────┬──┘  └──┬─────┬──┘
                       │     │        │     │
              INSERT / │     │ RPUSH  │     │
              SELECT   │     ▼        │     │
                    ┌──▼────────┐  ┌──▼─────▼──┐
                    │PostgreSQL │  │  Redis    │
                    │ cloud_db  │  │cola_eventos│
                    └──▲────────┘  └──┬─────┬──┘
                       │ UPDATE       │     │ BLPOP
                       │ PROCESADO    ▼     │
                    ┌──┴───────────────────┴──┐
                    │          worker         │
                    └─────────────────────────┘
```

- **nginx** recibe todo por el puerto `8080` y reparte las peticiones entre `api1` y `api2` con round-robin.
- **api1 y api2** son dos réplicas de la misma imagen FastAPI. Validan el JSON, escriben en PostgreSQL y encolan el ID del evento en Redis.
- **PostgreSQL 16** guarda los eventos en la tabla `eventos` sobre el volumen `pgdata`. El script `db/init.sql` crea la tabla y carga 12 eventos de ejemplo la primera vez.
- **Redis 7** actúa como broker de la cola `cola_eventos`. Tiene AOF activado y su propio volumen `redisdata`.
- **worker** consume la cola con `BLPOP`, actualiza el evento de `PENDIENTE` a `PROCESADO` y deja un latido en Redis para que Docker pueda revisar su salud.

## Tecnologías

| Componente | Imagen / versión | Puerto publicado |
|---|---|---|
| Balanceador | `nginx:alpine` | `8080` → `80` |
| API | `python:3.12-slim`, FastAPI 0.115, Uvicorn 0.34 | solo red interna `8000` |
| Base de datos | `postgres:16-alpine` | solo red interna `5432` |
| Broker | `redis:7-alpine` | solo red interna `6379` |
| Worker | `python:3.12-slim`, psycopg2 2.9, redis-py 5.2 | — |

## Requisitos

- Windows 10/11 con **WSL2 (Ubuntu)** o cualquier Linux con Docker Engine.
- **Docker Desktop** con integración WSL activada, o Docker Engine con el plugin `docker compose` (v2).
- **Git**.
- Puerto `8080` libre en la máquina.

> En Windows, WSL2 necesita que la virtualización esté habilitada en el firmware y que el hipervisor de Windows esté cargado. Si `wsl --status` funciona pero `docker info` falla dentro de Ubuntu, normalmente falta reiniciar Windows después de habilitar «Plataforma de máquina virtual».

## Puesta en marcha

El proyecto está pensado para levantarse con un solo comando. Desde la carpeta del repositorio:

```bash
docker compose up --build
```

Si prefieres dejarlo corriendo en segundo plano:

```bash
docker compose up -d --build
docker compose ps
```

La primera vez hay que descargar las imágenes y compilar las dos aplicaciones Python, así que puede tardar un par de minutos. Cuando `docker compose ps` muestre los seis servicios como `healthy` (o `running` en el caso de los que solo reportan estado), la plataforma está lista en:

- API y documentación interactiva: <http://localhost:8080/docs>
- Salud del balanceador: <http://localhost:8080/health>

No es obligatorio crear un `.env`: `docker-compose.yml` trae valores por defecto para el laboratorio. Si quieres cambiar puerto, credenciales o nivel de logs, copia `.env.example` a `.env` y ajusta lo que necesites. Ese archivo está ignorado por Git.

## Endpoints

| Método | Ruta | Descripción | Código esperado |
|---|---|---|---|
| `GET` | `/health` | Comprueba PostgreSQL y Redis con operaciones reales | `200` si ambos responden; `503` si algo falla |
| `GET` | `/eventos?limite=50` | Lista los últimos eventos (máximo 200) | `200` |
| `POST` | `/eventos` | Guarda un evento como `PENDIENTE` y lo encola en Redis | `201` |
| `GET` | `/analitica/resumen` | Totales, promedios y máximos por severidad y por nodo | `200` |

### Ejemplos con `curl`

Comprobar salud:

```bash
curl -i http://localhost:8080/health
```

```json
{
  "status": "ok",
  "replica": "api1",
  "db": "ok",
  "redis": "ok",
  "timestamp": "2026-12-30T12:00:00Z"
}
```

Crear un evento:

```bash
curl -i -X POST http://localhost:8080/eventos \
  -H "Content-Type: application/json" \
  -d '{"nodo":"router-lab-03","tipo":"LATENCIA_ALTA","latencia_ms":185.5,"severidad":"WARN"}'
```

La respuesta `201 Created` incluye el ID asignado y el estado inicial:

```json
{
  "id": 13,
  "nodo": "router-lab-03",
  "tipo": "LATENCIA_ALTA",
  "latencia_ms": 185.5,
  "severidad": "WARN",
  "estado": "PENDIENTE",
  "creado_en": "2026-12-30T12:00:05.123456Z"
}
```

A los pocos segundos el worker lo toma de Redis y lo pasa a `PROCESADO`. Se puede confirmar con:

```bash
curl -s http://localhost:8080/eventos?limite=5
```

Consultar la analítica:

```bash
curl -i http://localhost:8080/analitica/resumen
```

```json
{
  "total_eventos": 13,
  "latencia_promedio_ms": 80.73,
  "latencia_maxima_ms": 231.5,
  "por_estado": {"pendientes": 0, "procesados": 13},
  "por_severidad": [
    {"severidad": "CRITICAL", "total": 2, "latencia_promedio_ms": 115.75, "latencia_maxima_ms": 231.5},
    {"severidad": "ERROR", "total": 2, "latencia_promedio_ms": 159.7, "latencia_maxima_ms": 176.8},
    {"severidad": "WARN", "total": 5, "latencia_promedio_ms": 82.06, "latencia_maxima_ms": 185.5},
    {"severidad": "INFO", "total": 4, "latencia_promedio_ms": 22.08, "latencia_maxima_ms": 36.1}
  ],
  "por_nodo": [
    {"nodo": "ap-fie-piso3", "total": 3, "latencia_promedio_ms": 115.17, "latencia_maxima_ms": 231.5},
    {"nodo": "firewall-borde", "total": 3, "latencia_promedio_ms": 24.03, "latencia_maxima_ms": 57.9},
    {"nodo": "router-espoch-01", "total": 3, "latencia_promedio_ms": 77.2, "latencia_maxima_ms": 176.8},
    {"nodo": "router-lab-03", "total": 1, "latencia_promedio_ms": 185.5, "latencia_maxima_ms": 185.5},
    {"nodo": "switch-core-02", "total": 3, "latencia_promedio_ms": 71.6, "latencia_maxima_ms": 142.6}
  ]
}
```

El orden de `por_severidad` (de mayor a menor criticidad) y de `por_nodo` (alfabético) es fijo, y las tres consultas se ejecutan dentro de una transacción `REPEATABLE READ`. Por eso, si no hay eventos nuevos, dos llamadas seguidas devuelven exactamente el mismo JSON.

### Validación

`POST /eventos` rechaza con `422` los campos faltantes, los valores fuera de rango y los campos desconocidos. `severidad` solo acepta `INFO`, `WARN`, `ERROR` o `CRITICAL`; `nodo` y `tipo` son etiquetas de hasta 80 y 60 caracteres. Todas las consultas usan parámetros (`%s`), nunca concatenación de texto con la entrada del usuario.

## Persistencia

Los datos viven en el volumen `pgdata`, no dentro del contenedor. Para comprobarlo se puede reiniciar PostgreSQL y volver a consultar:

```bash
docker compose exec -T db psql -U cloud_app -d cloud_db \
  -c "SELECT estado, COUNT(*) FROM eventos GROUP BY estado ORDER BY estado;"

docker compose restart db

# Esperar a que el contenedor vuelva a estar healthy
docker compose ps db

docker compose exec -T db psql -U cloud_app -d cloud_db \
  -c "SELECT id, nodo, estado FROM eventos WHERE nodo = 'router-lab-03';"
```

El evento sigue ahí y la API se recupera sola: abre una conexión nueva por operación, así que no se queda colgada con conexiones muertas que dejó el reinicio.

Para borrar los datos y empezar de cero (incluida la re-ejecución de `init.sql`) hay que eliminar los volúmenes a propósito:

```bash
docker compose down -v
```

## Observabilidad

Los logs de la API y del worker se escriben en `stdout` como una línea JSON por evento:

```bash
docker compose logs --tail=30 api1 api2 worker
```

Ejemplo de una línea de la API:

```json
{"timestamp":"2026-12-30T12:00:05.456Z","nivel":"INFO","servicio":"api","replica":"api1","logger":"api.eventos","mensaje":"evento_encolado","evento_id":13,"nodo":"router-lab-03","tipo":"LATENCIA_ALTA","severidad":"WARN","latencia_ms":185.5,"cola":"cola_eventos"}
```

Y una del worker:

```json
{"timestamp":"2026-12-30T12:00:06.021Z","nivel":"INFO","servicio":"worker","logger":"worker.eventos","mensaje":"evento_procesado","evento_id":13,"nodo":"router-lab-03","tipo":"LATENCIA_ALTA","severidad":"WARN","intento":1}
```

Cada servicio tiene su propio healthcheck:

- **db:** `pg_isready` contra la base y el usuario configurados.
- **redis:** `redis-cli ping`.
- **api1 / api2:** llamada HTTP a `/health`, que a su vez consulta PostgreSQL y Redis. Los sondeos de `/health` no ensucian el log de acceso; si la comprobación falla, se registra un `health_degradado`.
- **worker:** verifica que exista la clave `worker:latido` en Redis. El worker la renueva en cada ciclo con un TTL de 30 segundos.
- **nginx:** `wget` contra `/nginx-health`, un endpoint interno que no pasa por las APIs.

Los arranques están encadenados con `depends_on` y `condition: service_healthy`, y todos los servicios usan `restart: unless-stopped`.

## Variables de entorno

| Variable | Valor por defecto | Uso |
|---|---|---|
| `APP_PORT` | `8080` | Puerto publicado por Nginx en la máquina |
| `POSTGRES_DB` | `cloud_db` | Nombre de la base |
| `POSTGRES_USER` | `cloud_app` | Usuario de PostgreSQL |
| `POSTGRES_PASSWORD` | `cloud_lab_2026` | Contraseña local (cámbiala en `.env` si publicas el repo) |
| `REDIS_QUEUE` | `cola_eventos` | Nombre de la lista que usa Redis como cola |
| `LOG_LEVEL` | `INFO` | Nivel de logs de API y worker |
| `WORKER_HEARTBEAT_KEY` | `worker:latido` | Clave que el healthcheck del worker consulta |
| `WORKER_HEARTBEAT_TTL` | `30` | Segundos de vida del latido del worker |

PostgreSQL y Redis no publican puertos al host: solo Nginx queda expuesto. Es una decisión deliberada para que la base y la cola no queden accesibles desde la red local. Las credenciales por defecto son de laboratorio; para un entorno real habría que moverlas a secretos y añadir autenticación a la API.

## Estructura del repositorio

```text
.
├── docker-compose.yml          # Orquestación de los seis servicios y volúmenes
├── .env.example                # Variables disponibles (copiar a .env si se necesita)
├── db/
│   └── init.sql                # Esquema, restricciones, índices y 12 eventos semilla
├── api/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/
│       ├── main.py             # Rutas, middleware de logs y manejo de errores
│       ├── db.py               # SQL parametrizado y consultas de analítica
│       ├── schemas.py          # Validación con Pydantic
│       ├── config.py           # Lectura de variables de entorno
│       └── logging_config.py   # Formateador JSON
├── worker/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── worker.py               # BLPOP, UPDATE a PROCESADO y latido
├── nginx/
│   └── nginx.conf              # Upstream round-robin y logs JSON
└── evidencias/                 # Capturas reales de la ejecución
```

## Evidencias de ejecución

Las capturas se tomaron sobre la pantalla completa de Windows, con la barra de tareas y el reloj visibles, mientras los comandos se ejecutaban en una terminal real.

1. **Servicios saludables** — `docker compose ps` con los seis contenedores en ejecución.

   ![docker compose ps](evidencias/01_docker_compose_ps.png)

2. **Endpoints** — respuestas HTTP de `/health`, `POST /eventos` y `/analitica/resumen`.

   ![Endpoints HTTP](evidencias/02_endpoints_200_ok.png)

3. **Persistencia** — conteo antes del reinicio de PostgreSQL, `docker compose restart db` y consulta posterior.

   ![Persistencia tras reiniciar la base](evidencias/03_persistencia_reinicio_db.png)

4. **Logs estructurados** — salida de `docker compose logs --tail=30 api1 api2 worker`.

   ![Logs en JSON](evidencias/04_docker_compose_logs.png)

## Solución de problemas

- **`docker info` no conecta dentro de WSL:** abre Docker Desktop, confirma que la integración con Ubuntu está activa y vuelve a probar. Si WSL2 falla con `HCS_E_HYPERV_NOT_INSTALLED`, habilita «Plataforma de máquina virtual» y reinicia Windows.
- **El puerto 8080 está ocupado:** crea un `.env` con `APP_PORT=8081` o detén el proceso que lo esté usando.
- **Cambié `init.sql` y no veo los cambios:** el script solo corre cuando el volumen está vacío. Ejecuta `docker compose down -v` y vuelve a levantar (esto borra los datos).
- **Un evento quedó en `PENDIENTE`:** revisa `docker compose logs worker` y que Redis esté saludable. Si Redis no estaba disponible en el `POST`, la API responde `503` con el `evento_id` que quedó guardado.
- **La API responde `503` justo después de reiniciar la base:** es cuestión de segundos; el healthcheck la marca saludable de nuevo cuando PostgreSQL acepta conexiones.
