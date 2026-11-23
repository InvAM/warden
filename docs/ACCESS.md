# Acceso: Pattern administra la plataforma, cada cliente es dueño de su organización

Warden lo opera **Pattern**. Cada cliente (p. ej. *PepitoStore*) tiene **su propia organización** con sus proyectos y
sus datos, y su dueño (owner) es una persona del cliente. Pattern conserva siempre acceso para dar seguimiento y
**validar con datos que lo que se reporta es real**: el cliente no puede quitarle ese acceso, ni borrar o editar los datos
que llegan a Warden.

## Dos niveles de permisos

| Nivel | Quién lo controla | Roles |
| --- | --- | --- |
| **Plataforma** (todo Warden) | solo Pattern | **Pattern Admin**: crea organizaciones y nombra al primer owner; actúa como owner en todas; es el único que hace las acciones reservadas. **Pattern Supervisor**: ve todas las organizaciones y proyectos (también auditoría y seguridad) en solo lectura. **Gestor de plataforma** (`manager`): administra organizaciones, personas, proyectos y transferencias desde el panel de administración, **sin ver ningún dato** de los proyectos. |
| **Organización** | el owner del cliente (y Pattern) | **Owner**, **Admin**, **Developer** y **Solo lectura (viewer)**. Los devs de Pattern que trabajan en el proyecto se agregan como *puesto de Pattern* (ver abajo). |

El acceso de plataforma **no es una membresía** de la organización: se ve, en solo lectura, en la sección
«Pattern (plataforma)» de los miembros, y el owner no puede cambiarlo ni quitarlo.

### Roles de la organización

| Rol | Puede |
| --- | --- |
| Owner | todo lo de admin, más gestionar owners, el SSO/SCIM y transferir la propiedad |
| Admin | proyectos, claves (DSN), alertas, integraciones, equipos, miembros, dominios de la organización |
| Developer (`member` en la base de datos) | ver todo y trabajar los issues: resolver, ignorar, asignar, comentar, fusionar |
| Solo lectura (`viewer`) | ver todo (paneles, issues, IA, logs, servidores); **no cambia nada**. Sus tokens personales solo leen. |

El rol `member` conserva su valor en la base de datos y en la API (`"member"`) para no migrar datos ni romper
clientes; la interfaz lo muestra como **Developer**.

### Matriz de permisos

| Acción | Viewer | Developer | Admin | Owner | Pattern Supervisor | Gestor de plataforma | Pattern Admin |
| --- | :-: | :-: | :-: | :-: | :-: | :-: | :-: |
| Ver proyectos, issues, logs, rendimiento, IA, servidores | ✓ | ✓ | ✓ | ✓ | ✓ (todas las orgs) | – | ✓ (todas las orgs) |
| Ver seguridad y auditoría | – | – | ✓ | ✓ | ✓ | – (solo la de administración) | ✓ |
| Resolver / ignorar / asignar / comentar issues | – | ✓ | ✓ | ✓ | – | – | ✓ |
| Proyectos, claves (rotar, desactivar), alertas, integraciones | – | – | ✓ | ✓ | – | crear proyectos (sin ver su DSN) | ✓ |
| Invitar, cambiar roles, quitar personas del cliente | – | – | ✓ (no owners) | ✓ | – | ✓ (panel) | ✓ |
| Marcar externos y su fecha de vencimiento | – | – | ✓ | ✓ | – | ✓ (panel) | ✓ |
| Dominios de la organización | – | – | ✓ | ✓ | – | ✓ (panel) | ✓ |
| Transferir la propiedad | – | – | – | ✓ | – | ✓ (cambiando roles en el panel) | ✓ |
| Cambiar o quitar un **puesto de Pattern** | – | – | – | – | – | ✓ (panel) | ✓ |
| Eliminar organización o proyecto | – | – | – | – | – | – | ✓ |
| Eliminar issues (y sus eventos), grabaciones, feedback, servidores | – | – | – | – | – | – | ✓ |
| Purgar datos (Privacidad → Purgar) | – | – | – | – | – | – | ✓ |
| Bajar la retención por debajo del mínimo | – | – | – | – | – | – | ✓ |
| Aviso «administrada por Pattern» y retención mínima | – | – | – | – | – | ✓ (panel) | ✓ |
| Crear organizaciones | – | – | – | – | – | ✓ (panel) | ✓ |
| Transferir un proyecto a otra organización | – | – | – | – | – | ✓ (panel) | ✓ |
| Panel de administración (`/admin`) | – | – | – | – | ✓ (lectura) | ✓ | ✓ |
| Editar o borrar la auditoría | nadie | nadie | nadie | nadie | nadie | nadie | nadie |

