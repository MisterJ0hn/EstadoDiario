# Arquitectura del Sistema - Estado Diario CRM

## Visión General

Sistema CRM de 2 capas para la gestión de Estado Diario, **multi-cliente con una
base de datos por cliente**.

```
┌─────────────────────────────────────────────────────────┐
│                    Docker Compose                        │
│                                                          │
│  ┌──────────┐  ┌──────────────┐                          │
│  │ Frontend  │  │   Backend    │                          │
│  │ Angular 19│──│  FastAPI     │──┐                       │
│  │ :8090     │  │  :8091       │  │                       │
│  └──────────┘  └──────────────┘  │                       │
└──────────────────────────────────┼───────────────────────┘
                                   │ host.docker.internal
                    ┌──────────────▼────────────────────────┐
                    │  Host Linux — PostgreSQL :5432        │
                    │                                       │
                    │  estado_diario          (principal)   │
                    │   └ cliente, usuario admin, config    │
                    │                                       │
                    │  estado_diario_<guid>   (cliente A)   │
                    │  estado_diario_<guid>   (cliente B)   │
                    │   └ las 18 tablas operativas          │
                    └───────────────────────────────────────┘
```

### Una base por cliente

Cada estudio jurídico es un **cliente** con su propia base de datos. La base
principal no guarda datos operativos de nadie: solo la tabla `cliente`, los
administradores de la plataforma y las configuraciones.

Se eligió una base por cliente y no una columna `cliente_id` en cada tabla
porque el aislamiento pasa a ser del motor y no de que nadie olvide un `WHERE`:
una consulta sin filtro devuelve, como mucho, los datos del propio cliente.

**Cómo sabe una request a qué base ir:** el JWT del usuario lleva el `guid` de
su cliente. `get_db_tenant` (app/core/deps.py) lo lee del token —**nunca de un
header ni de un parámetro**— y abre la sesión sobre esa base. El frontend manda
además `X-Cliente-Guid`, que solo se usa para verificar que calce con el token;
si no calza, la request se rechaza con 403.

Hay dos `DeclarativeBase` separadas porque `usuario` existe en las dos bases con
columnas distintas: `BaseMaestra` (base principal) y `BaseTenant` (base de
cliente). Con un solo `MetaData` serían la misma tabla y `create_all()` crearía
las 18 tablas del cliente dentro de la base principal.

### Esquema sin Alembic

El esquema se mantiene desde el código: `app/core/esquema.py` lo crea y lo
actualiza al arrancar (base principal) y al aprovisionar un cliente. Como
`create_all()` nunca altera una tabla existente, **agregar una columna son tres
pasos**: declararla en el modelo, agregarla a `COLUMNAS_NUEVAS_TENANT` o
`COLUMNAS_NUEVAS_MAESTRA`, y si lleva índice, a los `INDICES_*`. Saltarse el
segundo paso funciona en una base recién creada y falla en producción con
`UndefinedColumn`.

Al arrancar, el backend aplica el esquema vigente a **todas** las bases de
cliente existentes (`APLICAR_ESQUEMA_TENANTS_AL_ARRANCAR`): sin eso, un
despliegue con columnas nuevas solo las crearía en los clientes nuevos.

Producción corre PostgreSQL 9.2, que no entiende `ADD COLUMN IF NOT EXISTS`
(9.6), `CREATE INDEX IF NOT EXISTS` (9.5) ni `FILTER (...)` en los agregados
(9.4). La idempotencia se resuelve consultando `information_schema` y
`pg_indexes` antes de cada DDL.

### Quién puede hacer qué

Hay **tres roles** y conviene no confundirlos, porque dos se llaman parecido:

| Rol | Dónde vive | Qué decide |
|-----|-----------|------------|
| Administrador de la plataforma (`superadmin`) | base principal | Los clientes, sus usuarios y sus casillas de ingesta |
| Administrador del estudio (`admin`) | base del cliente | **Qué ve cada usuario de su estudio** |
| Usuario (`usuario`) | base del cliente | Nada de configuración; opera sus causas |

El estudio **no** crea usuarios ni configura su casilla de correo: de qué
casilla se lee determina en qué base entra cada archivo, así que es decisión de
la plataforma. Lo que el administrador del estudio reparte es visibilidad.

### Visibilidad dentro de un estudio: por jurisdicción

`usuario_jurisdiccion` (usuario_id, jurisdiccion_id) dice qué jurisdicciones ve
cada persona. La regla, resuelta en **un solo lugar**
(`EstadoDiarioService.alcance()`):

- administrador del estudio → ve todo;
- **sin filas asignadas → ve todo** (nadie le restringió nada);
- con filas → solo esas jurisdicciones, más lo que quedó **sin clasificar**.

Dos decisiones que parecen descuidos y no lo son:

**Lista vacía = ve todas, no "no ve nada".** Un estudio que nunca abrió la
pantalla de permisos sigue funcionando igual, y no hay forma de dejar a alguien
con el sistema en blanco: una cuenta que no ve nada se reporta como falla, no
como falta de permisos. Para cortar el acceso se desactiva la cuenta.

**Lo sin jurisdicción lo ve todo el mundo.** El parser no siempre logra
clasificar una causa. Esconderla sería más estricto, pero la haría desaparecer
sin que nadie lo note: nadie echa de menos una causa que no sabe que existe.

Antes el criterio era el **dueño del archivo** (`usuario_carga_id`). Dejó de
servir al pasar a una casilla de ingesta por estudio: todo lo importado queda a
nombre de un solo usuario y el resto del estudio no veía nada. `usuario_carga_id`
sobrevive como dato de auditoría.

No todo se acota igual, y la diferencia importa:

| Qué | Alcance | Por qué |
|-----|---------|---------|
| Causas, movimientos, audiencias | jurisdicción | Es el permiso |
| Recordatorios | jurisdicción de SU causa | Si ve la causa, tiene que saber que un colega ya la agendó |
| Archivos recibidos | ninguno, son del estudio | Esconderlos dejaría sin saber si llegó el estado diario del día |
| Plantillas de informe | dueño | Es un artefacto personal; su CONTENIDO sí va por jurisdicción |
| Credencial de Google Calendar | dueño | Es la cuenta de esa persona |

### Datos personales cifrados

En la base del cliente, `usuario.usuario`, `.correo` y `.telefono` van cifrados
con Fernet (reversible: hay que poder mostrarlos y escribirle a la persona). Lo
mismo el `rut` y el `correo` del cliente en la base principal.

Fernet no es determinista, así que no se puede buscar por la columna cifrada:
cada campo por el que se busca lleva al lado un `*_hash` (HMAC, `UNIQUE`) y las
consultas van por ahí. Ver `app/core/hash_busqueda.py`. Los setters de los
modelos cifran y calculan el hash solos; el resto del código trabaja en claro.

### El RUT del archivo no es el del estudio

`usuario_rut` guarda los RUT con los que **cada persona** recibe los reportes
del PJUD. Existe porque el Poder Judicial emite cada archivo a nombre del
abogado que lo pide: un estudio con cinco abogados recibe archivos con cinco
RUT distintos y ninguno es el de la ficha del cliente.

Es lo que decide si al importar se advierte que el archivo parece de otro.
Antes se comparaba contra `cliente.rut`, y eso dejaba a todo el estudio salvo
al titular con una advertencia permanente, que es la forma más rápida de que
una advertencia deje de leerse.

Son varios por persona porque un abogado puede litigar además a nombre de una
sociedad. Los carga la plataforma en la ficha del usuario; **sin ninguno se
sigue comparando contra el RUT del estudio**, que es el comportamiento
anterior: el aviso pierde precisión pero no desaparece.

El RUT va cifrado como el resto de los datos personales, más una copia
normalizada en claro (`rut_normalizado`) para poder comparar sin descifrar la
lista entera. No lleva hash de búsqueda porque nunca se busca por él: siempre
se llega desde el usuario.

### La cartera de causas es una foto, no un incremental

El Excel de Causas trae **todas** las causas del estudio cada vez que se emite.
Cada carga crea su propio `estado_diario_origen` e inserta la cartera completa
de nuevo, así que sumar las filas de todos los archivos multiplica la cartera
por la cantidad de veces que se cargó el reporte.

Por eso las consultas de cartera se acotan al **último archivo** salvo que se
pida uno concreto (`ultimo_origen_causas_id`, en `causa_repository`). Vale para
"Mis Causas", para el contador de causas activas de la consola y, sobre todo,
para la facturación: sin eso se cobraría de más.

Qué causa está vigente lo define `app/core/estados_causa.py`, en un solo lugar
porque lo consultan tres consumidores que no comparten código: el filtro de la
pantalla (ORM), el contador de la consola y el cierre de facturación (SQL
crudo, una base por cliente). Terminadas son `Concluido` y `Fallada o
Concluida`; **el estado nulo cuenta como vigente**, porque la hoja de Cobranza
no trae esa columna y tratarlo como terminado borraría Cobranza entera de la
cartera y de la factura.

