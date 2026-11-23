# Warden en el EC2 de QA (patternqa.com)

Mismo patrón que el resto de proyectos del servidor: código en `/var/www/html`, servicios **systemd**
(`User=admin`, `Group=www-data`, escuchan solo en `127.0.0.1`), vhost **nginx** y certificado **certbot --nginx**.
Independiente de Freeman: otro subdominio, otros servicios, otra base de datos.

| Qué | Valor |
| --- | --- |
| URL | `https://warden.patternqa.com` (el comodín `*.patternqa.com` ya apunta al servidor) |
| Código | `/var/www/html/warden` (clon del repo, rama `main`) |
| Web + ingesta | `warden-web.service` → gunicorn en `127.0.0.1:8791` |
| Alertas + retención | `warden-worker.service` (`manage.py warden_worker`) |
| Base de datos | PostgreSQL (base `warden`, usuario `warden`) en el Postgres que ya existe |
| Python | `python3` del sistema (Debian 13 → 3.13) en un venv `backend/venv` |
| Node (solo para compilar el frontend) | `/home/admin/.nvm/versions/node/v22.22.2/bin` |
| Logs | `journalctl -u warden-web -f` · `journalctl -u warden-worker -f` |

> Todos los comandos son de **una sola línea** a propósito: pegar bloques multilínea en la terminal rompió los heredocs la vez anterior.

## 0. Google: cliente OAuth tipo "Aplicación web"

Distinto del de Freeman (aquel es "App de escritorio"). En Google Cloud Console → **APIs y servicios → Credenciales → Crear
credenciales → ID de cliente de OAuth → Aplicación web**:

- **Orígenes de JavaScript autorizados:** `https://warden.patternqa.com` (y para desarrollo local `http://localhost:5173` y `http://localhost:8090`).
- **URIs de redireccionamiento:** ninguno (Warden usa el botón de Google Identity Services, no redirecciones).
- Solo hace falta el **Client ID**; el secreto no se usa.

## 1. Clonar (como `admin`)

El repo es privado: una deploy key de solo lectura, como con Freeman pero con su propio alias de host.

```bash
sudo -iu admin bash -c 'ssh-keygen -q -t ed25519 -f ~/.ssh/warden_deploy -N "" -C warden-ec2-qa; printf "\nHost github-warden\n  HostName github.com\n  User git\n  IdentityFile ~/.ssh/warden_deploy\n  IdentitiesOnly yes\n" >> ~/.ssh/config; cat ~/.ssh/warden_deploy.pub'
```

Agrega esa clave pública en GitHub → repo `warden` → **Settings → Deploy keys** (sin "Allow write access"). Luego:

```bash
sudo -iu admin git clone git@github-warden:Pattern-pe/warden.git /var/www/html/warden
```

## 2. Base de datos (como root)

Mira qué cluster de Postgres usar (`pg_lsclusters`); abajo se asume el del puerto **5432**. Genera una contraseña y crea usuario y base:

```bash
WPASS=$(openssl rand -hex 24); echo "$WPASS" > /root/warden-db-pass; chmod 600 /root/warden-db-pass
sudo -u postgres psql -p 5432 -c "CREATE ROLE warden LOGIN PASSWORD '$WPASS';" -c "CREATE DATABASE warden OWNER warden;"
```

## 3. `.env` (como root)

```bash
printf '%s\n' "DEBUG=false" "DJANGO_SECRET_KEY=$(openssl rand -hex 32)" "ALLOWED_HOSTS=warden.patternqa.com,127.0.0.1,localhost" "WARDEN_PUBLIC_URL=https://warden.patternqa.com" "DATABASE_URL=postgres://warden:$(cat /root/warden-db-pass)@127.0.0.1:5432/warden" "TRUST_PROXY=true" "ALLOWED_EMAIL_DOMAINS=pattern.pe" "EVENT_RETENTION_DAYS=30" "AUDIT_LOG_RETENTION_DAYS=365" "WARDEN_ENCRYPTION_KEY=$(openssl rand -hex 32)" "WARDEN_DEFAULT_RATE_LIMIT=600" "DEFAULT_FROM_EMAIL=warden@patternqa.com" "EMAIL_HOST=127.0.0.1" "EMAIL_PORT=25" > /var/www/html/warden/backend/.env
chown admin:admin /var/www/html/warden/backend/.env && chmod 600 /var/www/html/warden/backend/.env
```

Añade el Client ID web de Google (paso 0), cambiando el valor:

```bash
echo "GOOGLE_CLIENT_ID=XXXXXXXX.apps.googleusercontent.com" >> /var/www/html/warden/backend/.env
```

Revisa solo los nombres (sin valores): `sed 's/=.*/=…/' /var/www/html/warden/backend/.env`

`WARDEN_ENCRYPTION_KEY` cifra los tokens de GitHub/Jira guardados: no la cambies sin rotarla (ver
`docs/features/integrations.md`).

> El correo usa el exim local del servidor (`127.0.0.1:25`). Si no entrega fuera, cambia `EMAIL_HOST/PORT/EMAIL_HOST_USER/EMAIL_HOST_PASSWORD/EMAIL_USE_TLS` por un SMTP real (SES, Google Workspace…). Slack y webhooks funcionan igual.

## 4. Compilar e instalar (como `admin`)

