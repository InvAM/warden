# warden-agent

El agente de Warden para servidores: lee **archivos de log** (nginx, logs de tus apps) y el **journal de systemd**
(tus servicios) y los envía a Warden, donde se guardan y se consultan en la página *Logs* de cada proyecto. Desde la
versión 1.1 también envía **métricas de rendimiento**: CPU, memoria, discos y red del servidor, y lo que usa cada
proyecto (sus servicios systemd, peticiones por minuto de su sitio, tamaño de sus carpetas). Se ven en *Servidores* y en
la pestaña *Servidor* de cada proyecto, con alertas. No necesitas Grafana ni ninguna otra herramienta.

- Un solo archivo (`warden_agent.py`), **solo biblioteca estándar de Python ≥ 3.11**: corre con el `python3` del
  sistema (Debian 13 trae 3.13), sin pip ni venv.
- Sigue archivos como `tail -F`: detecta rotaciones (renombrar + crear, `copytruncate`), archivos nuevos que coinciden
  con un patrón, y retoma donde quedó tras un reinicio.
- Lee el journal con `journalctl` (unidades que elijas) y guarda su cursor.
- Envía en lotes comprimidos (gzip) a `POST <warden>/loki/api/v1/push` con la clave pública del proyecto; reintenta
  con espera exponencial si Warden no responde, y guarda en disco (spool acotado) lo que no pudo enviar.
- Une las trazas de Python (tracebacks) en un solo registro, detecta el nivel (ERROR, WARN…), extrae status/método/ruta
  de los access logs de nginx y puede ocultar datos sensibles antes de enviarlos.

Lo más fácil: en Warden, abre **Logs → Enviar logs y uso** del proyecto, panel **Agente de servidor: logs y métricas**.
Ahí está el generador de configuración con el id y la clave del proyecto ya puestos, y los comandos de instalación
listos para copiar.

## Instalación (servidor de QA, Debian 13)

Todos los comandos son de **una línea** (los bloques multilínea se rompen al pegarlos en ese servidor). Cambia
`https://warden.patternqa.com` si usas otro Warden. El agente, el ejemplo y la unidad se descargan del propio Warden
(no hace falta clonar el repo privado).

1. Descargar el agente:

   ```bash
   sudo install -d -m 755 /opt/warden-agent /etc/warden-agent && sudo curl -fsSL https://warden.patternqa.com/agent/warden_agent.py -o /opt/warden-agent/warden_agent.py && sudo chmod 755 /opt/warden-agent/warden_agent.py && python3 /opt/warden-agent/warden_agent.py --version
   ```

2. Crear el usuario del agente (sin login; grupos para leer `/var/log/nginx`, el journal y los logs de las apps):

   ```bash
   id warden-agent >/dev/null 2>&1 || sudo useradd --system --home-dir /var/lib/warden-agent --no-create-home --shell /usr/sbin/nologin --groups adm,systemd-journal,www-data warden-agent
   ```

3. Escribir la configuración: copia el comando `printf … | sudo tee /etc/warden-agent/config.toml` que genera la página
   *Enviar logs y uso* (o parte de [`warden-agent.example.toml`](warden-agent.example.toml):
   `sudo curl -fsSL https://warden.patternqa.com/agent/warden-agent.example.toml -o /etc/warden-agent/config.toml` y
   edítalo con `sudo nano`). Luego protégela, porque contiene claves:

   ```bash
   sudo chown warden-agent:warden-agent /etc/warden-agent/config.toml && sudo chmod 600 /etc/warden-agent/config.toml
   ```

4. Verificar (configuración, clave contra Warden, permisos de lectura de cada fuente):

   ```bash
   sudo install -d -o warden-agent -g warden-agent -m 700 /var/lib/warden-agent && sudo -u warden-agent python3 /opt/warden-agent/warden_agent.py --config /etc/warden-agent/config.toml --check
   ```

   Debe terminar con `Todo listo.` Cada línea dice `OK`, `AVISO` (p. ej. un archivo que aún no existe) o `ERROR`.

5. Instalar y arrancar el servicio:

   ```bash
   sudo curl -fsSL https://warden.patternqa.com/agent/warden-agent.service -o /etc/systemd/system/warden-agent.service && sudo systemctl daemon-reload && sudo systemctl enable --now warden-agent && systemctl status warden-agent --no-pager
   ```