Notas:

- Las escrituras de los roles de solo lectura se rechazan de forma central (`warden.api.get_membership` /
  `get_project` y, para tokens, `sentryapi.access.get_org`) con `403 {"detail": "Tu rol es de solo lectura."}`. Lo
  único que pueden cambiar es lo suyo: salir de la organización, su búsqueda fijada y sus búsquedas recientes, y las
  vistas previas que no guardan nada (`READ_ONLY_WRITES` en `warden/api.py`). Un test recorre **todas** las rutas con
  métodos de escritura como viewer y como supervisor y exige 403.
- Siempre queda al menos **un owner del cliente** (no externo, no puesto de Pattern): no se puede bajar de rol, quitar
  ni marcar como externo al último.
- Las claves (DSN) las puede rotar o desactivar el cliente; cada cambio queda en la auditoría.
- En la interfaz, los roles de solo lectura no ven controles de escritura (hook `useCanWrite()` y `<RequireWrite>` en
  `frontend/src/components/RequireWrite.tsx`); la barra superior muestra «Solo lectura» o «Supervisión (solo
  lectura)». Las acciones reservadas (eliminar, purgar) solo aparecen para un Pattern Admin.
- Los datos que llegan (eventos, logs, métricas, grabaciones, perfiles) **no tienen endpoints de edición**: solo se
  borran por retención o por una acción reservada de un Pattern Admin, que queda auditada.

## Personas externas y puestos de Pattern

Cada membresía (y cada invitación) puede llevar:

- `isExternal` + `provider`: persona de otra empresa (agencia, consultor, Pattern). Solo informativo.
- `expiresAt`: desde ese momento la membresía **deja de dar acceso** (se comprueba en cada petición) y un job del
  worker (`access.expire_memberships`, cada 5 min) la elimina y lo registra (`member.expired`).
- `platformManaged`: **puesto de Pattern**. Solo un Pattern Admin lo asigna, lo cambia o lo quita (también lo protege de
  SCIM). En la lista de miembros aparece con un candado.

## Pattern en asignaciones y avisos

- **Asignar issues**: además de los miembros, se puede asignar a un **Pattern Admin** (aparece en el selector con la
  etiqueta «Pattern»). Le llega el correo de asignación y su filtro `assigned:me` funciona aunque no sea miembro. Un
  Pattern Supervisor **no** se puede asignar (es solo lectura).
- **Destinatarios de alertas y monitores** («miembros específicos»): miembros, Pattern Admins y Pattern Supervisors.
  El responsable de un cron puede ser un miembro o un Pattern Admin.
- **Equipos**: solo miembros de la organización. El acceso de Pattern no pasa por equipos.
- Se resuelve en `orgs.services` (`assignable_user`, `recipient_user_ids`, `recipient_emails`). En organizaciones sin
  el aviso de Pattern (`managedByPattern=false`) la interfaz no los ofrece, pero la API los sigue aceptando.

## Tokens personales (`/api/0`)

- El token de un **Pattern Admin** llega a todas las organizaciones como owner, **dentro de sus scopes**.
- El de un **Pattern Supervisor** solo lee en todas las organizaciones, tenga los scopes que tenga (403 en cualquier
  escritura). Su lectura queda en la auditoría (`platform.supervisor_access`, una vez por token, organización y día).
- Lo que escribe un token de Pattern queda auditado con `actorPlatform`.
- El rol se lee en cada petición: al quitar el rol de plataforma el token deja de entrar a las organizaciones de las que
  no es miembro de inmediato.
- Los tokens de organización no cambian: solo sirven en su organización.

## Inicio de sesión