## Backend - Clean Architecture

```
backend/
├── app/
│   ├── main.py                     # Punto de entrada; siembra el admin inicial
│   ├── core/
│   │   ├── config.py               # Settings (pydantic-settings)
│   │   ├── database.py             # BaseMaestra/BaseTenant, caché de engines
│   │   ├── esquema.py              # Crea y actualiza el esquema (sin Alembic)
│   │   ├── crypto.py               # Cifrado reversible (Fernet)
│   │   ├── hash_busqueda.py        # HMAC para buscar sobre campos cifrados
│   │   ├── security.py             # JWT, bcrypt
│   │   ├── password_policy.py      # Formato exigido a una contraseña
│   │   ├── recaptcha.py            # Verificación v3 de los formularios públicos
│   │   ├── deps.py                 # Ruteo por tenant y autenticación
│   │   ├── exceptions.py
│   │   └── logging_config.py
│   ├── models/                     # Tablas de la base del CLIENTE (BaseTenant)
│   │   ├── usuario.py              #   campos cifrados + hash de búsqueda
│   │   ├── usuario_rut.py          #   RUT con los que recibe archivos del PJUD
│   │   ├── password_historial.py   #   últimas contraseñas, para no repetirlas
│   │   ├── jurisdiccion.py
│   │   ├── estado_diario_origen.py
│   │   ├── estado_diario.py
│   │   ├── estado_diario_agenda.py
│   │   ├── movimiento.py
│   │   ├── audiencia.py
│   │   ├── log_actividades.py
│   │   └── maestra/                # Tablas de la base PRINCIPAL (BaseMaestra)
│   │       ├── cliente.py
│   │       ├── usuario_admin.py    #   administrador de la plataforma
│   │       ├── password_historial_admin.py  # su historial de contraseñas
│   │       ├── configuracion_sistema.py
│   │       ├── factura.py          #   la factura mensual + su detalle + PDF
│   │       ├── pago.py             #   cada intento de pago con Webpay
│   │       ├── tarifa_cliente.py   #   el precio acordado con cada cliente
│   │       └── configuracion_*.py  #   correo, smtp, google, whatsapp, transbank
│   ├── schemas/                    # Pydantic DTOs
│   ├── repositories/               # Acceso a datos
│   ├── services/
│   │   ├── auth_service.py         # Dos flujos: admin y cliente
│   │   ├── password_service.py     # Cambio de clave + historial (los dos)
│   │   ├── password_reset_service.py     # Recuperación por correo
│   │   ├── cliente_service.py      # Alta y ficha del cliente
│   │   ├── aprovisionamiento_service.py  # CREATE DATABASE + 18 tablas
│   │   ├── admin_cliente_service.py      # Operar SOBRE un cliente
│   │   └── admin_dashboard_service.py
│   ├── api/v1/
│   │   ├── router.py
│   │   └── endpoints/
│   │       ├── auth.py, auth_admin.py
│   │       ├── clientes.py, admin_sistema.py   # consola de plataforma
│   │       └── estado_diario.py, movimientos.py, audiencias.py, ...
│   └── jobs/                       # Tareas de cron (recorren los clientes)
│       ├── revisar_correo.py
│       ├── enviar_recordatorios_whatsapp.py
│       ├── purgar_logs.py
│       ├── generar_facturacion.py  # El día 1: factura el mes que terminó
│       ├── sincronizar_cartera.py  # Cruza los 3 reportes contra Mis Causas
│       ├── suspender_morosos.py   # Suspende por mora (apagado por defecto)
│       ├── migrar_facturas_mensuales.py # Un solo uso: cierres → facturas
│       └── migrar_a_multitenant.py # Un solo uso: ver "Migración"
├── Dockerfile
└── requirements.txt
```

### Flujo de una Request

```
HTTP Request
  → FastAPI Router (endpoints/)
    → get_tenant_actual   (lee el guid del JWT firmado)
      → get_db_tenant     (abre sesión sobre la base de ESE cliente)
        → Service (lógica de negocio)
          → Repository (acceso a datos)
            → SQLAlchemy Model → PostgreSQL
```

Los endpoints de administración (`/api/v1/admin/...`, `/api/v1/auth/admin`) no
llevan tenant: van por `get_db_maestra`, sobre la base principal.

### Seguridad (JWT)

Hay **dos flujos de autenticación** que no comparten tabla ni base de datos:

```
Administrador de la plataforma      Usuario de un cliente
  POST /auth/admin/login              POST /auth/login
  usuario + password                  rut + usuario + password
  contra la base principal            el RUT resuelve a qué base entrar
  ambito = "sistema"                  ambito = "cliente" + guid + cliente_id
```

Un token de un ámbito no abre nada del otro. El del cliente lleva el `guid`
firmado: es lo que rutea cada request a su base.

```
Login → access_token + refresh_token
  │
  ├── access_token (30 min)
  │   → Authorization: Bearer <token>
  │
  └── refresh_token (7 días)
      → POST /api/v1/auth/refresh   (despacha según el ambito del token)
```

Con `debe_cambiar_password` puesto, el administrador entra pero **ningún
endpoint de administración responde** hasta que cambie la clave: con una clave
provisoria conocida, cualquiera que la adivine podría crear clientes.

### Política de contraseñas

Mínimo 8 caracteres, con al menos una mayúscula, una minúscula y un número, y
**sin repetir ninguna de las últimas 4** (la vigente y las tres anteriores).

La regla es del sistema y no de la pantalla: vale igual para el usuario de un
estudio y para el administrador de la plataforma, y se aplica por los cuatro
caminos por los que puede cambiar una clave —cambio voluntario, cambio de la
provisoria, alta o reseteo hecho por la plataforma, y restablecimiento por
correo—. El formato está en `app/core/password_policy.py` y el historial en
`app/services/password_service.py`; todo lo demás llama ahí.

El historial vive en `usuario_password_historial`, una tabla por base
(`PasswordHistorial` en la del cliente, `PasswordHistorialAdmin` en la
principal), y guarda **hashes bcrypt**, no contraseñas: comprobar es un
`checkpw` contra cada fila, igual que el login. Solo se conservan las últimas 4
por usuario; el resto se poda al cambiar.

Las cuentas anteriores a esta funcionalidad no tienen ninguna fila y no por eso
quedan sin regla: la clave vigente se veta siempre, porque sale del propio
usuario y no del historial.

El frontend repite las comprobaciones de formato (`core/utils/password.ts`)
para poder mostrarlas mientras la persona escribe. Es una copia, no la
política: si acá cambia el largo o se agrega una regla, allá hay que
actualizarlo a mano.

### Recuperación de contraseña por correo

Solo para el usuario de un estudio. El administrador de la plataforma no la
tiene: su clave se la resetea otro administrador desde la consola.

```
POST /api/v1/auth/recuperar-password     rut + correo
  → correo con  <PUBLIC_BASE_URL>/restablecer-clave?token=<jwt>
POST /api/v1/auth/restablecer-password   token + clave nueva
```

El RUT va por lo mismo que en el login: dice en qué base buscar. El correo es
la credencial de este flujo, y por eso `usuario.correo` es UNIQUE.

Tres decisiones que sostienen el flujo:

**El enlace no abre sesión.** El token lleva `type: reset_password`, que el
validador de sesiones rechaza: sirve para cambiar la clave y para nada más.

**Vale una sola vez, sin tabla de tokens.** El token lleva una huella
(SHA-256 truncado) del hash de la contraseña vigente al emitirlo. Cambiada la
clave el hash es otro, la huella deja de calzar y todos los enlaces anteriores
mueren juntos. Una tabla de tokens haría lo mismo con una fila que hay que
crear, buscar, marcar y purgar.

**El paso 1 responde siempre igual**, exista o no la cuenta: contestar distinto
lo convertiría en una forma de averiguar qué correos son usuarios del sistema.
La excepción es que el correo no se pueda enviar; ahí se devuelve el error,
porque la alternativa es dejar a alguien esperando para siempre un correo que
nadie mandó.

El correo sale por la cuenta SMTP global del sistema (la misma de los
informes), que vive en la base principal. Sin ella configurada y activa, el
flujo responde que no se pudo enviar.

### Webhook de importación por correo

Cuando termina de importarse un archivo que llegó por correo, el sistema avisa a
una URL configurada **por cliente** (`configuracion_webhook`, base principal).
Un evento por archivo: `estado_diario.importado`, `movimientos.importado` o
`audiencias.importado`, con los datos del archivo y sus filas. La cartera de
causas no se envía. Lo implementa `app/services/webhook_service.py`, enganchado
en `CorreoService` (`_procesar_adjunto` anota, `revisar` despacha).

- **Importar y avisar son dos cosas.** Al importar solo se anota qué enviar
  (`webhook_envio`, base del cliente, una fila por lote); el envío ocurre al
  cerrar la casilla. Un receptor caído no rompe ni retrasa la importación.