6. Ver lo que hace: `journalctl -u warden-agent -f` (cada 5 minutos escribe `leídas=… enviadas=… pendientes=…`).
   En Warden: página *Logs* del proyecto, p. ej. `{source="nginx"} |= " 502 "` o `{unit="warden-web.service"}`.

**Actualizar**: repite el paso 1 y `sudo systemctl restart warden-agent`. La versión servida está en
`https://warden.patternqa.com/agent/version` (y en la cabecera `X-Warden-Agent-Version`, con su SHA-256).

**De 1.0 a 1.1 (métricas)**: basta con el paso 1, el paso 4 (`--check`) y reiniciar. Con una configuración de 1.0 las
métricas quedan activas solas: las del servidor viajan con el primer proyecto, y las de cada proyecto toman las
unidades de sus fuentes `journald` y las peticiones de sus fuentes `nginx_combined`. Para medir también carpetas o
bases de datos, agrega `[projects.metrics]` (abajo). Warden tiene que estar actualizado (si no, el agente avisa
`Warden no recibe métricas (404)` y sigue enviando logs).

**Cambiar la configuración**: edita `/etc/warden-agent/config.toml`, corre `--check` (paso 4) y
`sudo systemctl restart warden-agent`.

**Desinstalar**: `sudo systemctl disable --now warden-agent && sudo rm -rf /etc/systemd/system/warden-agent.service /opt/warden-agent /etc/warden-agent /var/lib/warden-agent && sudo userdel warden-agent`

## Qué enviar de cada proyecto del servidor

En el servidor de QA cada proyecto vive en `/var/www/html/<proyecto>`, corre como servicios systemd y tiene un vhost
de nginx. Por cada proyecto agrega un bloque `[[projects]]` con el DSN de **su** proyecto en Warden y estas fuentes:

| Qué | Fuente | Ejemplo |
| --- | --- | --- |
| Access log del vhost | `type = "file"`, `parser = "nginx_combined"` | `paths = ["/var/log/nginx/tienda.access.log"]` |
| Error log del vhost | `type = "file"`, `parser = "nginx_error"` | `paths = ["/var/log/nginx/tienda.error.log"]` |
| Servicios systemd | `type = "journald"` | `units = ["tienda-web.service", "tienda-worker.service"]` |
| Carpeta de logs de la app | `type = "file"` (+ `multiline = true` si es Python) | `paths = ["/var/www/html/tienda/logs/*.log"]` |

**Logs propios por vhost**: si el vhost no tiene `access_log` propio, nginx escribe todo en `/var/log/nginx/access.log`
(mezclado con los demás sitios). Para separarlos, agrega al bloque `server` del vhost (ejemplo para Warden):

```bash
grep -q warden.access.log /etc/nginx/sites-available/warden || sudo sed -i 's|server_name warden.patternqa.com;|server_name warden.patternqa.com;\n    access_log /var/log/nginx/warden.access.log;\n    error_log /var/log/nginx/warden.error.log warn;|' /etc/nginx/sites-available/warden && sudo nginx -t && sudo systemctl reload nginx
```

El logrotate de nginx de Debian (`/var/log/nginx/*.log`) ya rota esos archivos; el agente sigue la rotación solo.

**Servicios que escriben a stdout** (gunicorn, `manage.py`…): su salida ya está en el journal; usa una fuente
`journald` con sus unidades. Cada línea lleva la etiqueta `unit`.

Ejemplo completo para el propio Warden: [`warden-agent.example.toml`](warden-agent.example.toml).

## Métricas de rendimiento

Cada `interval` segundos (15) el agente mide y envía a `POST <warden>/agent/v1/metrics` (misma clave que los logs):

