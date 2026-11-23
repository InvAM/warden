# Warden · backend

Backend de **Warden**, la plataforma de monitoreo de errores self-hosted de Pattern, compatible con los SDKs
oficiales de Sentry (las aplicaciones solo cambian el DSN). Django 6.1 + Django REST Framework.
El contrato completo con el frontend está en [`../docs/SPEC.md`](../docs/SPEC.md).

## Estructura

```
backend/
  manage.py
  warden/      settings (por variables de entorno), urls, wsgi, utilidades de la API, SPA fallback
  accounts/    usuario personalizado (email como identificador), login con Google / dev-login, /api/me
  orgs/        Organization, Membership, Invitation, Project, ProjectKey, AlertSettings + su API
  ingest/      endpoints Sentry (envelope/store), descompresión, normalización, agrupación, warden_demo
  issues/      Issue, Event + API de issues/eventos
  alerts/      Notification (outbox), envío por email/Slack/webhook, comando warden_worker
  tests/       pytest-django
```

## Puesta en marcha local

Requisitos: Python ≥ 3.12 (en QA: 3.13) y [uv](https://docs.astral.sh/uv/) (o `venv` + `pip`).

```bash
cd backend
uv venv .venv
uv pip install -r requirements-dev.txt      # o: python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt

# Git Bash / Linux / macOS
export DEBUG=true WARDEN_DEV_LOGIN=true
# PowerShell:  $env:DEBUG="true"; $env:WARDEN_DEV_LOGIN="true"

.venv/Scripts/python manage.py migrate          # Linux/macOS: .venv/bin/python
.venv/Scripts/python manage.py warden_demo      # usuario dev@pattern.pe, org "Pattern", proyectos backend y web, ~45 eventos
.venv/Scripts/python manage.py runserver        # http://127.0.0.1:8000
```

- Con `DEBUG=true` y `WARDEN_DEV_LOGIN=true` la pantalla de login muestra un formulario de *dev login*
  (`POST /api/auth/dev-login`); entra con `dev@pattern.pe`.
- Sin `DATABASE_URL` se usa SQLite (`backend/db.sqlite3`).
- En desarrollo el frontend corre con Vite en `:5173` y hace proxy de `/api` a `:8000`. Si existe
  `frontend/dist` (tras `npm run build`), Django lo sirve directamente: los archivos con WhiteNoise y cualquier
  otra ruta que no sea `/api/` devuelve `index.html`. Si no está compilado, se muestra una página que lo indica.
- `warden_demo` es idempotente (los `event_id` son deterministas; reenviar no duplica). `--reset` borra antes los
  issues de los proyectos demo. Fuera de `DEBUG` exige `--force`.
- Admin de Django en `/django-admin/` (crea un superusuario con `manage.py createsuperuser`).

### Worker de alertas y retención

```bash
python manage.py warden_worker          # proceso largo (systemd): envía notificaciones cada 5 s, limpieza diaria
python manage.py warden_worker --once   # procesa la cola y la limpieza una vez y termina (cron / pruebas)
```

Con `DEBUG=true` los emails se imprimen en consola (salvo que se defina `EMAIL_HOST`). Las notificaciones se
reintentan hasta 5 veces con backoff exponencial (30 s, 60 s, 120 s, 240 s); un canal que ya se entregó no se
reenvía en el reintento. La limpieza borra eventos con más de `EVENT_RETENTION_DAYS` días y los issues que quedan
sin eventos.

### Enviar errores reales con un SDK

```python
import sentry_sdk

sentry_sdk.init(dsn="http://<public_key>@localhost:8000/<project_id>")  # DSN en Configuración > Client keys
division = 1 / 0
```

## Variables de entorno

| Variable | Por defecto | Notas |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | solo con `DEBUG=true` hay un valor de desarrollo | **obligatoria** con `DEBUG=false` |
| `DEBUG` | `false` | |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1` | lista separada por comas |
| `CSRF_TRUSTED_ORIGINS` | origen de `WARDEN_PUBLIC_URL` | lista separada por comas |
| `DATABASE_URL` | SQLite en `backend/db.sqlite3` | prod: `postgres://user:pass@127.0.0.1:5432/warden` |
| `WARDEN_PUBLIC_URL` | `http://localhost:8000` | se usa para construir DSNs y enlaces de las alertas |
| `GOOGLE_CLIENT_ID` | vacío | cliente OAuth tipo *Web application* (Google Identity Services) |
| `ALLOWED_EMAIL_DOMAINS` | vacío = cualquiera | p. ej. `pattern.pe`: quién tiene cuenta sin invitación ni dominio de organización (`docs/ACCESS.md`) |
| `WARDEN_MAGIC_LINK` | `false` | entrar con enlace al correo (requiere SMTP); ver también `WARDEN_MAGIC_LINK_TTL_MINUTES`, `_PER_EMAIL_HOUR`, `_PER_IP_HOUR` |
| `WARDEN_OPEN_ORG_CREATION` | `false` | solo desarrollo: cualquiera crea organizaciones (si no, solo los Pattern Admin) |
| `WARDEN_DEV_LOGIN` | `false` | habilita `POST /api/auth/dev-login`; se ignora si `DEBUG` no es `true` |
| `EVENT_RETENTION_DAYS` | `30` | |
| `TRUST_PROXY` | `false` | `true` detrás de nginx: `SECURE_PROXY_SSL_HEADER`, cookies `Secure`, HSTS |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS` | `localhost`, `25`, vacío, vacío, `false` | SMTP para alertas (se configuran como `MAILERS` de Django 6.1) |
| `DEFAULT_FROM_EMAIL` | `warden@localhost` | remitente de las alertas |
| `EMAIL_BACKEND` | consola con `DEBUG`, SMTP sin él | opcional, ruta a un backend de email |
| `SECURE_HSTS_SECONDS` | `31536000` | solo con `TRUST_PROXY=true` |
| `SECURE_HSTS_INCLUDE_SUBDOMAINS` / `SECURE_HSTS_PRELOAD` | `true` / `false` | solo con `TRUST_PROXY=true` |
| `SECURE_SSL_REDIRECT` | `false` | la redirección a HTTPS la hace nginx |
| `WARDEN_CSP` | `true` | cabecera Content-Security-Policy en el HTML del SPA (scripts inline permitidos por hash) |
| `WARDEN_FRONTEND_DIST` | `../frontend/dist` | ruta alternativa del build del frontend |
| `LOG_LEVEL` | `INFO` | nivel de los loggers `warden.*` |

## Tests

```bash
cd backend
.venv/Scripts/python -m pytest            # SQLite en memoria
```

La suite cubre parsing de envelopes (con y sin `length`, varios items, tipos ignorados, gzip/deflate/br, cuerpos
demasiado grandes y bombas de descompresión), autenticación por cabecera/query/DSN del envelope, CORS, agrupación,
regresiones y notificaciones, duplicados, retención, la matriz de permisos de la API, login con Google (mockeado),
filtros/orden/paginación de issues, navegación de eventos, el worker (Slack/webhook mockeados, email `locmem`),
`warden_demo` y una prueba end-to-end con el SDK oficial `sentry_sdk` contra `live_server`.

Para correrla contra PostgreSQL (incluye pruebas de concurrencia que en SQLite se omiten):

```bash
docker run -d --rm --name warden-pg -e POSTGRES_USER=warden -e POSTGRES_PASSWORD=warden -e POSTGRES_DB=warden \
  -p 127.0.0.1:55432:5432 postgres:17
DATABASE_URL=postgres://warden:warden@127.0.0.1:55432/warden .venv/Scripts/python -m pytest
docker stop warden-pg
```

Lint/formato: `.venv/Scripts/ruff check . && .venv/Scripts/ruff format --check .`

## Producción (resumen)

```bash
pip install -r requirements.txt
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py check --deploy
gunicorn warden.wsgi:application --bind 127.0.0.1:8791 --workers 3
python manage.py warden_worker            # servicio aparte
```

Variables mínimas: `DJANGO_SECRET_KEY`, `DATABASE_URL`, `ALLOWED_HOSTS`, `WARDEN_PUBLIC_URL`, `TRUST_PROXY=true`,
`GOOGLE_CLIENT_ID`, `ALLOWED_EMAIL_DOMAINS` y la configuración SMTP. nginx debe permitir cuerpos de al menos 20 MB
(`client_max_body_size 20m`) en `/api/<id>/envelope/` y `/api/<id>/store/` y enviar `X-Forwarded-Proto`.

## Notas de comportamiento

- **Ingesta**: `POST /api/<project_id>/envelope/` y `/store/` (con o sin `/` final), CORS abierto, sin sesión ni
  CSRF. Límites: 20 MB comprimido, 20 MB descomprimido (descompresión en streaming con tope), 1 MB por evento (413).
  Un `event_id` repetido en el mismo proyecto se ignora (responde 200).
- **Datos sensibles**: como Sentry, se filtran (`[Filtered]`) cabeceras `Authorization`/`Cookie`, cookies y
  claves con aspecto de secreto (`password`, `token`, `secret`, `api_key`, …) en `request`, `extra`, variables de
  frames y breadcrumbs. `user.ip_address = "{{auto}}"` se reemplaza por la IP del cliente.
- **Agrupación**: fingerprint del evento (con `{{ default }}`), si no tipo + frames in-app (módulo o archivo
  normalizado + función, sin números de línea ni hashes de bundles), si no el mensaje (plantilla), si no el título.
- **Seguridad de la API**: sesión + CSRF (`X-CSRFToken`) en toda petición no segura, incluido el login. No
  autenticado → 401, no miembro → 404, rol insuficiente → 403. Errores siempre como `{"detail": "..."}` en español.