- **Reintentos**: espera creciente (1 min, 5 min, 30 min, 2 h, 6 h) y
  `WEBHOOK_MAX_INTENTOS` intentos; después queda `fallido` hasta que el
  administrador lo reintente. Los reintentos los dispara el mismo job de correo
  (`revisar_correo`), así que su cadencia real es la del cron, y corren aunque la
  casilla de ese cliente no toque revisarse.
- **Entrega al menos una vez.** El receptor descarta repetidos por
  `X-Webhook-Id` + `X-Webhook-Lote`. Dos despachadores simultáneos no duplican:
  reclaman la fila con un UPDATE atómico.
- **Lotes**: un archivo de más de `WEBHOOK_TAMANO_LOTE` filas va en varias
  peticiones con el mismo `evento_id`. El cuerpo se arma al enviar, no se guarda.
- **Firma**: `X-Webhook-Signature: sha256=` + HMAC-SHA256 con el secreto del
  cliente de `"<X-Webhook-Timestamp>.<cuerpo exacto>"`. El receptor debería
  rechazar timestamps viejos. El secreto se genera al guardar la configuración
  por primera vez, se muestra una vez y se guarda cifrado.
- **Destino**: solo https y solo direcciones públicas, validado al guardar y
  antes de cada envío; sin seguir redirecciones. Se abre con
  `WEBHOOK_PERMITIR_HTTP` y `WEBHOOK_PERMITIR_REDES_PRIVADAS`.
- **Contrato de las filas**: lista explícita de campos por reporte. No salen
  leído/pendiente, asistencia ni datos de Google.

Se administra desde `admin_api` en `/api/v1/admin/clientes/{id}/webhook`:
configurar, rotar secreto, probar, ver entregas y reintentar las fallidas; en
`admin_app`, desde la pestaña **Webhook** de la ficha del cliente.

### API keys para sistemas externos

El login de personas exige reCAPTCHA y un servidor no puede producir ese token,
así que un sistema externo entra por otra puerta: el header `X-API-Key`, sin
login ni captcha. El login de las personas no cambia. Lo implementa
`app/core/api_key.py`, enganchado en `get_tenant_actual` (`app/core/deps.py`):
con key, el tenant sale de la fila `api_key` de la base principal y todos los
endpoints existentes funcionan sin tocarlos.

- **Se manda en cada request**, no se canjea por un JWT: la revocación es
  inmediata y el límite y la auditoría son por request.
- **Solo queda el hash** (SHA-256). La key en claro se muestra una vez, al
  emitirla; si se pierde, se revoca y se emite otra.
- **Deny por defecto.** Lee solo `PREFIJOS_LECTURA` (causas, estado diario,
  movimientos, audiencias, reportes, dashboard, jurisdicciones). Escribe solo
  con `permite_escritura` y solo bajo `prefijos_escritura`, que por defecto es
  `/api/v1/causas`; además, con `permite_escritura`, `POST` a
  `/api/v1/estado-diario/{id}/leido|no-leido|pendiente`. Auth, pagos, facturas, configuración y Google quedan
  cerrados aunque se agreguen endpoints nuevos.
- **Límite por minuto por key**, con contador en la tabla `api_key_uso`
  (ventana fija). Está en la base y no en memoria porque no se sabe cuántos
  workers corren. Sin Redis, y compatible con PostgreSQL 9.2 (sin `ON CONFLICT`).
- **IPs permitidas (opcional, por key)**: lista de IP o rangos CIDR; vacía = cualquier
  IP. Desde otra IP la key recibe el mismo 401 que una inválida y no gasta su límite.
  **La IP no es la primera de `X-Forwarded-For`**: Nginx usa
  `$proxy_add_x_forwarded_for`, que agrega la real al final de lo que mande el
  cliente, así que la primera se puede falsear. Se toma la entrada que dejan a la
  derecha los proxies propios (`API_KEY_PROXIES_CONFIABLES`, 1 si solo está Nginx;
  ver `api_key.ip_confiable`). Si hay dos proxies en cadena, hay que subirlo a 2.
- **Un usuario de integración por key** en la base del cliente
  (`usuario.es_integracion`): no inicia sesión, no cuenta para el CAL y hace que
  las causas cargadas y la bitácora digan qué sistema fue.
- **Bitácora** (`auth` / `api_key_*`): cada escritura, cada denegación y el
  primer exceso de límite de cada minuto. Las lecturas solo actualizan
  `ultimo_uso` y `ultimo_ip`.

Las keys las emite el administrador de la plataforma desde `admin_api`
(`/api/v1/admin/clientes/{id}/api-keys`: listar, emitir, cambiar límite,
revocar), y desde `admin_app` en la pestaña **API keys** de la ficha del cliente.

#### Sincronizar y consultar el PJUD desde el sistema externo

Tres llamadas, en este orden (todas exigen que el cliente tenga `pjud_habilitado`):

1. `POST /api/v1/causas/{id}/pjud/sincronizar` (Apelaciones: `/causas/cortes/{id}/pjud/sincronizar`)
   → **202** `{estado, job_id, ya_en_curso, consultar_estado, consultar_detalle}`.
   Encola un `sincronizar_*` y no espera. Es una escritura: pide la key con
   `permite_escritura` (queda en la bitácora como `api_key_escritura`). Si ya hay un
   job sin terminar no encola otro y responde `ya_en_curso: true` (api-pjud exige 30
   min entre syncs de una causa).
2. `GET /api/v1/causas/{id}/pjud/estado` (Apelaciones: `/causas/cortes/{id}/pjud/estado`)
   → `{estado: sin_sincronizar|sincronizando|listo|error, job_id, mensaje_error,
   iniciado_en, actualizado_en}`. Lee solo `pjud_sincronizacion` (la cierra el
   callback de api-pjud), sin llamar a api-pjud: sirve para polling.
3. `GET` a la URL `consultar_detalle` (el detalle por materia de siempre, **sin**
   `forzar`) para los datos. Con el último sync en `error` igual devuelve los datos
   que api-pjud ya tenía, junto al error.

#### Espejo de api-pjud (`/api/v1/pjud`)

Para que un integrador no tenga que hablar con api-pjud, el espejo ofrece **el mismo
contrato del proveedor** (rutas, cuerpo y JSON de respuesta). Migrar es cambiar la URL
base y el header: `X-API-Key` en vez de `Authorization: Bearer`.

| api-pjud | Espejo |
|---|---|
| `POST /consultar_<competencia>` | `POST /api/v1/pjud/consultar_<competencia>` |
| `POST /consultar_movimientos_<competencia>` | `POST /api/v1/pjud/consultar_movimientos_<competencia>` |
| `POST /sincronizar_<competencia>` | `POST /api/v1/pjud/sincronizar_<competencia>` |
| `GET /public/<identificador>/<cuaderno>/<archivo>` | `GET /api/v1/pjud/public/<identificador>/<cuaderno>/<archivo>` |
| `GET /catalogo/tribunales?competencia=` | `GET /api/v1/pjud/catalogo/tribunales?competencia=` |

Competencias: `civil`, `familia`, `laboral`, `cobranza`, `penal`, `apelaciones`.
`app/api/v1/endpoints/pjud_espejo.py`.

- **Copia local.** `consultar_*` se sirve de `pjud_copia` (base del cliente; guarda la
  respuesta cruda del proveedor) mientras sea más nueva que `PJUD_COPIA_TTL_MIN` (30 min,
  el intervalo mínimo entre syncs de api-pjud). Si no hay copia vigente se hace un solo
  pull en vivo, se guarda y se responde. **No se guarda** una cabecera que siga
  `sincronizando` (ni, en Civil/Cobranza/Penal, una sin cuadernos), para que el polling vea
  el avance real; los movimientos solo se guardan si hay cabecera vigente.
- **`sincronizar_*`** reenvía al proveedor con **nuestro** `callback_url` (el que mande el
  sistema se ignora), registra el `job_id` en `pjud_sincronizacion` y descarta la copia de
  esa causa. Confirmar que terminó = volver a `consultar_<competencia>` hasta que
  `causa.estado` deje de ser `sincronizando`.
- **Credenciales del OJV** (`rut`, `clave`, `metodo_login`): opcionales, como en api-pjud;
  viajan al proveedor pero **no se guardan ni forman parte de la clave de la copia**.
  **Gana el abogado asignado** (`app/services/pjud_dueno_service.py`): en `sincronizar_*`
  y en `consultar_<competencia>` (cuando hace falta ir al proveedor) se busca la causa en la
  cartera vigente a partir del cuerpo y, si tiene dueño con su clave del OJV cargada
  (`credenciales_del_dueno`), se usan SUS credenciales aunque el integrador mande otras. Las
  del integrador solo valen cuando no hay dueño. La causa se encuentra así: rol
  (`tipo-rol-anio`, o `rol-anio` en Penal) más el tribunal que dan los ids de `corte`/`tribunal`
  según el catálogo; Familia (`0/0`) por rol y año; Apelaciones por corte, rol y era, con el
  dueño del archivo de origen. **Ante la duda no hay dueño** (causa ausente, o varias con
  dueños distintos o alguno sin dueño). `consultar_movimientos_*` no resuelve dueño: solo
  trae el `identificador`.