| Qué | De dónde | Se ve en |
| --- | --- | --- |
| CPU (aplicaciones, sistema, espera de disco, *steal*), carga, memoria y swap, procesos, archivos abiertos | `/proc` | *Servidores* |
| Uso de cada disco montado (sin `tmpfs`, `overlay`, `squashfs`…), lectura/escritura y % ocupado de cada disco, red por interfaz | `/proc`, `statvfs` | *Servidores* → servidor |
| CPU (en % del servidor), memoria, disco y procesos de cada servicio del proyecto; estado, reinicios y desde cuándo corre | cgroup de la unidad (`/sys/fs/cgroup/system.slice/<unidad>/`) y `systemctl show` | pestaña *Servidor* del proyecto |
| Peticiones por minuto, 2xx/3xx/4xx/5xx, bytes y tiempo de respuesta (mediana, p95, máximo) | las líneas del access log que el agente ya lee (`parser = "nginx_combined"`) | pestaña *Servidor* |
| Tamaño de carpetas (cada 10 min, acotado) | `paths` de `[projects.metrics]` | pestaña *Servidor* |
| Tamaño, conexiones y transacciones de bases PostgreSQL (opcional) | `psql` | pestaña *Servidor* |

Las métricas del servidor se envían **una vez por servidor**, con el proyecto `host_project` (por defecto, el primero
con métricas). El nombre del servidor en Warden es `host_name`, si no la etiqueta `host` de `[labels]`, si no el
hostname.

Por proyecto (todo opcional; sin `[projects.metrics]` se usan las unidades de sus fuentes `journald`):

```toml
[[projects]]
name = "tienda"
dsn = "https://<clave>@warden.patternqa.com/3"

  [projects.metrics]
  units = ["tienda-web.service", "tienda-worker.service"]   # o patrones: "tienda-*"
  nginx_vhost = "tienda.patternqa.com"                       # nombre del sitio en las métricas de peticiones
  paths = ["/var/www/html/tienda"]                           # carpetas cuyo tamaño se mide
  databases = ["tienda"]                                     # requiere [metrics.postgres]
  # enabled = false                                          # sin métricas para este proyecto
```

**Tiempo de respuesta en nginx**: el formato `combined` no trae la duración. Agrega este formato una vez en
`/etc/nginx/nginx.conf`, dentro de `http { }`:

```nginx
log_format warden '$remote_addr - $remote_user [$time_local] "$request" $status $body_bytes_sent '
                  '"$http_referer" "$http_user_agent" rt=$request_time urt=$upstream_response_time';
```

y úsalo en el vhost: `access_log /var/log/nginx/<sitio>.access.log warden;`. Lo más simple es crear un archivo
`/etc/nginx/conf.d/warden-log-format.conf` (se incluye dentro de `http { }` en Debian) con esa línea `log_format` y luego
`sudo nginx -t && sudo systemctl reload nginx`. El parser `nginx_combined` sigue funcionando con ese formato (lee `rt=`)
y agrega `request_time` a cada línea (en *Logs*: `| request_time > 1`).

**PostgreSQL** (opcional): el agente ejecuta `psql` con el usuario del sistema `warden-agent`. Crea un rol que solo lea
estadísticas (`pg_monitor`) con contraseña en `/var/lib/warden-agent/.pgpass` (dueño `warden-agent`, `chmod 600`;
formato `127.0.0.1:5432:*:warden-agent:<contraseña>`) y en la configuración:

```toml
[metrics.postgres]
enabled = true
command = ["psql", "-h", "127.0.0.1", "-p", "5432", "-U", "warden-agent", "-d", "postgres"]
```

`psql` busca `~/.pgpass`, y el servicio corre con `HOME=/var/lib/warden-agent`. Para otro puerto o servidor, cambia
`-h` y `-p`.

## Referencia de configuración (TOML)

Al inicio del archivo:

| Clave | Por defecto | |
| --- | --- | --- |
| `url` | — | URL de Warden (`https://warden.patternqa.com`). Puede ir en cada proyecto o salir de su `dsn`. |
| `state_dir` | `/var/lib/warden-agent` | posiciones (`state.json`) y spool |
| `poll_interval` | `0.5` | segundos entre lecturas de archivos (sin bucles activos) |
| `stats_interval` | `300` | cada cuántos segundos escribe estadísticas en su log |
| `log_level` | `info` | `debug`, `info`, `warning`, `error` (o `--log-level`) |
| `[labels]` | — | etiquetas para todas las líneas, p. ej. `host = "qa-ec2"`, `env = "qa"` |

`[delivery]`:

| Clave | Por defecto | |
| --- | --- | --- |
| `batch_max_lines` / `batch_max_bytes` / `batch_max_wait` | `1000` / `1048576` / `2.0` | un lote sale al cumplirse lo primero |
| `timeout` | `15` | segundos por petición |
| `backoff_base` / `backoff_max` | `0.5` / `60` | espera entre reintentos: exponencial con jitter; se respeta `Retry-After` |
| `queue_max_mb` | `16` | lotes comprimidos en memoria por proyecto |
| `spool` / `spool_max_mb` | `true` / `100` | lo que no se pudo enviar (o excede la memoria) va a disco; lleno → se descarta lo más antiguo |
| `shutdown_timeout` | `10` | al detener el servicio, segundos para vaciar la cola (lo que quede va al spool) |
| `once_max_attempts` | `4` | intentos por lote con `--once` |

`[files]`: `rotate_wait` (`2.0` s que se sigue leyendo el archivo viejo tras una rotación) y `glob_interval` (`2.0` s
entre búsquedas de archivos nuevos).

`[metrics]`:

| Clave | Por defecto | |
| --- | --- | --- |
| `enabled` | `true` | `false`: el agente solo envía logs (como 1.0) |
| `interval` | `15` | segundos entre mediciones (mínimo 5) |
| `host` | `true` | métricas del servidor completo |
| `host_project` | el primero | proyecto (`name`) que lleva las métricas del servidor |
| `host_name` | etiqueta `host` o hostname | nombre del servidor en Warden |
| `exclude_fs` | `tmpfs`, `overlay`, `squashfs`, `proc`… | tipos de sistema de archivos que no son discos |
| `du_interval` / `du_max_entries` / `du_max_seconds` | `600` / `200000` / `5` | tamaño de carpetas: cada cuánto y hasta dónde contar |
| `systemctl` | `["systemctl"]` | comando para el estado de los servicios |
| `queue_max_mb` / `spool` / `spool_max_mb` | `2` / `true` / `10` | memoria y disco propios de las métricas (más chicos que los de logs: ante una caída larga se pierden métricas antes que logs) |
| `[metrics.postgres]` | `enabled = false` | `command`: el `psql` a usar (ver arriba) |

`[projects.metrics]`: `units`, `nginx_vhost`, `paths`, `databases`, `enabled` (ver *Métricas de rendimiento*).
Un proyecto puede tener solo métricas (sin `[[projects.sources]]`).

`[[projects]]`: `name` (nombre corto, se usa en el estado y el spool), `dsn` **o** `project_id` + `public_key`,
opcional `url`, `labels` y una lista de `[[projects.sources]]`.

Cada fuente:

| Clave | Tipos | |
| --- | --- | --- |
| `type` | — | `file` o `journald` |
| `name` | — | único en el proyecto (por defecto `file-1`…). Es la etiqueta `source` si no defines otra. |
| `labels` | ambos | etiquetas del stream: `app`, `source`, `service`… (**baja cardinalidad**, nunca ids de usuario o request) |
| `parser` | ambos | `nginx_combined` (status, method, path sin query string, bytes; 5xx = error, 4xx = warn), `nginx_error`, `json`, `logfmt` (nivel y trace_id), o `none` |
| `detect_level` | ambos | `true`: busca `level=error`, `[warn]`, o palabras ERROR/WARN/INFO/DEBUG… |
| `redact` | ambos | lista de regex que se reemplazan por `[REDACTED]` antes de enviar (o `{ pattern = "…", replace = "…" }`) |
| `max_line_bytes` | ambos | `16384`; las líneas más largas se cortan (`truncated = "true"`) |
| `from_beginning` | ambos | `false`: la primera vez solo lo nuevo. `true`: todo lo que ya existe |
| `paths` | file | rutas absolutas o patrones glob (`*`, `**`) |
| `exclude` | file | patrones a ignorar (por defecto `*.gz`, `*.zip`, `*.bz2`, `*.xz`, `*.zst`, `*.lz4`, `*.tmp`) |
| `multiline` | file | `true`: líneas que empiezan con espacio, tracebacks de Python y la línea final `XError: …` se unen al registro anterior. O `{ start = "^\\d{4}-\\d{2}-\\d{2}", max_lines = 500, timeout = 1.5 }`: una línea que coincide con `start` empieza un registro |
| `encoding` | file | `utf-8` (bytes inválidos se reemplazan) |
| `units` | journald | unidades systemd (`warden-web.service`; también patrones como `tienda-*`) |
| `journalctl` | journald | comando (por defecto `journalctl`) |