```bash
sudo -iu admin bash -c 'export PATH=/home/admin/.nvm/versions/node/v22.22.2/bin:$PATH; cd /var/www/html/warden/frontend && npm ci --no-audit --no-fund && npm run build'
sudo -iu admin bash -c 'cd /var/www/html/warden/backend && python3 -m venv venv && venv/bin/pip install -q -r requirements.txt && set -a && . ./.env && set +a && venv/bin/python manage.py migrate --noinput && venv/bin/python manage.py collectstatic --noinput && venv/bin/python manage.py check --deploy'
```

El frontend debe compilarse **antes** de arrancar `warden-web`: Django detecta `frontend/dist` al iniciar.

## 5. systemd (como root)

```bash
cp /var/www/html/warden/deploy/qa/warden-web.service /var/www/html/warden/deploy/qa/warden-worker.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now warden-web warden-worker
systemctl is-active warden-web warden-worker; curl -s http://127.0.0.1:8791/api/auth/config; echo
```

Debe responder `{"googleClientId":"…","allowedDomains":["pattern.pe"],"devLogin":false}`.

## 6. nginx + certbot (como root)

```bash
cp /var/www/html/warden/deploy/qa/nginx-warden.conf /etc/nginx/sites-available/warden && ln -s /etc/nginx/sites-available/warden /etc/nginx/sites-enabled/warden
nginx -t && systemctl reload nginx
certbot --nginx -d warden.patternqa.com
curl -s https://warden.patternqa.com/api/auth/config; echo
```

## 7. Primer uso

1. Abre `https://warden.patternqa.com` e inicia sesión con Google (`@pattern.pe`).
2. Date el rol de plataforma *Pattern Admin* (solo ellos crean organizaciones; ver `docs/ACCESS.md`), como `admin`:
   `cd /var/www/html/warden/backend && set -a && . ./.env && set +a && venv/bin/python manage.py warden_platform_role grant famos@pattern.pe admin`
3. Crea la organización del cliente (con el correo de su owner), invita a tu equipo y crea un proyecto por aplicación.
   Opcional: `WARDEN_MAGIC_LINK=true` en el `.env` para entrar con enlace al correo (requiere el SMTP de arriba).
4. Copia el DSN del proyecto en la app (`SENTRY_DSN`); la pantalla del proyecto muestra el snippet para cada plataforma.

## 8. Logs y métricas del servidor en Warden (warden-agent)

El agente de Warden (`agent/`) envía a Warden los logs de nginx de cada vhost, los servicios systemd y las carpetas de
logs de las apps, y (desde 1.1) las métricas de rendimiento: CPU, memoria, discos y red del servidor, y lo que usa cada
proyecto (servicios, peticiones por minuto, tamaño de carpetas). En Warden: proyecto → *Logs* → *Enviar logs y uso* →
**Agente de servidor: logs y métricas**: genera la configuración con el id y la clave del proyecto y muestra los
comandos de instalación (de una línea). Las métricas se ven en **Servidores** (menú de la organización) y en la pestaña
**Servidor** de cada proyecto; las alertas (CPU, memoria, disco, servicio caído o reiniciado, servidor sin datos, 5xx)
en *Servidores → Alertas*. Guía completa: [`agent/README.md`](../../agent/README.md).

Actualizar un agente 1.0 a 1.1 (como root; primero actualiza Warden):

```bash
curl -fsSL https://warden.patternqa.com/agent/warden_agent.py -o /opt/warden-agent/warden_agent.py && curl -fsSL https://warden.patternqa.com/agent/warden-agent.service -o /etc/systemd/system/warden-agent.service && systemctl daemon-reload && sudo -u warden-agent python3 /opt/warden-agent/warden_agent.py --config /etc/warden-agent/config.toml --check && systemctl restart warden-agent
```

Para que el vhost de Warden tenga sus propios archivos de log (si se instaló con una versión anterior de
`nginx-warden.conf`, como root):

```bash
grep -q warden.access.log /etc/nginx/sites-available/warden || sed -i 's|server_name warden.patternqa.com;|server_name warden.patternqa.com;\n    access_log /var/log/nginx/warden.access.log;\n    error_log /var/log/nginx/warden.error.log warn;|' /etc/nginx/sites-available/warden && nginx -t && systemctl reload nginx
```

## Actualizar

```bash
bash /var/www/html/warden/deploy/qa/update.sh
```

(`git pull` de `origin/main` + build del frontend + `pip install` + `migrate` + `collectstatic` + reinicio de ambos servicios.)
Se puede correr como `root` o como `admin`. Como `root`, primero devuelve a `admin` los archivos que no son suyos
(los que deja un `npm`/`git`/`pip` corrido como root) y luego hace el deploy como `admin`, el usuario de los
servicios. Si una corrida anterior falló a medias y faltan archivos del repo en disco, los recupera; cualquier
otro cambio local sigue abortando el deploy.

## Backup

```bash
sudo -u postgres pg_dump -p 5432 -Fc warden > /var/backups/warden-$(date +%F).dump
```

## Desinstalar

```bash
systemctl disable --now warden-web warden-worker && rm /etc/systemd/system/warden-web.service /etc/systemd/system/warden-worker.service && systemctl daemon-reload
rm /etc/nginx/sites-enabled/warden /etc/nginx/sites-available/warden && nginx -t && systemctl reload nginx
certbot delete --cert-name warden.patternqa.com
sudo -u postgres psql -p 5432 -c "DROP DATABASE warden;" -c "DROP ROLE warden;"
rm -rf /var/www/html/warden
```