- **Google**, **SSO (SAML)** por organización y **enlace al correo** (sin contraseña).
- `ALLOWED_EMAIL_DOMAINS` (global) ahora significa *quién puede tener cuenta por sí mismo* (p. ej. `pattern.pe`).
  Además pueden entrar:
  - quien tiene una **invitación explícita** (cualquier correo, también Gmail) o ya es miembro;
  - quien tiene un correo verificado de un **dominio de una organización** (Seguridad → Dominios y Pattern): entra solo
    a esa organización con el rol elegido (Solo lectura o Developer). Los correos públicos (gmail.com, outlook.com…)
    no se aceptan como dominio, y a quien se quitó de la organización (o venció) el dominio no lo vuelve a agregar;
  - los usuarios con rol de plataforma.
- Una sesión abierta con el **SSO (SAML) de un cliente** queda limitada a esa organización, también para alguien de
  Pattern: el acceso de plataforma se usa con una sesión de Google o enlace al correo (por diseño, el IdP del cliente
  solo da fe para su organización).
- **Enlace al correo** (`WARDEN_MAGIC_LINK=true`): `POST /api/auth/magic-link {"email"}` responde siempre lo mismo
  (no revela si la cuenta existe); si el correo puede entrar, envía un enlace de un solo uso (guardado como hash SHA-256)
  que vence en 15 minutos. Límite por correo (5/h) y por IP (20/h). El enlace abre `/login/enlace`, que pide un clic
  para entrar (los escáneres de correo abren enlaces). En DEBUG sin `EMAIL_HOST` el enlace sale en la consola.
- Las organizaciones las crea un **Pattern Admin** (`POST /api/orgs {"name", "ownerEmail"}`): Pattern no queda como
  miembro, y `ownerEmail` recibe la invitación como owner. Con `WARDEN_OPEN_ORG_CREATION=true` (solo para desarrollo
  local) cualquiera crea organizaciones y queda como owner.

## Auditoría

- Todo lo que hace un usuario de plataforma queda marcado (`actorPlatform`: `admin` / `supervisor`) y el owner y los
  admins lo ven con la etiqueta **Pattern**. Si un endpoint no escribe su propia entrada, el middleware
  `access.middleware.PlatformAuditMiddleware` deja una genérica (`platform.action`, con método, ruta y estado).
- Cuando un Pattern Supervisor abre una organización de la que no es miembro se registra `platform.supervisor_access`
  una vez por sesión.
- Eventos de plataforma (sin organización): crear/eliminar organizaciones, otorgar/quitar roles de plataforma. Se ven en
  `GET /api/platform/audit-log` (solo usuarios de plataforma).
- La auditoría es **solo de agregar**: no hay endpoints para editarla o borrarla y el admin de Django no permite
  cambiarla ni borrarla. Solo la limpia el job de retención (`AUDIT_LOG_RETENTION_DAYS`, 365 días por defecto).

## Transparencia

En las organizaciones con `managedByPattern` (por defecto todas) se muestra, en Configuración, Miembros, Seguridad y
Auditoría: *«Plataforma administrada por Pattern. Pattern tiene acceso de supervisión.»* Solo un Pattern Admin lo
cambia. Conviene que esto también figure en el contrato con el cliente.

## Ejemplo: PepitoStore

1. Un Pattern Admin crea la organización *PepitoStore* con `ownerEmail = juan@pepitostore.com`.
2. Juan entra (Google, SSO o enlace al correo) y queda como **owner**. Los devs de Pattern que construyen la solución se
   agregan como **Developer + puesto de Pattern**, opcionalmente con fecha de fin del contrato.
3. Juan agrega `pepitostore.com` en *Dominios*: su equipo entra solo como **Solo lectura** o **Developer**. A la
   gerencia la invita como Solo lectura.
4. Durante el desarrollo todos ven lo mismo: errores, logs, rendimiento, IA, servidores. Juan ve en la auditoría todo lo
   que hace Pattern.
5. En la entrega, Pattern (Pattern Admin) baja sus puestos a Solo lectura o les pone fecha de fin. Pattern Supervisor
   sigue viendo la organización para dar seguimiento: si PepitoStore reporta «se cayó el servidor» o «el error es del
   código de Pattern», los eventos, métricas, releases y la auditoría lo muestran, y nadie puede borrarlos.