Cada línea se envía con las etiquetas globales + del proyecto + de la fuente (y `unit` en journald), y metadatos
(`level`, `filename`, `status`…) que en Warden se filtran con `| status >= 500` o `| filename =~ ".*error.*"`.
El nivel lo usa Warden para la columna de severidad. Las claves públicas configuradas nunca salen en los logs: si una
app las escribe, se reemplazan por `[REDACTED]`.

## Entrega: qué garantiza y qué no

- **Al menos una vez** (*at-least-once*): las posiciones (archivo, inodo, offset; cursor de journald) se guardan en
  `state.json` (escritura atómica) **solo después** de que Warden aceptó el lote o de que quedó en el spool, y en el
  orden de los lotes. Si el agente o el servidor se caen, al volver se reenvían los últimos lotes no confirmados:
  puede haber algún duplicado, no pérdidas.
- Warden caído o con 429/5xx: reintentos con espera exponencial (0,5 s → 60 s) con jitter; con `Retry-After` se espera
  lo indicado. Los lotes pasan al spool en disco (máx. `spool_max_mb`), así la memoria no crece; al volver Warden se
  envía primero lo más antiguo.
- Errores 4xx distintos de 429 (clave inválida 401, formato 400, 413…) no se reintentan: se registran y ese lote se
  descarta (cuenta como `rechazadas`). Corrige la configuración y reinicia.
- Spool lleno: se borra lo más antiguo (`descartadas`). Sin spool (`spool = false`) el agente deja de leer mientras
  Warden no responde y retoma después desde su posición (los archivos son el buffer; si rotan y se borran antes, eso se
  pierde).
- Al detener el servicio (SIGTERM) envía lo pendiente durante `shutdown_timeout`; lo que no alcance va al spool. Un
  registro multilínea a medio leer se vuelve a leer al arrancar.
- `--once` lee lo disponible, lo envía y termina (código 1 si algo no se pudo entregar). Útil para pruebas o cron.
- Rotación: renombrar + crear (logrotate por defecto) sin pérdidas: el agente termina de leer el archivo viejo
  (`rotate_wait`) antes de pasar al nuevo, aunque la rotación ocurra con el agente detenido (lo busca por inodo en la
  misma carpeta). `copytruncate`: se detecta por tamaño y por la huella de los primeros 64 bytes; lo escrito entre la
  copia y el truncado lo pierde cualquier lector (limitación de `copytruncate`).

## Seguridad

- `config.toml` tiene claves de proyecto: dueño `warden-agent`, `chmod 600` (`--check` avisa si otros pueden leerlo).
  Las claves son las públicas del DSN (solo permiten **enviar** datos a ese proyecto), pero igual no deben circular.
- El servicio corre como `warden-agent` (no root) con `SupplementaryGroups=adm systemd-journal www-data` para leer
  `/var/log/nginx`, el journal y `/var/www/html/*/logs`. Endurecido: `NoNewPrivileges`, `ProtectSystem=strict` (todo
  el disco de solo lectura salvo `/var/lib/warden-agent`), `ProtectHome=read-only`, `PrivateTmp`, `PrivateDevices`,
  sin capabilities, `MemoryMax=256M`, `CPUQuota=50%`. Ninguna de estas opciones impide **leer** `/var/log` ni
  `/var/www/html`.
- Métricas: lee `/proc` y `/sys/fs/cgroup` (solo lectura, `ProtectControlGroups` lo permite) y consulta
  `systemctl show` por D-Bus, sin privilegios. El tamaño de carpetas necesita permiso de lectura en ellas (grupo
  `www-data`).
- Si los logs de una app pertenecen a otro grupo, agrégalo: `sudo usermod -aG <grupo> warden-agent` y añádelo en
  `SupplementaryGroups` (o `sudo systemctl edit warden-agent`).
- Warden además pasa cada línea por los filtros de privacidad del proyecto (correos, tarjetas, teléfonos, IPs…);
  `redact` es para lo que solo tú sabes que es sensible.

## Solución de problemas