- **Documentos.** Las URLs absolutas del proveedor (`…/public/…`) salen reescritas a
  `<PUBLIC_BASE_URL>/api/v1/pjud/public/…`; los nombres relativos quedan igual. El GET
  reutiliza `PjudService.abrir_documento` (solo sirve rutas `/public/` del proveedor).
- **`corte` y `tribunal`.** El espejo reenvía el cuerpo tal cual (no deduce nada del rol ni
  hay un `causa_id`). Civil, Laboral, Cobranza y Penal piden los ids del catálogo
  (`/catalogo/tribunales`, `competencia=civil|laboral|cobranza|penal`; en otro caso, 400);
  Familia se consulta con `corte: 0, tribunal: 0`; Apelaciones lleva `corte` con el
  nombre de la corte y no lleva `tribunal`.
- **`caratulado` (solo Apelaciones).** api-pjud lo usa para ubicar la causa en el scraping:
  `{"rol", "anio", "corte", "caratulado"}` en `sincronizar_apelaciones` y
  `consultar_apelaciones`. El espejo lo reenvía tal cual; si el integrador no lo manda y la
  causa de corte de la cartera es una sola, lo completa con el caratulado de la cartera (el
  que manda el integrador nunca se pisa). La sincronización desde la app también lo envía.
  **Abogado asignado (Apelaciones):** se busca en el archivo de causas más reciente de
  cada abogado (no solo el último del estudio). Si la misma causa de corte está en dos
  carteras, el `caratulado` del cuerpo desempata (sin mayúsculas ni acentos); sin él, o si
  no calza con ninguna, hay ambigüedad y no se elige abogado.
- **`consultar_movimientos_<competencia>`** solo trae `identificador`. El espejo vuelve a la
  causa por la cabecera guardada en `pjud_copia` con ese identificador (su `clave` es el
  cuerpo original, sin credenciales; no se mira el TTL), resuelve al abogado asignado y
  envía con sus credenciales. Sin cabecera guardada o sin dueño, va tal cual: api-pjud
  responde 403 "Causa privada" si la causa lo es.
- **Errores** como en api-pjud: 404 (no tiene la causa: sincronízala), 409 (sync en curso
  o muy pronto); cualquier otra falla del proveedor, 502.
- **Permisos.** Las consultas por POST cuentan como lectura para cualquier key y no se
  auditan; `sincronizar_*` exige `permite_escritura` y queda en la bitácora
  (`CONSULTAS_PJUD_POR_POST` / `SINCRONIZAR_PJUD` en `app/core/api_key.py`). Todo exige
  `Cliente.pjud_habilitado`.

El `api_pjud` sellado que se entrega con las credenciales (ver abajo) se mantiene por ahora.

#### Credenciales del OJV para el sistema externo

Un sistema externo puede necesitar entrar al Poder Judicial como el abogado dueño
de cada causa. Se entrega el RUT, la clave y el método de login (`pjud_*` del
`Usuario`), pero nunca en claro y solo a una key autorizada. Lo implementan
`app/core/credenciales_pjud.py` (permisos, dueño, auditoría) y
`app/core/sello_rsa.py` (cifrado, sin base de datos; lo usa también `admin_api`).

**Cómo se pide.** `?incluir_credenciales=true` en `GET /causas`,
`/estado-diario/no-leidos|leidos|pendientes` y `/estado-diario/{id}`. Sin el
parámetro la respuesta no cambia. Con él, la respuesta agrega
`credenciales_pjud` (`{ref: sello}`, un sello por abogado) y cada fila trae
`credencial_ref` (`c1`, `c2`…, no es ningún id; `null` si no hay credencial).

**Capas de protección**, cada una cubre la falla de la anterior:

1. **Permiso por key**: `api_key.expone_credenciales_pjud`, apagado por defecto.
   Una sesión de persona (JWT) recibe 403.
2. **IPs obligatorias**: sin `ips_permitidas` no se entrega nada. `admin_api`
   rechaza encender el flag sin IPs y sin llave, y rechaza quitarlas después.
3. **Sellado con la llave pública RSA del integrador** (`api_key.llave_publica_pem`,
   mínimo 2048 bits). Un log, proxy o caché del camino no ve la clave. La consola
   solo muestra la huella SHA-256 de la llave.
4. **Auditoría**: cada entrega deja `auth` / `api_key_credenciales` con key, IP e
   ids de los abogados (nunca el contenido); cada rechazo, `api_key_denegado`.
   La respuesta lleva `Cache-Control: no-store`, y los sellos se agregan después
   de que el servicio guarda su log, así que no quedan en `api_llamado_estado_diario`.

**Formato del sello**: `v1.<llave AES>.<nonce>.<cifrado>`, cada parte en base64
URL-safe sin relleno.

- La llave AES-256 es nueva por sello y va cifrada con RSA-OAEP (SHA-256, MGF1-SHA-256, sin label).
- El texto va cifrado con AES-256-GCM, nonce de 12 bytes, AAD
  `estado-diario/credenciales-pjud/v1`.
- El contenido es JSON: `{"rut": "...", "clave": "...", "metodo_login": 1|2}`
  (1 = Clave del Poder Judicial, 2 = ClaveÚnica).

**Quién es el dueño de una causa.** El usuario activo cuyo `UsuarioRut` coincide
con el RUT del archivo de origen (completo, o por cuerpo si el archivo viene sin
dígito verificador). No se cae al usuario que subió el archivo: podría ser otra
persona. Con 0 o 2+ coincidencias, o si el abogado no tiene credenciales
cargadas, la causa va sin credencial.

**Conexión de la plataforma a api-pjud.** Con las mismas capas y el mismo sello, la
respuesta agrega `api_pjud` (un solo sello) con `{"base_url", "email", "password",
"client_key"}`: son `PJUD_API_BASE_URL`, `PJUD_API_EMAIL`, `PJUD_API_PASSWORD` y
`PJUD_API_CLIENT_KEY` de la plataforma, lo que el sistema externo necesita, junto
con las credenciales del abogado, para consultar api-pjud por su cuenta. Va
ausente si la plataforma no tiene api-pjud configurada (`settings.pjud_api_activo`).
**Es una sola suscripción compartida por todos los clientes**: el integrador
consulta api-pjud directo, sin pasar por `pjud_llamado` ni por el bloqueo por
cliente, y rotar la clave en la plataforma obliga a que todos los integradores
vuelvan a pedirla.

**Solo con el PJUD habilitado.** Todo lo anterior depende de `Cliente.pjud_habilitado`
(lo enciende la consola de administración; los clientes nuevos nacen sin él).
Apagado, la request **no falla**: la respuesta llega completa pero sin
`credenciales_pjud`, sin `credencial_ref` ni `api_pjud`, y con `pjud_habilitado: false`
para que el sistema sepa por qué. El intento queda en la bitácora como
`api_key_denegado` (`pjud_deshabilitado`).

Para activarlo: en `admin_app`, pestaña **API keys** de la ficha del cliente →
**Editar** la key → sección *Credenciales del PJUD* (interruptor y llave pública
PEM; exige tener IPs permitidas). No está en el formulario de emisión a propósito:
la key nace sin acceso a credenciales y se enciende de forma deliberada. Por API:
`PUT /api/v1/admin/clientes/{id}/api-keys/{key_id}` con `ips_permitidas`,
`llave_publica_pem` y `expone_credenciales_pjud: true`.

#### Credenciales del dueño hacia api-pjud

"Detalle PJUD" (`/causas/{id}/pjud/*`) manda `rut`, `clave` y `metodo_login` del
**abogado dueño de la causa** —no del usuario logueado— en `consultar_*`,
`consultar_movimientos_*` y `sincronizar_*`. Lo resuelve
`credenciales_pjud.credenciales_del_dueno` (por `Causa.rut_efectivo`) y lo aplica
`PjudService._con_credenciales`. En api-pjud los tres campos son opcionales: si el
dueño no tiene la clave cargada, o la causa no tiene dueño (por ejemplo una dada de
alta por API todavía sin abogado), se omiten y se llama igual, porque api-pjud
consulta y sincroniza sin login. Por eso el estado `sin_credenciales` ya no se
produce desde el backend. La clave no se escribe en el diagnóstico ni en los logs.

#### Alta individual de causas por API