## Panel de administración y Gestor de plataforma

**Warden · Administración** (`/admin`) es un panel aparte, sin el menú de las organizaciones: lo abren los Pattern Admin
(menú de usuario o «Administración» en el menú lateral; `/{org}/plataforma` lleva ahí), los **Gestores de plataforma**
(es su página de inicio) y los Pattern Supervisor en solo lectura. Usa solo `/api/platform/...`, nunca las rutas de
datos de las organizaciones.

- **Organizaciones**: lista con owner del cliente, personas y proyectos; crear una con el correo de su owner.
- **Una organización**: *Personas* (agregar a cualquier correo, también Gmail: la invitación deja entrar aunque el dominio
  no esté permitido; rol, persona externa, empresa y vencimiento, puesto de Pattern; cambiar rol; quitar; reenviar o
  cancelar invitaciones), *Proyectos* (nombre, identificador, plataforma y fecha; crear y transferir) y *Política*
  (aviso de Pattern, retención mínima, dominios propios y su rol).
- **Personas de la plataforma**: quién tiene rol de plataforma y el comando para otorgarlo.
- **Auditoría de administración**: eventos de plataforma y, de las organizaciones, solo acciones de administración
  (personas, invitaciones, roles, proyectos creados o transferidos, políticas). Nada de datos.

### Gestor de plataforma (`manager`): administra sin ver datos

Pensado para quien da de alta clientes y personas sin tener que ver errores, logs ni claves.

- **No ve datos**: `get_membership` / `get_project` (y el acceso de los tokens en `/api/0`) solo reconocen como rol de
  plataforma a admin y supervisor; un gestor no recibe membresía sintética, así que **toda** ruta de datos de una
  organización o proyecto le responde 404 (issues, eventos, logs, trazas, IA, grabaciones, perfiles, feedback,
  métricas de servidores, releases, alertas, claves DSN, tokens, integraciones, auditoría de la organización). Un test
  recorre todas esas rutas con todos los métodos. Si además es miembro real de alguna organización, ahí tiene los
  permisos de ese rol y nada más.
- **Lo que ve**: organizaciones (nombre, owner, cantidad de personas y proyectos), personas e invitaciones, proyectos
  (nombre, identificador, plataforma, fecha de creación; sin DSN, claves ni conteos de eventos; al crear uno la respuesta
  tampoco trae el DSN: lo ven las personas de la organización en los ajustes del proyecto), la política, la vista
  previa de una transferencia (solo conteos) y la auditoría de administración. Ni siquiera la «última actividad».
- **Puestos de Pattern**: un gestor los agrega, cambia y quita, como un admin (administra la plataforma). Los **roles de
  plataforma** no se dan desde la web: solo con `manage.py warden_platform_role`.
- Todo lo que hace queda en la auditoría con `actorPlatform: "manager"`.
- Si abre una dirección de una organización (`/pattern/tienda`) ve «Sin acceso a los datos» con un botón al panel.

## Transferir un proyecto a otra organización

Solo un **Pattern Admin** (ni el owner del cliente). Desde la consola o desde *Ajustes del proyecto → Zona de
peligro*; en el servidor: `manage.py warden_transfer_project <org> <proyecto> <org_destino> [--slug nuevo]
[--dry-run] [--actor correo]`.

1. Se elige el destino y, si el destino ya tiene un proyecto con ese identificador, uno nuevo (si no, 409).
2. La **vista previa** corre la transferencia completa dentro de una transacción que se deshace, así que sus números
   son exactamente los de la transferencia real.
3. Se confirma escribiendo el identificador del proyecto. Todo pasa en una sola transacción.
4. Queda en la auditoría de las dos organizaciones (`project.transfer_out` / `project.transfer_in`) y en la de la
   plataforma (`project.transfer`), y se avisa por correo a los owners del cliente de ambas.

El proyecto **conserva su id, su identificador (salvo que se cambie) y sus claves**: el DSN no cambia y las apps
siguen enviando datos sin tocar nada. Las URLs viejas (`/{org_anterior}/{proyecto}`) responden 404 a la organización
anterior. `sentry-cli` debe usar `--org <org_destino>` con un token de organización creado en el destino.

