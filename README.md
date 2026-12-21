# Warden · by Pattern

[![tests](https://img.shields.io/github/actions/workflow/status/InvAM/warden/ci.yml?branch=main&label=tests&logo=githubactions&logoColor=white)](https://github.com/InvAM/warden/actions/workflows/ci.yml)

Monitoreo de errores propio de Pattern, compatible con los **SDK oficiales de Sentry**: cada aplicación solo cambia su DSN.
Warden recibe los eventos, los agrupa en incidencias, muestra stack traces, breadcrumbs, usuario y contexto, y avisa por correo,
Slack o webhook.

![icono](brand/icon.svg)

## Qué incluye

- Organizaciones, miembros con roles (propietario / admin / miembro) e invitaciones; login con Google limitado a `pattern.pe`.
- Proyectos con DSN (varias claves por proyecto, activables) e instrucciones de instalación por plataforma.
- Ingesta Sentry: `/api/<id>/envelope/` y `/api/<id>/store/` (gzip, deflate, br, chunked), CORS para navegador.
- Agrupación por tipo + frames de tu código (o `fingerprint` propio), regresiones, estados resuelto / ignorado.
- Límite de eventos por minuto por proyecto (`429` + `X-Sentry-Rate-Limits`; el SDK se pausa solo).
- Alertas de nuevo error y regresión (correo, Slack, webhook genérico) con cola persistente y reintentos.
- Retención configurable (`EVENT_RETENTION_DAYS`, 30 días por defecto).
- Interfaz en español con la marca de Pattern, modo claro y oscuro.

Probado con `sentry-sdk` (Python) 2.72, `@sentry/node` 11.7 y `@sentry/browser` 11.7.

## Estructura

| Carpeta | Contenido |
| --- | --- |
| `backend/` | Django 6.1 + DRF, PostgreSQL (SQLite en desarrollo). Ver `backend/README.md`. |
| `frontend/` | React 19 + Vite + TypeScript; se compila a `frontend/dist` y lo sirve Django. |
| `docs/SPEC.md` | Contrato de la API, modelo de datos y protocolo de ingesta. |
| `deploy/qa/` | systemd + nginx + certbot para `warden.patternqa.com`. Ver `deploy/qa/README.md`. |
| `brand/` | Ícono. |

## Desarrollo local

```bash
# backend
cd backend
uv venv .venv && uv pip install -r requirements-dev.txt
export DEBUG=true WARDEN_DEV_LOGIN=true ALLOWED_EMAIL_DOMAINS=pattern.pe
.venv/Scripts/python manage.py migrate          # en macOS/Linux: .venv/bin/python
.venv/Scripts/python manage.py warden_demo      # datos de ejemplo; usuario dev@pattern.pe
.venv/Scripts/python manage.py runserver

# frontend (otra terminal)
cd frontend && npm install && npm run dev       # http://localhost:5173
```

Pruebas: `cd backend && .venv/Scripts/python -m pytest` · `cd frontend && npm run typecheck && npm run build`.

## Conectar una aplicación

```python
import sentry_sdk
sentry_sdk.init(dsn="https://<clave>@warden.patternqa.com/<id>", environment="production", release="mi-app@1.0.0")
```

```js
import * as Sentry from "@sentry/react";
Sentry.init({ dsn: "https://<clave>@warden.patternqa.com/<id>", environment: "production" });
```

## Feedback de usuarios e integraciones (GitHub / Jira)

- **Feedback**: Warden recibe los comentarios de tus usuarios enviados con el widget de feedback del SDK
  (`Sentry.feedbackIntegration()` / `Sentry.captureFeedback()`), con el diálogo de error `Sentry.showReportDialog()`
  (en español por defecto; `lang: "en"` para inglés) y con los *user reports* de los SDKs. Se ven en
  **Proyecto → Feedback** (buscar, filtrar, resolver, archivar) y en el panel «Feedback de usuarios» de cada issue.
- **Integraciones**: en **Organización → Integraciones** un administrador conecta GitHub (token personal) y Jira Cloud
  (sitio + correo + API token). Los tokens se guardan cifrados. Luego, desde cualquier issue, el botón «Issue externo»
  crea un issue en GitHub o Jira con el resumen del error, o enlaza uno existente; su estado aparece en «Enlaces externos».
- **Code mappings**: en **Proyecto → Repositorios** vincula repositorios y define cómo se traducen las rutas del stack
  trace (p. ej. `webpack:///./src/` → `frontend/src/`) para ver «Abrir en GitHub» en cada frame.

Detalles técnicos: `docs/features/feedback.md` y `docs/features/integrations.md`.
## Alertas
- **Reglas de issues** (menú *Alertas* del proyecto): avisan por correo, Slack, Microsoft Teams, Discord o webhook
  cuando aparece un error nuevo, vuelve uno resuelto, reaparece uno ignorado o un issue supera N eventos o usuarios
  en un intervalo. Se pueden filtrar por entorno, nivel, tags, release, antigüedad o tipo de issue, y limitar a un
  aviso por issue cada cierto tiempo. Cada regla tiene *Enviar prueba* y un historial con los issues que la
  dispararon. Los proyectos nuevos traen la regla "Nuevos errores y regresiones" (correo a todos los miembros).
- **Alertas de métricas**: vigilan cada minuto la cantidad de eventos o de usuarios afectados del proyecto (con
  filtro de entorno, nivel o sólo issues sin resolver) y abren incidentes de advertencia o críticos que se resuelven
  solos, con un gráfico de las últimas 24 horas.
- **Filtros de entrada** (Configuración del proyecto): descartan antes de guardarlos los errores de extensiones del
  navegador, localhost, bots, navegadores antiguos y los mensajes, releases, entornos o IPs que elijas. Los eventos
  filtrados no cuentan para el límite por minuto y se muestran en estadísticas de 30 días.
Detalles técnicos: `docs/features/alerting.md`.
## Flujo de trabajo de issues (issues-workflow)
- **Asignación**: asigna un issue a cualquier miembro desde la cabecera («Asignado a») o en lote desde la lista; la
  persona asignada recibe un correo y queda suscrita.
- **Actividad**: pestaña «Actividad» con comentarios (saltos de línea, `código`, bloques y enlaces; editas los tuyos,
  los admins pueden borrar cualquiera) e historial de cambios de estado, asignaciones, regresiones y fusiones.
- **Favoritos y suscripciones**: la estrella marca favoritos (`is:bookmarked`); la campana te suscribe a correos de
  regresiones y comentarios.
- **Fusionar / separar**: selecciona varios issues y «Fusionar»; los eventos futuros de los issues fusionados llegan
  al principal. En «Agrupación» puedes separar fingerprints en un issue nuevo.
- **Búsqueda avanzada**: `is:unresolved assigned:me level:>=warning environment:production browser:Chrome
  firstSeen:-24h timesSeen:>10 !release:1.* "texto con espacios"`; el botón «?» muestra la sintaxis.
- **Búsquedas guardadas**: privadas o para toda la organización (admins), y una búsqueda predeterminada por proyecto.
Detalle técnico y API: `docs/features/issues-workflow.md`.
## Acceso: equipos, auditoría, SSO y SCIM
- **Equipos** (Configuración → Equipos): agrupa personas y asigna proyectos. Con el *acceso abierto* desactivado
  (Configuración → Seguridad) los miembros sólo ven los proyectos de sus equipos; administradores y propietarios ven todo.
  Cada proyecto muestra sus «Equipos con acceso» en su configuración.
- **Auditoría** (administradores): quién invitó, quitó o cambió roles, creó proyectos o claves, cambió alertas, SSO, etc.
- **SSO SAML 2.0** por organización (Google Workspace, Okta, Microsoft Entra ID): los propietarios lo configuran en
  Seguridad; las personas entran con «Entrar con SSO» o `https://warden.patternqa.com/login?org=<organización>`.
  Opcionalmente se puede exigir SSO a miembros y administradores.
- **SCIM 2.0**: el proveedor de identidad crea, desactiva y agrupa usuarios en equipos con un token que sólo se muestra una vez.
Guía completa y pasos por proveedor: `docs/features/access.md`.
- **Pattern administra la plataforma** (`docs/ACCESS.md`): cada cliente es dueño de su organización, Pattern conserva
  acceso de supervisión que el cliente no puede quitar, y los datos que llegan no se pueden editar ni borrar (solo un
  administrador de Pattern elimina organizaciones o purga datos). Roles: Owner, Admin, Developer y Solo lectura;
  personas externas con fecha de vencimiento; dominios propios por organización; entrar con enlace al correo.
## Monitores (crons y uptime)
- **Crons**: cada proyecto tiene la sección *Crons*. Tus tareas programadas reportan con los SDK de Sentry
  (`sentry_sdk.crons.monitor`, `Sentry.withMonitor`, `\Sentry\withMonitor`) o con un simple `curl` a
  `https://warden.patternqa.com/api/<id>/cron/<slug>/<clave>/?status=ok`. Si el SDK envía `monitor_config`, el monitor se
  crea solo. Warden avisa cuando una ejecución no llega a tiempo, falla o se cuelga (timeout), y cuando se recupera.
- **Uptime**: en *Uptime* registras URLs para comprobarlas cada 1, 5, 10, 30 o 60 minutos (código esperado, texto en la
  respuesta, redirecciones, aviso de vencimiento del certificado). Sólo se permiten direcciones públicas salvo que el
  servidor tenga `WARDEN_UPTIME_ALLOW_PRIVATE=true`.
- Las notificaciones (correo a todos o a miembros elegidos, Slack o webhook) se configuran en cada monitor. Detalles
  técnicos en `docs/features/monitors.md`.
## Privacidad
- **Limpieza en el servidor, activa por defecto** en todos los proyectos (nuevos y existentes): antes de guardar cada
  evento Warden reemplaza correos (`[email]`), tarjetas válidas por Luhn (`[tarjeta]`), teléfonos de Perú
  (`[telefono]`), RUC (`[ruc]`) e IPs (`[ip]`); descarta la IP del cliente y `user.email/username/name`, y reemplaza por
  `[filtrado]` el valor de claves como `prompt`, `messages` o `gen_ai.request.messages`. El DNI (8 dígitos) es opcional
  porque confunde ids de pedido y fechas. Agrupación, release, entorno y stack traces no cambian.
- En *Privacidad* (cada proyecto) los administradores activan reglas, editan las claves bloqueadas, crean reglas con
  expresiones regulares y las prueban con «Probar»; todos ven cuántos datos personales se detectaron (30 días).
- **Retención por proyecto** (puede ser menor que `EVENT_RETENTION_DAYS`, nunca mayor) y **purga por fechas**
  (opcionalmente sólo los eventos de un `user.id`), confirmada escribiendo el slug del proyecto y registrada en la auditoría.
- Es la segunda capa: configura también el SDK (`send_default_pii=False`, `include_local_variables=False`,
  `before_send`). La página muestra un ejemplo para Python y JavaScript. Detalles en `docs/features/privacy.md`.

## Trazabilidad, mejoras y mapas de calor
- **Trazabilidad** (menú del proyecto): una sola página con todo lo que corrió (procesos, agentes de IA y errores).
  Eliges una operación y ves ahí mismo su recorrido: qué pasó, cada paso, los errores con su stack trace, la IA, los logs
  y la grabación de la sesión, sin cambiar de página ni abrir ventanas. La antigua página «IA» vive aquí: el filtro
  «IA» muestra el panorama (tokens, modelos, herramientas, agentes, opiniones) y cada ejecución con todo su detalle.
- **Mejoras sugeridas** en cada error: reglas simples de calidad de código (archivo de más de 500 líneas, función muy
  larga, errores silenciados, líneas largas, source maps faltantes…). Con el repositorio de GitHub vinculado se mide el
  archivo real.
- **Mapas de calor**: dónde hace clic la gente, por dónde mueve el cursor, hasta dónde baja y dónde se frustra (clics
  repetidos) en cada página, con los elementos más clicados y las sesiones para ver, sobre las grabaciones de sesión
  de Warden. Para grabar todas las visitas, con o sin error: `replaysSessionSampleRate: 1.0`.
- **Filtro por método HTTP** (GET, POST, DELETE…): en Trazabilidad (selector «Método») y en Issues (filtro «Método
  HTTP», o `http.method:POST` en la búsqueda).
- **Datos de ejemplo** (solo local): `manage.py warden_demo_procesos` agrega procesos de negocio realistas (correctos y
  con error), sus errores y logs, y visitas grabadas a una tienda de ejemplo.
Detalles en `docs/features/traceability.md`.

## Releases y sentry-cli
- Cada evento con `release` crea el release y lo asocia al proyecto. En *Releases* ves por versión los issues nuevos,
  las regresiones, eventos, primer y último evento, commits, autores, deploys por entorno y artefactos; en cada issue,
  los **commits sospechosos** y la acción **«Resolver en el próximo release»**.
- Crea un token en *Organización → Tokens de API* (token de organización para CI; se muestra una sola vez y Warden sólo
  guarda su hash) y usa el `sentry-cli` oficial apuntando a Warden:

```bash
export SENTRY_URL=https://warden.patternqa.com SENTRY_AUTH_TOKEN=<token> SENTRY_ORG=<org> SENTRY_PROJECT=<proyecto>
VERSION=$(sentry-cli releases propose-version)
sentry-cli releases new "$VERSION"
sentry-cli releases set-commits "$VERSION" --auto        # o --commit "org/repo@$GIT_SHA"; en CI usa fetch-depth: 0
sentry-cli releases finalize "$VERSION"
sentry-cli releases deploys "$VERSION" new -e production
# Sólo apps JavaScript: source maps con debug IDs
sentry-cli sourcemaps inject ./dist && sentry-cli sourcemaps upload --release "$VERSION" ./dist
```

- Usa el mismo `VERSION` en el SDK (`sentry_sdk.init(release=...)`). Los stack traces minificados de JavaScript se
  traducen al recibir el evento con los source maps subidos; ProGuard y símbolos nativos (ELF/Mach-O/Breakpad) también.
- Probado con `sentry-cli` 2.58.6 y 3.8.0 (`backend/scripts/check_sentry_cli.sh`). Warden no tiene integración con
  GitHub: `--auto` envía los commits del checkout local. Detalles y límites en `docs/features/releases.md`.
## Grabaciones de sesión
- Reproduce lo que vio el usuario en el navegador antes de un error (rrweb, SDK de JavaScript con
  `Sentry.replayIntegration()`): página **Grabaciones** con duración, URL, errores, entorno, release y navegador, y un
  reproductor con línea de tiempo de clics, navegación, consola, peticiones y errores. Cada error grabado muestra
  «Ver grabación» en el issue.
- **Desactivadas por defecto.** Un administrador debe activar «Aceptar grabaciones de sesión» en *Grabaciones →
  Configuración*; mientras tanto Warden no guarda nada y sólo cuenta los segmentos descartados.
- El contenido de la página depende del enmascarado del SDK (`maskAllText`, `maskAllInputs`, `blockAllMedia`,
  activados por defecto; no los desactives). Warden rechaza por defecto las grabaciones sin enmascarar y aplica las
  reglas de *Privacidad* al evento de la grabación y a la consola, clics, URLs y peticiones grabadas.
- Se guardan comprimidas (~10 KB por minuto en una página sencilla) y se borran con la retención del proyecto.
  Detalles en `docs/features/replays.md`.
## Profiling
- Cada proyecto tiene la sección *Profiling*: qué funciones de tu código consumen el tiempo, a partir de las muestras de
  pila que envían los SDK de Sentry. En Python basta con `traces_sample_rate` y `profile_session_sample_rate=1.0` con
  `profile_lifecycle="trace"` (perfilado continuo) o `profiles_sample_rate=1.0` (perfiles por transacción). Node
  (`@sentry/profiling-node`) funciona con perfilado continuo. Usa tasas menores a 1.0 en producción.
- **Funciones lentas** filtradas por transacción, entorno y release, con el cambio respecto al periodo anterior;
  **Transacciones** con su p75/p95 y un *flame graph* agregado; **Perfiles** por transacción o por trace ID, cada uno
  con su *flame graph* (zoom, búsqueda y selección de hilo). En Python el tiempo es de reloj: las esperas de red (por
  ejemplo, llamadas al LLM) aparecen como tiempo propio de la función que espera.
- Los nombres de transacción, hilos y demás metadatos pasan por la limpieza de *Privacidad*; los perfiles se guardan
  comprimidos 14 días por defecto (`WARDEN_PROFILE_RETENTION_DAYS`) con un tope de 1000 por hora y proyecto
  (`WARDEN_PROFILE_QUOTA_PER_HOUR`). Detalles técnicos en `docs/features/profiling.md`.
## Rendimiento y trazas
- Activa el tracing en el SDK (`sentry_sdk.init(dsn=..., traces_sample_rate=0.2)`; `1.0` en pruebas) y Warden guarda las
  transacciones con su árbol de spans. *Rendimiento* (cada proyecto) muestra p50/p75/p95, throughput, tasa de fallos y
  Apdex por transacción, con un resumen por transacción y los problemas N+1 detectados.
- **Trazas**: la vista *Traza* une en una cascada todas las transacciones con el mismo `trace_id` de los proyectos de la
  organización y marca los errores en su span. Cada error que tenga traza muestra **Ver traza**.
- **IA**: si usas las integraciones de IA del SDK (Anthropic, OpenAI, agentes…), la página *IA* muestra ejecuciones de
  agentes, llamadas a modelos y herramientas, duración, errores y **tokens** de entrada, salida y en caché por modelo,
  herramienta y agente en el tiempo (nunca costos). Filtra por entorno, release o etiqueta (`sentry_sdk.set_tag("store_id", ...)`).
- **Cada ejecución, explicada** (*IA → una ejecución*): *Qué pasó* la cuenta en frases simples; *Cómo pasó* la dibuja
  como un árbol (agente → modelo → herramienta → consultas) con su línea de tiempo, y **Ver cómo pasó** la reproduce
  paso a paso. Cada paso muestra duración, tokens, cómo terminó el modelo y el tiempo hasta la primera palabra.
- **Opiniones**: tu app envía el 👍/👎 o un puntaje de sus usuarios con el trace id
  (`POST https://<warden>/api/<id>/ai/score/`, clave pública del proyecto; el comentario pasa por *Privacidad*), y el
  equipo revisa ejecuciones desde Warden. La página *IA* muestra el % de opiniones positivas y filtra las que tienen 👎.
- **Alertas de IA** (*Alertas → métricas*): ejecuciones fallidas, % de fallas, tokens, duración p95 u opiniones
  negativas, para todo el proyecto o un agente.
- El contenido de prompts y respuestas **se guarda** cuando el SDK lo envía (`send_default_pii=True`) y se ve en
  Trazabilidad, en el detalle de cada paso de IA. Pasa antes por las reglas de privacidad del proyecto (correos,
  tarjetas, teléfonos…). Cada proyecto puede apagarlo en Trazabilidad › IA › «Guardar conversaciones». Las transacciones tienen su
  propio límite por minuto (`WARDEN_TRANSACTION_RATE_LIMIT`, 1000 por defecto) para no afectar el envío de errores, y se
  borran con la misma retención que los eventos. Detalles en `docs/features/performance.md`.

## Logs
- Guarda y busca los logs de tus apps y servidores en Warden (sin herramientas externas). Formas de enviarlos, todas con
  la clave pública del proyecto:
  - **SDK de Sentry**: `sentry_sdk.init(dsn=..., enable_logs=True)` y `sentry_sdk.logger.info(...)` o el `logging` de Python;
    en JavaScript `enableLogs: true`. Los logs quedan unidos a la traza activa.
  - **Agente de Warden** para servidores (`agent/`): un archivo de Python sin dependencias que lee los logs de nginx de cada
    vhost, los servicios systemd (journald) y las carpetas de logs de las apps, sigue las rotaciones, retoma donde quedó y
    guarda en disco lo que no pudo enviar. Se descarga del propio Warden (`https://<warden>/agent/warden_agent.py`) y se
    instala con comandos de una línea; guía en `agent/README.md`.
  - **OpenTelemetry**: `https://<warden>/otlp/v1/logs` con `Authorization: Bearer <clave>`. Otras herramientas (Fluent Bit,
    Vector, OpenTelemetry Collector) pueden enviar al endpoint compatible con Loki `https://<warden>/loki/api/v1/push`
    (usuario = id del proyecto, contraseña = clave pública).
- La página *Logs* de cada proyecto tiene consulta LogQL (`{app="api"} |= "error" | json | status >= 500`), filtros por
  etiqueta, nivel y texto, histograma por nivel, contexto de cada línea, enlace a la traza y *live tail*. *Enviar logs y
  uso* trae los snippets del SDK, los pasos para instalar el agente con un **generador de su configuración** (id, clave y
  URL ya puestos; eliges vhost de nginx, unidades systemd y carpeta de logs) y el consumo del día.
- Antes de guardarse, los logs pasan por los filtros de privacidad del proyecto (correos, tarjetas, teléfonos, IPs…).
  Retención propia (`WARDEN_LOG_RETENTION_DAYS`, 14 días), cuota diaria, límite por minuto y de streams por proyecto.
  Detalles en `docs/features/logs.md`.

## Servidores
- El mismo **agente de Warden** (1.1) envía cada 15 s el rendimiento de cada servidor: CPU, memoria, carga, discos (uso,
  lectura/escritura), red, procesos. Y por proyecto: CPU y memoria de sus servicios systemd (con su estado y reinicios),
  peticiones por minuto, errores 5xx y tiempo de respuesta de su sitio (del access log de nginx), tamaño de sus carpetas
  y, opcional, de su base PostgreSQL. Sin Grafana ni Prometheus.
- *Servidores* (menú de la organización): una tarjeta por servidor con su semáforo (bien / atención / crítico / sin
  datos), CPU, memoria y disco, y los proyectos que corre; el detalle tiene gráficos de 1 h a 30 días, discos, red y el
  uso de cada proyecto. La pestaña *Servidor* de cada proyecto muestra solo lo suyo, pensado también para líderes que no
  son del equipo técnico.
- Alertas editables (*Servidores → Alertas*): CPU o memoria altas sostenidas, disco casi lleno, servicio caído o
  reiniciado, servidor sin datos, porcentaje de 5xx; avisan por correo (por defecto a los administradores), Slack,
  Teams, Discord o webhook.
- Retención: datos por minuto 7 días, resúmenes por hora 90 días (configurable por organización). Detalles en
  `docs/features/servers.md`; instalación en `agent/README.md`.