`POST /api/v1/causas` (solo usuario de integración; una persona recibe 403) da de
alta UNA causa en Mis Causas. Campos: `materia`, `rol`, `tribunal` (obligatorios) y
`tipo_causa`, `ruc`, `fecha_ingreso`, `caratulado`, `estado_causa`, `institucion`.
Necesita `permite_escritura` en la key. Si el `rol + tribunal` ya está en la cartera
devuelve esa causa sin tocarla (`creada: false`).

**Nace sin abogado, y no hay forma de indicarlo**: el body no tiene RUT y un campo
extra es 422. El RUT de una causa del Excel es el de su archivo, pero esta vive
dentro del archivo de la cartera vigente (de otro abogado, o de ninguno), así que
`Causa.rut_efectivo` mira `origen_dato == "api"` y devuelve `rut_asignado` (nulo) en
vez del RUT del origen. Todo lo que muestre o entregue el RUT de una causa debe usar
`rut_efectivo`; sin RUT, `incluir_credenciales` no entrega credencial para ella.

**Se asigna cuando llega un estado diario** que la trae (`rol + tribunal`): el cruce
(`CarteraSyncService._asignar_rut_desde_estado_diario`) copia el RUT de ese archivo a
`rut_asignado`. Solo el estado diario asigna (no movimientos ni audiencias), el
primero en traerla gana, y un archivo sin RUT no asigna.

**Sobrevive a una carga del Excel de Causas**: `CausaImportService` las vuelve a
poner en la cartera nueva con su abogado, salvo que el Excel ya las traiga (entonces
son del Excel y de su abogado). Se facturan como cualquier causa vigente de la cartera.

### reCAPTCHA v3 en los formularios públicos

Son cuatro y no tienen límite de intentos: los dos logins,
`recuperar-password` —que además manda un correo de verdad en cada llamada— y
`restablecer-password`. `app/core/recaptcha.py` los cubre, y lo comparten los
dos servicios igual que `password_policy.py`.

**Apagado mientras no haya llaves.** `activo()` exige las DOS
(`RECAPTCHA_SITE_KEY` y `RECAPTCHA_SECRET_KEY`), y sin ellas no sale ni una
petición a Google. Media configuración cuenta como apagado y se avisa al
arrancar: con solo el secret nadie podría entrar, con solo la site key la
verificación sería teatro.

Se engancha como dependencia de la ruta, no dentro del handler:

```python
dependencies=[Depends(recaptcha.verificado(recaptcha.ACCION_LOGIN))]
```

Así corta antes de que el handler abra la sesión maestra, resuelva el tenant y
corra un bcrypt de ~300 ms — que es justo el costo que el captcha existe para
evitar—, y queda declarado en la firma, donde se ve en el diff. **La función de
la dependencia es `def` y no `async def`**: los endpoints son sincrónicos, así
que FastAPI la corre en el threadpool; declarada `async`, el `requests.post`
bloquearía el event loop y cada login congelaría el servidor mientras Google
tarde.

El token viaja en el header `X-Recaptcha-Token`, no en el cuerpo: así los
cuatro schemas, el OpenAPI y los modelos TypeScript quedan intactos.

Tres decisiones que sostienen esto:

**Lo que Google opina se respeta; lo que no alcanzó a opinar se deja pasar.**
Es la única distinción del módulo. Un puntaje bajo, una acción que no calza o
un token reusado son rechazos. Un timeout, un 500 o un secret mal pegado **no**:
se aprueba y se grita en el log. Fail-closed cambiaría una caída de Google por
una caída total del producto, en la que ni el administrador puede entrar a
arreglarla, y lo que se pierde mientras tanto es volver al nivel de protección
que el sistema tenía antes de esto. `RECAPTCHA_FALLA_ABIERTA=false` lo invierte
para estar bajo ataque.

**Se valida la `action`.** Va firmada dentro del token y cada endpoint declara
la suya. Sin esto, un atacante abre `restablecer-clave` —pública, carga sin
credenciales—, deja que le acuñen un token con puntaje de humano y lo reusa
contra el login para su fuerza bruta: misma llave, mismo dominio, mismo
puntaje, indistinguible salvo por ese campo.

**La site key la sirve el backend** (`GET /auth/recaptcha`, público) en vez de
compilarse en los siete `environment.ts`. La site key y el secret son un par:
separarlos en repositorios con ciclos de despliegue distintos garantiza que
algún día no coincidan, y un par desincronizado falla el 100% de las
verificaciones con un error que no apunta a su causa. Además encender o apagar
pasa a ser una variable de entorno en vez de reconstruir tres imágenes Angular.

En el frontend el token lo pide **el interceptor**, no los componentes: se
acuña milisegundos antes del POST, y con eso la vida útil de dos minutos del
token deja de importar. El cliente nunca falla abierto — ante cualquier
problema manda la petición sin token y decide el servidor, que es el único lado
donde la decisión no se puede falsificar.

**El APK queda fuera.** Su WebView corre desde `https://localhost`, origen que
no está registrado en la consola de Google, así que el servicio ni carga el
script en nativo (`Capacitor.isNativePlatform()`) y la petición sale sin token.
Con el rechazo encendido, **el APK no puede iniciar sesión**. No hay forma
segura de eximirlo: cualquier marca que la app enviara la copia un atacante, y
eximir por esa marca es apagar el captcha para todos. Por eso se estrena en
modo monitor (`RECAPTCHA_SOLO_REGISTRAR`), que mide cuánto tráfico legítimo
llega sin token antes de bloquear nada — ver DEPLOY.md.

## Frontend - Angular 19

```
frontend/src/app/
├── app.config.ts                   # Providers (router, http, interceptors)
├── app.routes.ts                   # Lazy loading routes
├── core/                           # Singleton services
│   ├── guards/
│   │   └── auth.guard.ts           # Protege rutas autenticadas
│   ├── interceptors/
│   │   ├── auth.interceptor.ts     # Agrega Bearer token + refresh
│   │   └── error.interceptor.ts    # Manejo centralizado de errores
│   ├── services/
│   │   ├── auth.service.ts         # Autenticación, signals
│   │   └── notification.service.ts # Alertas con signals
│   ├── utils/
│   │   └── password.ts             # Copia de la política, para mostrarla
│   └── models/                     # Interfaces TypeScript
├── features/
│   ├── auth/
│   │   ├── login.component.ts      # Login page
│   │   ├── cambiar-clave.component.ts     # Cambio obligatorio (provisoria)
│   │   ├── recuperar-clave.component.ts   # "Olvidé mi contraseña" (paso 1)
│   │   └── restablecer-clave.component.ts # Destino del enlace (paso 2)
│   ├── layout/
│   │   └── layout.component.ts     # Sidebar + topbar + outlet
│   └── estado-diario/
│       ├── services/
│       │   └── estado-diario.service.ts
│       └── components/
│           ├── origenes-list/      # Lista de archivos cargados
│           ├── upload-form/        # Upload XLS/XLSX
│           ├── movimientos-list/   # Vista de movimientos filtrada
│           └── movimiento-detail/  # Detalle + acciones + agenda
└── shared/                         # Componentes reutilizables (via CSS)
```

### Patrones Angular

- **Standalone Components**: Sin NgModules
- **Signals**: Estado reactivo en services y components
- **Lazy Loading**: Cada ruta carga su componente bajo demanda
- **Functional Guards/Interceptors**: Sin clases
- **Tailwind CSS**: Design system via CSS components layer

## Base de Datos

### Base principal (`estado_diario`)

```
┌────────────────────────────┐
│          cliente           │   Un estudio contratante.
├────────────────────────────┤
│ cliente_id (PK)            │
│ nombre                     │
│ rut          ← cifrado     │
│ rut_hash     ← por acá se busca en el login (UNIQUE)
│ correo       ← cifrado     │
│ guid         ← identifica su base y su casilla (UNIQUE)
│ base_datos   ← estado_diario_<guid>
│ estado_aprovisionamiento   ← en_cola | creando | listo | error
│ dias_retencion_log         ← override de la política global
│ activo                     ← suspendido = no entra nadie, no se borra nada
└─────────────┬──────────────┘
              │ 1:1
   ┌──────────┴───────────────────────────────────┐
   │ configuracion_correo   (casilla IMAP, una por cliente)
   │ configuracion_smtp / _google
   │        cliente_id NULL = fila global del sistema
   │ configuracion_whatsapp (la cuenta de cada estudio, una por cliente;
   │        sin fila no se envía. cliente_id NULL = la antigua de la
   │        plataforma: ya no envía, solo valida respuestas viejas)
   └──────────────────────────────────────────────┘

   usuario                → administrador de la PLATAFORMA (no opera causas)
   configuracion_sistema  → parámetros globales, una sola fila
   factura                → la factura mensual de un cliente, con el PDF
                            entregado y los datos del cliente COPIADOS
                            (numero UNIQUE; cliente_id+periodo UNIQUE entre
                            las no anuladas)
   factura_detalle        → una fila por concepto (cada materia, y las dos
                            cortes) con cantidad y valor unitario COPIADO
   pago                   → cada intento de pago con Webpay de una factura,
                            incluidos los rechazados y los abandonados
                            (token UNIQUE; buy_order propio de cada intento)
   tarifa_cliente         → el precio por concepto de cada cliente
                            (cliente_id, concepto) UNIQUE; sin fila se cobra
                            el valor por defecto de la plataforma
```