Qué pasa con cada relación:

| Relación | Decisión |
| --- | --- |
| Todo lo que cuelga del proyecto (issues, eventos, transacciones, pasos, IA, logs, métricas por proyecto, grabaciones, perfiles, feedback, crons, uptime, reglas de alerta y de métricas, filtros, privacidad, claves, archivos de debug) | **Se mueve** sin cambios (solo cambia `Project.organization`) |
| Equipos de la organización anterior | Se **desvincula** el proyecto |
| Issues asignados a quien no es del destino (ni Pattern Admin) | Se **desasignan**; el historial guarda la actividad |
| Favoritos, suscripciones, búsqueda fijada y recientes de quien no es del destino (ni Pattern) | Se **quitan** |
| Búsquedas guardadas del proyecto | Pasan al destino; las privadas de quien no es del destino se quitan. Las de toda la organización (sin proyecto) se quedan |
| Destinatarios «miembros específicos» de reglas, alertas de métricas, crons y uptime | Se quitan los que no son del destino; un aviso por correo que queda sin nadie se elimina. Slack / Teams / Discord / webhooks se conservan (revisarlos) |
| Responsable de un cron que no es del destino | Queda sin responsable |
| Repositorios y mapeos de código (integraciones de la organización anterior) | Se **desvinculan** / quitan |
| Enlaces a GitHub / Jira hechos con una integración de la organización anterior | Se quitan (los issues externos siguen existiendo) |
| Releases (son de la organización) | Si solo los usaba este proyecto, **se mueven**; si los comparte con otros proyectos o el destino ya tiene esa versión, **se copian** (con deploys y commits) y el original sigue para los demás. Repositorios y commits se recrean en el destino |
| Source maps (paquetes), archivos de release y archivos de debug | Igual que los releases: se mueven si son solo del proyecto, si no se copian; los bytes se copian a la carpeta del destino para que la limpieza de la organización anterior no los borre |
| Servidores (son de la organización) | Un servidor que solo usaba este proyecto **se mueve** entero (con sus métricas de equipo e incidentes). Uno compartido se **copia** en el destino con las métricas e incidentes del proyecto; las métricas del equipo completo quedan en la organización anterior. Los incidentes usan las reglas del destino |
| Retención (eventos, logs) por debajo del mínimo del destino | Se **sube** al mínimo |
| Tokens de organización, SSO, dominios, reglas de alertas de servidores | Son de cada organización: no se mueven |
| Auditoría de la organización anterior | Se queda allí (historial) |

## API