| Síntoma | Causa y solución |
| --- | --- |
| `--check`: `ERROR … 401` | Clave pública equivocada o desactivada. Cópiala de *Enviar logs y uso*. |
| `--check`: `no se pudo conectar` | URL mal escrita, DNS o firewall. Prueba `curl -sI https://warden.patternqa.com/loki/ready`. |
| `Warden redirige a …` | Usa `https://` en `url`. |
| `AVISO … sin permiso de lectura` | El usuario no está en el grupo del archivo: `ls -l <archivo>`, `sudo usermod -aG <grupo> warden-agent` y reinicia. |
| `AVISO … sin entradas para …` (journald) | Nombre de unidad mal escrito (`systemctl list-units '*web*'`) o falta el grupo `systemd-journal`. |
| No llegan líneas de un archivo que ya existía | Por defecto solo se envía lo nuevo. Usa `from_beginning = true` (antes del primer arranque) o borra su entrada de `state.json`. |
| `HTTP 429` en el log del agente | Límite por minuto del proyecto en Warden (*Enviar logs y uso → Retención y límites*). El agente espera y reintenta. |
| Líneas `descartadas` | Spool lleno durante una caída larga: sube `spool_max_mb`. |
| Ver qué hace en detalle | `sudo systemctl stop warden-agent && sudo -u warden-agent python3 /opt/warden-agent/warden_agent.py --config /etc/warden-agent/config.toml --log-level debug` |
| `Warden no recibe métricas (404)` | Warden aún sin la versión con *Servidores*: actualízalo. Los logs siguen llegando. |
| `--check`: `… sin cgroup` | La unidad no corre, o el servidor usa cgroup v1 sin ese controlador; el estado del servicio igual se envía. |
| `--check`: `ninguna unidad en ejecución coincide` | Un patrón (`tienda-*`) solo encuentra unidades en marcha: `systemctl list-units 'tienda-*'`. |
| Sin tiempo de respuesta en la pestaña *Servidor* | El `log_format` del vhost no tiene `$request_time`: usa el formato `warden` (arriba). |
| Peticiones de otros sitios en un proyecto | El vhost escribe en el `access.log` compartido: dale su propio `access_log`. |
| Empezar de cero | `sudo systemctl stop warden-agent && sudo rm -rf /var/lib/warden-agent/* && sudo systemctl start warden-agent` |

## Límites

- Fuentes: archivos y journald. No lee syslog por red ni contenedores Docker (sus logs están en el journal si Docker
  usa el driver `journald`).
- La hora de cada línea de archivo es la de lectura (normalmente milisegundos después de escribirse); en journald es la
  del journal. Al leer archivos viejos con `from_beginning` todas llevan la hora de lectura.
- Hasta 512 archivos por fuente; parsers sencillos (nivel, status, ruta, trace_id): el resto se extrae al consultar con
  `| json` / `| logfmt` en Warden.
- Un archivo de configuración por agente; para recargarla hay que reiniciar el servicio.
- Las mismas cuotas de Warden aplican (líneas por minuto, cuota diaria, streams por proyecto).
- Métricas: solo Linux (`/proc`, cgroups v2; con v1, sin disco por servicio). Un pico de menos de 15 s no se ve. Las
  peticiones de líneas de nginx leídas con más de 15 minutos de atraso no se cuentan. El tamaño de carpetas muy grandes
  queda parcial (límites `du_max_*`).

## Diseño (para quien lo modifique)

`Source.poll()` → `Record` → `LokiSink` (un `Batcher` y un hilo `Shipper` por proyecto) → `POST /loki/api/v1/push`.
`CommitTracker` aplica las posiciones al `State` en el orden de los lotes, cuando cada lote quedó resuelto. El
protocolo es el push de Loki (JSON + gzip), así que el agente también puede apuntar a cualquier endpoint compatible.

**Métricas**: un hilo `MetricsCollector` mide cada `interval` (`HostCollector`: `/proc`; `ProjectCollector`: cgroups,
`systemctl show`, tamaño de carpetas, `psql`) y deja las muestras en el `MetricsSource` de cada proyecto; el bucle
principal además pasa las líneas de nginx a `NginxStats` (contadores por minuto). `MetricsSource.poll()` →
`MetricsSink` → su propio `Shipper` (cola y spool más chicos, descarta lo más antiguo) → `POST /agent/v1/metrics`.

Pruebas: `backend/tests/test_agent_*.py` (las corre el pytest del backend; incluyen pruebas de punta a punta del
agente real contra un Warden en vivo, para logs y métricas; las de métricas usan un árbol `/proc` + cgroup de prueba).