### Base de cada cliente (`estado_diario_<guid>`)

Las 18 tablas operativas. El esquema es idéntico en todas; lo que cambia es a
cuál se conecta la request.

```
┌──────────────┐     ┌───────────────────────┐     ┌──────────────┐
│   usuario    │     │  estado_diario_origen  │     │ jurisdiccion │
├──────────────┤     ├───────────────────────┤     ├──────────────┤
│ id (PK)      │◄────│ usuario_carga_id (FK) │     │ id (PK)      │
│ usuario ←cif.│     │ id (PK)               │     │ nombre       │
│ usuario_hash │     │ rut                   │     └──────┬───────┘
│ correo  ←cif.│     │ fecha                 │            │
│ password_hash│     │ nombre_archivo        │            │
│ nombre       │     │                       │            │
│ apellido     │     │ fecha_carga           │            │
│ activo       │     └───────────┬───────────┘            │
│ rol          │                 │ 1:N                    │
└──────┬───────┘     ┌───────────┴───────────┐            │
       │             │    estado_diario      │            │
       │             ├──────────────────────-┤            │
       │             │ id (PK)               │            │
       ├─────────────│ estado_diario_origen_id│            │
       │             │ jurisdiccion_id (FK)──────────────-─┘
       │             │ rol, caratulado       │
       │             │ tribunal, estado      │
       ├─────────────│ usuario_leido_id (FK) │
       ├─────────────│ usuario_pendiente_id  │
       │             │ leido, pendiente      │
       │             │ nivel_pendiente       │
       │             └───────────┬───────────┘
       │                         │ 1:N
       │             ┌───────────┴───────────┐
       │             │ estado_diario_agenda   │
       │             ├───────────────────────┤
       │             │ id (PK)               │
       │             │ estado_diario_id (FK)  │
       ├─────────────│ usuario_registro_id   │
       │             │ detalle               │
       │             │ fecha_hora            │
       │             │ enviado               │
       │             └───────────────────────┘
       │
       │             ┌───────────────────────────┐
       │             │ api_llamado_estado_diario  │
       │             ├───────────────────────────┤
       │             │ id (PK)                   │
       │             │ endpoint                  │
       │             │ estado_diario_id (FK)      │
       │             │ json_request/response      │
       │             │ exito, mensaje_error       │
       │             │ fecha_registro             │
       │             └───────────────────────────┘
```

## API Endpoints

### Autenticación
| Método | Ruta                          | Descripción                        |
|--------|-------------------------------|------------------------------------|
| POST   | /api/v1/auth/login            | Login de cliente (rut + usuario)   |
| POST   | /api/v1/auth/refresh          | Renovar token (cualquier ámbito)   |
| GET    | /api/v1/auth/me               | Info usuario actual                |
| POST   | /api/v1/auth/cambiar-password | Cambiar la clave provisoria        |
| POST   | /api/v1/auth/admin/login      | Login del admin de la plataforma   |
| GET    | /api/v1/auth/admin/me         | Info del admin actual              |

### Consola de administración de la plataforma

Exige administrador del sistema con la clave ya definitiva. Opera sobre la base
principal; algunas operaciones abren además la base del cliente indicado.

| Método   | Ruta                                              | Descripción                          |
|----------|---------------------------------------------------|--------------------------------------|
| GET      | /api/v1/admin/dashboard                           | KPIs y actividad por cliente         |
| GET/POST | /api/v1/admin/clientes                            | Listar / dar de alta un cliente      |
| GET/PUT  | /api/v1/admin/clientes/{id}                       | Ficha del cliente                    |
| GET      | /api/v1/admin/clientes/{id}/aprovisionamiento     | Estado real de su base de datos      |
| POST     | /api/v1/admin/clientes/{id}/aprovisionamiento/reintentar | Reintentar el alta que falló  |
| POST     | /api/v1/admin/clientes/{id}/suspender \| reactivar | Corta el acceso; no borra nada      |
| GET/PUT  | /api/v1/admin/clientes/{id}/inbox                 | Casilla de ingesta del cliente       |
| POST     | /api/v1/admin/clientes/{id}/inbox/probar          | Probar la conexión IMAP              |
| GET/POST | /api/v1/admin/clientes/{id}/usuarios              | Usuarios, **en la base del cliente** |
| PUT      | /api/v1/admin/clientes/{id}/usuarios/{uid}        | Editar / resetear clave              |
| GET      | /api/v1/admin/facturacion/facturas                | Listado con filtros                  |
| GET      | /api/v1/admin/facturacion/facturas/{id}           | Detalle completo de una factura      |
| GET      | /api/v1/admin/facturacion/facturas/{id}/pdf       | Descargar el PDF guardado            |
| POST     | /api/v1/admin/facturacion/facturas/{id}/anular    | Anular sin liberar el número         |
| POST     | /api/v1/admin/facturacion/facturas/{id}/pagada    | Marcar / desmarcar como pagada       |
| GET      | /api/v1/admin/facturacion/facturas/{id}/pagos     | Intentos de pago con Webpay          |
| GET      | /api/v1/admin/facturacion/estimacion              | Cuánto saldría si se facturara ahora |
| POST     | /api/v1/admin/facturacion/generar                 | Generar el período a mano            |
| GET/PUT  | /api/v1/admin/facturacion/clientes/{id}/tarifas   | Tarifas del cliente                  |
| GET/PUT  | /api/v1/configuracion-transbank                   | Credenciales de Webpay (API key cifrada) |

### Dentro del estudio

| Método  | Ruta                                  | Quién                  |
|---------|---------------------------------------|------------------------|
| GET     | /api/v1/usuarios                      | admin del estudio      |
| GET     | /api/v1/usuarios/permisos             | admin del estudio      |
| PUT     | /api/v1/usuarios/{id}/permisos        | admin del estudio      |
| GET     | /api/v1/configuracion-correo          | admin del estudio (solo lectura) |
| GET     | /api/v1/configuracion-correo/log      | admin del estudio      |
| GET     | /api/v1/facturas                      | cualquiera del estudio (solo lectura) |
| GET     | /api/v1/facturas/{id}/pdf             | cualquiera del estudio |
| GET     | /api/v1/pagos/disponible              | si Webpay está encendido |
| POST    | /api/v1/pagos/webpay/{factura_id}     | inicia el pago de una factura propia |
| POST    | /api/v1/pagos/webpay/retorno          | **público**: lo llama el navegador que vuelve de Webpay |

No existen `POST /usuarios` ni `PUT /configuracion-correo`: crear cuentas y
configurar la casilla son de la plataforma.
| GET/PUT  | /api/v1/admin/configuracion/sistema               | Política de permanencia del log      |
| POST     | /api/v1/admin/configuracion/sistema/purgar-log    | Purgar la bitácora de todos          |

### Estado Diario
| Método | Ruta                                        | Descripción                  |
|--------|---------------------------------------------|------------------------------|
| GET    | /api/v1/jurisdicciones                      | Listar jurisdicciones        |
| GET    | /api/v1/estado-diario/origenes              | Listar orígenes paginados    |
| POST   | /api/v1/estado-diario/upload                | Subir archivo XLS/XLSX       |
| DELETE | /api/v1/estado-diario/origenes/{id}         | Eliminar origen              |
| GET    | /api/v1/estado-diario/origenes/{id}/movimientos | Movimientos de un origen |
| GET    | /api/v1/estado-diario/no-leidos             | Movimientos no leídos        |
| GET    | /api/v1/estado-diario/leidos                | Movimientos leídos           |
| GET    | /api/v1/estado-diario/pendientes            | Movimientos pendientes       |
| POST   | /api/v1/estado-diario/{no-leidos\|leidos\|pendientes}/buscar | Igual que el GET, filtros en el body (`roles` hasta 10.000; el GET admite 300 y la URL no soporta más) |
| POST   | /api/v1/estado-diario/cortes/buscar, /api/v1/causas/buscar, /causas/resumen/buscar, /causas/cortes/buscar, /audiencias/buscar, /audiencias/resumen/buscar, /movimientos/buscar, /movimientos/resumen/buscar | Igual que su GET, filtros (incl. `roles`, hasta 10.000) en el body |
| GET    | /api/v1/estado-diario/{id}                  | Detalle de movimiento        |
| POST   | /api/v1/estado-diario/{id}/leido            | Marcar como leído            |
| POST   | /api/v1/estado-diario/{id}/pendiente        | Marcar como pendiente        |
| GET    | /api/v1/estado-diario/{id}/agendas          | Listar agendas               |
| POST   | /api/v1/estado-diario/{id}/agenda           | Crear entrada de agenda      |
| GET    | /api/v1/whatsapp/webhook/meta/{clave}       | Verificación webhook Meta    |
| POST   | /api/v1/whatsapp/webhook/{meta\|twilio\|whapi}/{clave} | Webhook de WhatsApp de un estudio (público) |
| POST   | /api/v1/estado-diario/request-wa, /request-tw | Webhooks antiguos (públicos): solo respuestas a mensajes de la cuenta de la plataforma |
| GET/PUT | /api/v1/configuracion-whatsapp             | Cuenta de WhatsApp del estudio (exige `puede_configurar_whatsapp`) |
| POST   | /api/v1/configuracion-whatsapp/{probar-conexion\|configurar-webhook} | Prueba lo guardado / conecta el canal de Whapi |
| GET    | /api/v1/whatsapp/estado                     | Si el estudio puede enviar, y por qué no |
| GET    | /api/v1/whatsapp/{conversaciones\|mensajes\|resumen} | Mensajes de WhatsApp del estudio (en la consola, `/api/v1/admin/whatsapp/...`) |
| POST   | /api/v1/causas/pjud/callback                | Callback api-pjud (público)  |
| GET    | /api/v1/causas/cortes/pjud/por-ingreso      | Causa de Apelaciones de la cartera por número de ingreso y corte (botón "Detalle PJUD" del estado diario de Corte) |