| Método y ruta | Quién | Qué |
| --- | --- | --- |
| `GET /api/me` | todos | `user.platformRole` y, por organización, `role` y `platform` |
| `GET /api/orgs` / `POST /api/orgs` | todos / Pattern Admin | listar (los usuarios de plataforma ven todas) / crear (`ownerEmail` opcional) |
| `GET /api/orgs/{org}/members` | miembros | además `platform` (personas de Pattern) y `managedByPattern`; cada miembro trae `isExternal`, `provider`, `expiresAt`, `platformManaged`, `expired` |
| `POST /api/orgs/{org}/invitations` | admin+ | `{"email", "role", "isExternal"?, "provider"?, "expiresAt"?, "platformManaged"? (Pattern Admin)}` |
| `PATCH /api/orgs/{org}/members/{id}` | admin+ | `role` y/o los campos de acceso externo |
| `POST /api/orgs/{org}/transfer-ownership` | owner | `{"userId"}`: la persona pasa a owner y quien transfiere a admin |
| `GET/PUT /api/orgs/{org}/access-policy` | miembros / admin+ | `allowedDomains`, `domainDefaultRole`; `managedByPattern` y `minRetentionDays` solo Pattern Admin |
| `GET /api/platform/audit-log` | plataforma | eventos de plataforma |
| `GET/POST /api/platform/organizations` | plataforma / admin y gestor | listar (owners, conteos, política; `lastActivity` solo admin y supervisor) / crear `{name, ownerEmail?}` |
| `GET/PATCH /api/platform/organizations/{org}` | plataforma / admin y gestor | detalle / renombrar |
| `GET /api/platform/organizations/{org}/members` | plataforma | miembros e invitaciones |
| `POST /api/platform/organizations/{org}/invitations` | admin y gestor | `{email, role, isExternal?, provider?, expiresAt?, platformManaged?}`; cualquier dominio |
| `POST/DELETE /api/platform/organizations/{org}/invitations/{email}` | admin y gestor | reenviar / cancelar |
| `PATCH/DELETE /api/platform/organizations/{org}/members/{userId}` | admin y gestor | rol y acceso externo / quitar (siempre queda un owner del cliente) |
| `GET/POST /api/platform/organizations/{org}/projects` | plataforma / admin y gestor | `id, slug, name, platform, createdAt` (sin DSN) |
| `GET/PUT /api/platform/organizations/{org}/policy` | plataforma / admin y gestor | `allowedDomains`, `domainDefaultRole`, `managedByPattern`, `minRetentionDays` |
| `GET /api/platform/organizations/{org}/projects/{p}/transfer/preview`, `POST …/transfer` | admin y gestor | transferir (mismo servicio, solo conteos) |
| `GET /api/platform/people` | plataforma | personas con rol de plataforma y `grantCommand` |
| `GET /api/platform/audit` | plataforma | auditoría de administración (con la organización de cada entrada) |
| `GET /api/orgs/{org}/projects/{p}/transfer/preview?targetOrg=&slug=` | Pattern Admin | lo que haría la transferencia: `moves`, `changes`, `warnings` (no cambia nada) |
| `POST /api/orgs/{org}/projects/{p}/transfer` | Pattern Admin | `{"targetOrg", "confirm": "<identificador>", "slug"?}`; responde el mismo informe. 409 `slug_taken` si el destino ya usa el identificador |
| `POST /api/auth/magic-link`, `POST /api/auth/magic-link/verify` | anónimo | enlace al correo (`{"email"}` / `{"token"}`) |

Errores de las acciones reservadas: `403 {"detail": "Solo Pattern (administrador de la plataforma) puede …", "code": "reserved_to_platform"}`.

## Configuración

| Variable | Por defecto | Qué hace |
| --- | --- | --- |
| `ALLOWED_EMAIL_DOMAINS` | vacío = cualquiera | quién puede tener cuenta sin invitación ni dominio de organización |
| `WARDEN_MAGIC_LINK` | `false` | activa el enlace al correo (requiere SMTP: `EMAIL_HOST`, `DEFAULT_FROM_EMAIL`) |
| `WARDEN_MAGIC_LINK_TTL_MINUTES` | `15` | validez del enlace |
| `WARDEN_MAGIC_LINK_PER_EMAIL_HOUR` / `_PER_IP_HOUR` | `5` / `20` | límites de pedidos por hora |
| `WARDEN_OPEN_ORG_CREATION` | `false` | solo desarrollo: cualquiera crea organizaciones |

La **retención mínima** es por organización (`minRetentionDays`, la fija un Pattern Admin). Sin valor, el mínimo es la
retención por defecto de cada tipo de dato (eventos: `EVENT_RETENTION_DAYS`; logs: 14 días; métricas de servidores:
7 días por minuto y 90 por hora): el cliente puede subirla, no bajarla.

## Roles de plataforma en QA

Nadie recibe un rol de plataforma automáticamente. En el servidor, como `admin` (una línea):

```bash
cd /var/www/html/warden/backend && set -a && . ./.env && set +a && venv/bin/python manage.py warden_platform_role grant famos@pattern.pe admin
```

La cuenta de administración sin datos (Gestor de plataforma):

```bash
cd /var/www/html/warden/backend && set -a && . ./.env && set +a && venv/bin/python manage.py warden_platform_role grant gestor@pattern.pe manager
```

Otros comandos: `… warden_platform_role grant <correo> supervisor`, `… revoke <correo>`, `… list`. Cada cambio queda en la
auditoría de la plataforma.

Tras desplegar esta versión, **solo los Pattern Admin crean organizaciones**: otorga el rol antes de necesitar una
nueva. Las organizaciones existentes quedan con el aviso «administrada por Pattern» y sus miembros conservan su rol
(`member` se ve como Developer).