`/causas/pjud/callback` lo llama api-pjud al terminar un `sincronizar_*` (la URL
va en `callback_url`, armada con `PUBLIC_BASE_URL`). Body `{"exito": true,
"job_id"}` o `{"exito": false, "mensaje_error", "job_id"}`. El job se guarda al
encolar en `pjud_sincronizacion` (base principal) y el callback lo cierra
(`listo`/`error`); el estado de las causas se lee de esa tabla y no de
`consultar_*`. Solo se valida que el `job_id` exista; un job `sincronizando` sin
aviso vence a los 15 minutos.

### WhatsApp: la cuenta es de cada estudio

Cada estudio envía desde **su** número y con **su** proveedor (Meta, Twilio o Whapi).
No hay cuenta de la plataforma de respaldo: sin configuración, o con el envío
desactivado, sus recordatorios no salen. La configura desde la app del estudio
(`/whatsapp/configuracion`) quien tenga `usuario.puede_configurar_whatsapp`, permiso que
se marca en la consola, en la pestaña Usuarios del cliente.

**Envío.** `jobs/enviar_recordatorios_whatsapp.py` recorre los clientes cada 5 minutos,
con un candado de PostgreSQL para que dos corridas no se superpongan. `WhatsappService`
toma la fila de `configuracion_whatsapp` de ese cliente y confirma después de cada
mensaje. Solo envía lo que venció desde `activado_en`: activar no dispara los atrasados.
Un error queda en `estado_diario_agenda.mensaje_error` y se reintenta.

Los proveedores están en `services/whatsapp_proveedores.py`, una clase cada uno con
`falta`, `probar` y `enviar`; agregar otro es agregar una clase y su webhook.

- *Meta*: plantilla aprobada con 2 variables (rol, detalle) y un `quick_reply` por botón.
- *Twilio*: Content SID; recibe además `{{3}}`, el id del movimiento, para el id del botón.
- *Whapi* (<https://whapi.cloud>): no es la API oficial, funciona como un dispositivo
  vinculado. Texto armado por el sistema y hasta 3 botones, sin plantilla que aprobar.

**Webhooks.** `{PUBLIC_BASE_URL}/api/v1/whatsapp/webhook/{proveedor}/{clave}`. La `clave`
(aleatoria, `configuracion_whatsapp.webhook_clave`) dice de qué estudio es, y el callback
solo puede entrar a la base de ese estudio. Es un identificador, no la autenticación:

| Proveedor | Se valida con | Cómo se registra |
|---|---|---|
| Meta | `X-Hub-Signature-256` (App Secret) y, en el GET, `hub.verify_token` | a mano; suscribir `messages`. Guardar **antes** de verificar |
| Twilio | `X-Twilio-Signature` (Auth Token) | a mano, en «When a message comes in» |
| Whapi | cabecera `X-Webhook-Secreto`, generada por el sistema (Whapi no firma) | botón «Configurar webhook», que conserva los demás webhooks del canal |

En Meta y Twilio la validación se puede apagar; en Whapi no.

- **No llevan `get_db_tenant`.** Esa dependencia arrastra `HTTPBearer()`, que
  responde 403 antes de entrar al handler cuando falta `Authorization`, y ningún
  proveedor la manda.
- Orden: primero la firma, después la base del estudio. Un callback falso se rechaza sin
  abrir ninguna conexión.
- Whapi avisa de **todos** los chats del número. Solo se guarda lo de personas a las que
  el estudio ya escribió; grupos, mensajes propios y desconocidos se descartan.
- El recordatorio se ubica por el id del mensaje citado =
  `estado_diario_agenda.whatsapp_mensaje_id`.
- Botón "Resuelto" (se reconoce por su texto): marca el movimiento leído y finaliza el
  recordatorio. Cualquier otro posterga: crea una copia y finaliza el anterior. Los
  minutos salen del **texto** («Recordar en 5 min», «1 hora», «2 días»); si no trae una
  duración, del `payload` numérico (en Meta, `plantilla_botones`, p. ej. `0,60,1440`).
- Estados de entrega y texto libre quedan en `whatsapp_log` y se responde 200.

**Webhooks antiguos.** `/estado-diario/request-wa` y `request-tw` eran de la cuenta única
de la plataforma. Solo atienden respuestas a mensajes anotados en `whatsapp_mensaje`,
tabla que ya no se escribe. Se pueden borrar, junto con la fila de `cliente_id NULL`,
cuando nadie vaya a contestar un mensaje anterior al cambio.

**Registro de mensajes (`whatsapp_log`).** Es lo que dibuja la pantalla WhatsApp
—un chat por número, el gráfico por día y los filtros— en las apps de los estudios
y en la consola. Lo escribe `whatsapp_log_service.py` para los tres proveedores, con
sesión propia y sin dejar escapar errores: si falla, el envío y el webhook siguen.

- *Enviado*: el proveedor aceptó el mensaje. Los avisos de entrega lo pasan a
  entregado, leído o **erróneo**. Meta y Whapi los mandan solos; a Twilio se le piden con
  `StatusCallback`, únicamente si `PUBLIC_BASE_URL` es https.
- *Erróneo* al enviar: una fila por recordatorio, código y día, con `intentos`. El
  cron reintenta cada 5 minutos y serían 288 filas diarias.
- *Recibido*: botones y texto libre, sin repetir por `mensaje_id`. El estudio es
  el dueño de la URL a la que llegó. Por las URL antiguas sale del mensaje citado; si no
  cita uno, queda sin estudio y lo ve solo la consola.
- **Aislamiento**: está en la base principal, así que la API de los estudios impone
  a cada consulta el `cliente_id` del token y no lo acepta como parámetro.
- El texto es rol y detalle: la redacción de la plantilla la tiene el proveedor.
- La borra `purgar_logs`, con el mismo plazo que la bitácora del estudio.
- El componente `shared/components/whatsapp-chat` es una copia idéntica en
  `frontend`, `ionic_app` y `admin_app`: un cambio va en los tres.

- Las llamadas atribuidas a un cliente quedan en su `api_llamado_estado_diario`.
  Las que no se pueden atribuir (firma inválida, mensaje desconocido) quedan **solo
  en el log de la aplicación**: esa tabla vive en la base de un cliente, y ahí
  todavía no se sabe cuál.

## Facturación

**Una factura por cliente y por mes.** Se cobra por cantidad de causas de la
cartera vigente, con una línea del detalle por cada concepto:

| Concepto | Qué cuenta |
|----------|------------|
| Una fila por materia (Civil, Cobranza, Familia, Laboral, Penal) | causas **vigentes** de esa materia |
| Corte de Apelaciones | todas las causas de esa corte |
| Corte Suprema | todas las causas de esa corte |

Las de materia se cuentan **solo si están vigentes**; las de corte se cuentan
todas. No es un descuido: "Fallada" en una corte dice que se falló ese recurso,
no que la causa salió de la cartera del estudio, y el reporte deja de traerla
cuando eso pasa.

**El precio es del contrato, no del producto.** Cada cliente tiene sus tarifas
en `tarifa_cliente`, y un concepto sin fila se cobra al valor por defecto de la
plataforma ($1 materia, $2 Apelaciones, $3 Suprema). Ausencia de fila **no es
precio cero**: obligar a sembrar tres filas por cliente nuevo facturaría en $0 a
cualquier alta a la que se le olvidara configurarlas. La resolución de una
materia va de lo específico a lo general — `materia:Familia` → `materia` →
plataforma —, para que quien cobra distinto lo penal declare una sola fila y
nadie más tenga que enumerar sus cinco materias.

**Se genera el día 1 y queda escrita.** Por lo de la sección anterior —la
cartera es una foto que se reemplaza— el período de marzo no se puede
reconstruir en junio: ese archivo ya no está en la base. Así que el día 1 se
cuenta una vez, se aplican las tarifas del cliente y se escribe la factura con
su detalle (`factura` + `factura_detalle`, base principal), todo en una
transacción. Lo que se muestre después sale de ahí y no de volver a contar.

El job del día 1 factura **el mes que terminó**: correr el 1 de agosto crea el
período `2026-07-01`.

Cada línea guarda la cantidad **y el valor unitario que usó**. Sin la cantidad,
una factura discutida no se puede explicar; sin el valor, renegociar el precio
reescribiría el detalle de todos los meses anteriores.

**Qué se entiende por "las causas activas del período".** La cartera no tiene
fecha de alta ni de baja: `causa` solo sabe de qué archivo salió. Lo que se
factura es la cartera vigente **según el último Excel cargado al momento de
generar**. Es una aproximación al mes calendario y es la única disponible con
los datos que entrega el Poder Judicial; por eso la fecha de ese archivo viaja
en la factura (`fecha_archivo_causas`) y se muestra: un cliente que dejó de
cargar el Excel se está facturando con una cartera vieja.

Un cliente cuya base no responde **no se factura** y se informa, en vez de
recibir una factura en cero: gastaría un número del correlativo en un documento
que nadie debería mandar, y un mes en cero por caída se ve idéntico a un mes sin
causas. El job devuelve código 1 cuando hay alguno, para que el cron lo reporte;
volver a correrlo salta a los que ya tienen factura.

Es idempotente por el índice único `(cliente_id, periodo)` sobre las no anuladas
más el salto de los que ya la tienen: dispararlo dos veces el día 1 no cobra dos
veces. El índice es **parcial** porque rehacer un período anula la factura
anterior y emite otra; las dos comparten cliente y período, y lo que no puede
haber es dos cobrables del mismo mes.

La consola muestra además el **período en curso como estimación**, contándolo al
momento, sin escribir nada y marcado como tal. Es la pregunta que se hace el 20
del mes —cuánto va a salir la factura— y responder "no hay datos" haría parecer
que el módulo no funciona.

## Cruce de los reportes contra la cartera

Los tres Excel del PJUD hablan de las mismas causas y ninguno las trae todas.
`app/services/cartera_sync_service.py` las junta: rellena campos vacíos,
actualiza el estado y da de alta en `causa` / `causa_corte` lo que la cartera no
tenga. Corre al cerrar **cada** importación, dentro de su misma transacción, y
además hay un job (`app.jobs.sincronizar_cartera`) para lo ya cargado.

**La llave es `rol + tribunal`**, medido sobre una cartera real de 12.248 causas:

| Llave | Combinaciones |
|-------|--------------:|
| `rol` | 9.734 |
| `rol + materia` | 9.875 |
| `rol + tribunal` | **10.595** |
| `rol + tribunal + materia` | 10.595 |

El rol se renumera en cada tribunal —`C-17-2021` existe a la vez en ocho
juzgados civiles— y agregarle la materia a la llave da el número idéntico: el
tribunal ya determina la materia. De ahí sale también cómo se deduce la materia
de una causa que llega del estado diario, que no la trae pero sí trae tribunal.

Las repeticiones que quedan bajo esa llave son la MISMA causa repetida en el
Excel: en cero de esos grupos difiere el caratulado. Por eso el cruce actualiza
todas las filas de un grupo, y por eso la facturación cuenta causas distintas y
no filas.

**Una fila sin rol o sin tribunal se omite.** Sin las dos partes no hay llave. No
es teórico: el importador viejo guardaba las causas de corte en la tabla
`estado_diario`, con el rol en formato de corte y el tribunal vacío; sin esa
guarda entraban a la cartera como causas de materia sin materia, y se
facturaban.

**En corte la llave se construye.** Causas y Movimientos traen `Rol` y `Era` en
columnas separadas; el estado diario los trae pegados (`Civil-2786-2026`), así
que se parsea `<materia>-<rol>-<era>` y se cruza por `rol + era + corte`. Suprema
no trae columna Corte —hay una sola— y ahí la llave es `rol + era`.

**Qué puede aportar cada reporte**, que no es simétrico:

| Reporte | ¿Trae estado? |
|---------|---------------|
| Causas | Sí, salvo Cobranza |
| Movimientos | Sí, en todas las hojas |
| Estado Diario | Solo Penal y Familia |
| Estado Diario Corte | **Nunca**: no tiene la columna |

En la práctica el estado lo mueve Movimientos. Gana el archivo con `origen.fecha`
más reciente; con fechas iguales manda Causas, que es el reporte que define la
cartera. Un nulo nunca pisa a un valor existente.

Cada fila lleva `origen_dato` y `enriquecida_en`: una causa deducida se factura
igual que las demás, y al discutir una factura hay que poder decir de dónde
salió.

### El documento

Todo lo que se imprime queda **copiado** en `factura`: la razón social, el RUT,
el giro y la dirección del cliente, y en cada línea del detalle la cantidad y el
valor unitario. Una factura emitida no puede cambiar porque el cliente se mudó,
porque se le subió la tarifa o porque el estudio cerró tres causas.

El PDF se guarda entero (`factura.pdf`) y se devuelve ESE al descargar, no uno
regenerado: un cambio en el dibujo o en el formato de los números bastaría para
que la copia que el cliente tiene en su correo y la que descarga hoy dejaran de
ser el mismo documento.

**Sobre "no modificable".** El PDF sale con la edición, la copia y las
anotaciones bloqueadas por los permisos del formato, con una clave de
propietario derivada de `BACKEND_SECRET_KEY` (no guardada). Eso **disuade, no
impide**: los permisos de PDF los ignora cualquier herramienta libre y así está
diseñado el formato. La garantía real es la copia guardada. Para que la
alteración sea detectable sin tenerla al lado hace falta una firma digital con
certificado, no más permisos.

El correlativo es global y se asigna con `LOCK TABLE factura IN EXCLUSIVE MODE`
en vez de una secuencia: **una secuencia deja huecos** cuando la transacción se
deshace —los `nextval` no se revierten— y un talonario al que le falta el 47 es
algo que después nadie puede explicar. Por lo mismo, anular no borra ni libera
el número.

No es un DTE del SII: no lleva folio autorizado (CAF) ni timbre electrónico, y
el pie del PDF lo dice.

## Tareas programadas

Todas recorren los clientes activos y abren una sesión por base. Un cliente con
la base caída no impide que se procesen los demás; los que todavía no tienen la
base lista se saltan.

```
*/15 * * * *  docker exec ed_backend python -m app.jobs.revisar_correo
*/5  * * * *  docker exec ed_backend python -m app.jobs.enviar_recordatorios_whatsapp
30 3 * * *    docker exec ed_backend python -m app.jobs.purgar_logs
0  4 1 * *    docker exec ed_backend python -m app.jobs.generar_facturacion
15 2 * * *    docker exec ed_backend python -m app.jobs.sincronizar_cartera
30 5 * * *    docker exec ed_backend python -m app.jobs.suspender_morosos
```

La revisión de correo corre en **cada pasada** del cron y no una vez al día: el
estado diario no llega siempre a la misma hora, y una revisión única dejaba sin
importar todo lo que llegara después. La hora que fija cada cliente desde la UI
es un piso —antes de ella no se revisa—, no una cita. Repetir es inofensivo:
el IMAP se consulta con `UNSEEN`, lo procesado se marca leído, y el log y los
importadores descartan lo repetido.

## Migración desde la versión de una sola base

Una instalación anterior tiene todo en `estado_diario`. Convertirla en el primer
cliente es un job de un solo uso:

```bash
# Primero en seco: cuenta lo que movería, no escribe nada
python -m app.jobs.migrar_a_multitenant --nombre "Estudio X" --rut 76543210-K --ensayo
python -m app.jobs.migrar_a_multitenant --nombre "Estudio X" --rut 76543210-K
```

Aparta las tablas viejas como `_legacy_*`, crea el esquema nuevo de la base
principal, da de alta el cliente con su base, y copia usuarios (cifrándolos) y
las 10 tablas operativas **conservando los id**, para que las referencias entre
ellas sigan apuntando a lo mismo.

**No borra nada**: lo viejo queda con el prefijo `_legacy_` para poder comparar.
Se elimina a mano una vez verificada la migración. Se puede repetir si falla a
la mitad; lo que no se puede es correrlo dos veces para crear dos clientes.

Hay que correrlo **antes** de levantar el backend nuevo contra esa base: el
esquema viejo tiene `usuario` y `configuracion_correo` con otra forma y el
arranque las dejaría sin las columnas que el código espera.
