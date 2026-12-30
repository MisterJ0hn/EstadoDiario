"""Creación y actualización del esquema, sin Alembic.

En este repositorio NO hay migraciones: el esquema se mantiene desde el código
al arrancar la aplicación (base principal) y al aprovisionar un cliente (base
de tenant). `Base.metadata.create_all()` crea tablas nuevas pero **nunca altera
una tabla que ya existe**, así que toda columna agregada después va declarada
acá además de en el modelo.

**Agregar una columna son tres pasos**:
1. la columna en el modelo SQLAlchemy;
2. una entrada en `COLUMNAS_NUEVAS_TENANT` o `COLUMNAS_NUEVAS_MAESTRA`, según
   en qué base viva la tabla;
3. si el modelo la marca `index=True`, una entrada en los `INDICES_*`.
Saltarse el paso 2 funciona en una base recién creada y falla en producción con
`UndefinedColumn`.

Producción corre PostgreSQL 9.2, que no entiende `ADD COLUMN IF NOT EXISTS`
(9.6) ni `CREATE INDEX IF NOT EXISTS` (9.5): la idempotencia se resuelve a mano
consultando `information_schema` y `pg_indexes` antes de cada ALTER/CREATE.
"""

import logging

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.core.database import BaseMaestra, BaseTenant

logger = logging.getLogger(__name__)


# (tabla, columna, tipo SQL). Lo que create_all() no puede agregar a una tabla
# que ya existe: en la base principal, y en CADA base de cliente ya creada.
COLUMNAS_NUEVAS_MAESTRA: list[tuple[str, str, str]] = [
    # IPs desde las que puede usarse una API key. Nula = cualquiera.
    ("api_key", "ips_permitidas", "TEXT"),
    # Entrega de credenciales del OJV al sistema externo. Apagado por defecto.
    ("api_key", "expone_credenciales_pjud", "BOOLEAN DEFAULT FALSE NOT NULL"),
    ("api_key", "llave_publica_pem", "TEXT"),
    # Estado del aprovisionamiento: distingue un alta completa de una que
    # falló a la mitad. Las filas anteriores son clientes que sí quedaron
    # operativos, por eso el DEFAULT las deja en 'listo'.
    ("cliente", "estado_aprovisionamiento", "VARCHAR(20) DEFAULT 'listo'"),
    ("cliente", "error_aprovisionamiento", "TEXT"),
    ("cliente", "fecha_aprovisionamiento", "TIMESTAMPTZ"),
    # Las tres configuraciones que pasaron de ser únicas del sistema a admitir
    # una fila por cliente. En una instalación que viene de la versión de una
    # sola base, estas tablas YA existen sin la columna: la fila que traen
    # queda con cliente_id nulo, que es exactamente la fila global.
    ("configuracion_smtp", "cliente_id", "INTEGER"),
    ("configuracion_google", "cliente_id", "INTEGER"),
    ("configuracion_whatsapp", "cliente_id", "INTEGER"),
    # Logo del estudio: base64 y su tipo MIME. TEXT porque un PNG de 100 KB
    # son ~137 KB en base64 y VARCHAR obligaría a elegir un límite arbitrario.
    # Estudio o patrocinador, y cuántos abogados contrató. Las filas
    # anteriores son estudios (se les creó más de un usuario), de ahí el
    # DEFAULT; `cal` queda nulo y se interpreta como "sin tope declarado".
    ("cliente", "tipo", "VARCHAR(20) DEFAULT 'estudio'"),
    ("cliente", "cal", "INTEGER"),
    ("cliente", "logo", "TEXT"),
    ("cliente", "logo_mime", "VARCHAR(100)"),
    # Datos comerciales para la cabecera de la factura. Nulos en los clientes
    # anteriores: la factura los omite en vez de imprimir una línea vacía.
    ("cliente", "giro", "VARCHAR(255)"),
    ("cliente", "direccion", "VARCHAR(255)"),
    ("cliente", "comuna", "VARCHAR(100)"),
    ("cliente", "ciudad", "VARCHAR(100)"),
    # La factura pasó de cubrir un rango de fechas a ser mensual. `periodo` va
    # NULL en las órdenes por rango que existieran antes: las rellena
    # `app.jobs.migrar_facturas_mensuales`, que además les arma el detalle.
    ("factura", "periodo", "DATE"),
    ("factura", "estado", "VARCHAR(20) DEFAULT 'emitida'"),
    # Cómo salió el conteo del mes. El DEFAULT deja en 'ok' las facturas
    # anteriores: se emitieron, así que el conteo funcionó.
    ("factura", "origen_estado", "VARCHAR(20) DEFAULT 'ok'"),
    ("factura", "origen_detalle", "VARCHAR(500)"),
    ("factura", "origen_causas_id", "INTEGER"),
    ("factura", "fecha_archivo_causas", "DATE"),
    # Diagnóstico paso a paso de la consulta a api-pjud, agregado después de
    # crear la tabla `pjud_llamado`. Nulo en las filas anteriores.
    ("pjud_llamado", "diagnostico", "TEXT"),
    # Servicio consultado ('Civil' | 'Familia'). Nula en las filas anteriores a
    # que existiera el detalle de Familia: todas eran de Civil.
    ("pjud_llamado", "materia", "VARCHAR(20)"),
    # Suspensión automática por mora. Arranca en 0 —apagada— también en las
    # instalaciones que ya existen: nadie la pidió, así que no puede empezar a
    # suspender clientes por el solo hecho de actualizar.
    ("configuracion_sistema", "dias_mora_suspension", "INTEGER DEFAULT 0"),
    # Tarifas de lista. Los DEFAULT son los valores que estaban en el código,
    # así que una instalación que actualiza sigue cobrando exactamente igual.
    ("configuracion_sistema", "tarifa_materia", "NUMERIC(14,2) DEFAULT 1"),
    ("configuracion_sistema", "tarifa_apelaciones", "NUMERIC(14,2) DEFAULT 2"),
    ("configuracion_sistema", "tarifa_suprema", "NUMERIC(14,2) DEFAULT 3"),
    # Pago con Webpay. Distingue al cliente que suspendió el job de mora del
    # que desactivó una persona, que en la base eran indistinguibles: es lo que
    # impide que pagar una factura reactive a alguien dado de baja a mano. El
    # DEFAULT deja en FALSE a todos los inactivos que ya existen — nadie sabe
    # por qué se los desactivó, así que no se reactivan solos.
    ("cliente", "suspendido_por_mora", "BOOLEAN DEFAULT FALSE"),
    # Consulta al PJUD por cliente. A diferencia de casi todas las banderas, el
    # DEFAULT es TRUE: los clientes que ya existen lo usan y no se les apaga.
    # Los nuevos nacen en FALSE por el default del modelo, no por éste.
    ("cliente", "pjud_habilitado", "BOOLEAN DEFAULT TRUE"),
    # Reintento de un sync con la credencial de otro abogado (ver `PjudSincronizacion`).
    ("pjud_sincronizacion", "intentos_ruts", "TEXT"),
    ("pjud_sincronizacion", "rut_alternativo", "VARCHAR(20)"),
    # WhatsApp pasó de Twilio a la Cloud API de Meta. Las columnas de Twilio
    # quedan en la tabla sin usar (son nulables).
    ("configuracion_whatsapp", "meta_token_cifrado", "TEXT"),
    ("configuracion_whatsapp", "meta_phone_number_id", "VARCHAR(40)"),
    ("configuracion_whatsapp", "meta_verify_token_cifrado", "TEXT"),
    ("configuracion_whatsapp", "meta_app_secret_cifrado", "TEXT"),
    ("configuracion_whatsapp", "meta_version_api", "VARCHAR(10) DEFAULT 'v21.0'"),
    ("configuracion_whatsapp", "plantilla_nombre", "VARCHAR(100)"),
    ("configuracion_whatsapp", "plantilla_idioma", "VARCHAR(10) DEFAULT 'es'"),
    ("configuracion_whatsapp", "plantilla_botones", "VARCHAR(100)"),
    # 'plantilla' (por defecto, el comportamiento histórico) o 'texto'.
    ("configuracion_whatsapp", "modo_envio", "VARCHAR(10) DEFAULT 'plantilla'"),
    # Proveedor de WhatsApp: 'meta' (Cloud API, por defecto) o 'twilio'. Las
    # columnas de Twilio ya existen en las bases antiguas; la verificación de
    # columna existente las deja en paz y en las nuevas las crea.
    ("configuracion_whatsapp", "proveedor", "VARCHAR(10) DEFAULT 'meta'"),
    ("configuracion_whatsapp", "twilio_account_sid", "VARCHAR(64)"),
    ("configuracion_whatsapp", "twilio_auth_token_cifrado", "TEXT"),
    ("configuracion_whatsapp", "twilio_numero_whatsapp", "VARCHAR(40)"),
    ("configuracion_whatsapp", "plantilla_content_sid", "VARCHAR(64)"),
    # WhatsApp por estudio: su URL de webhook, Whapi y desde cuándo envía.
    ("configuracion_whatsapp", "webhook_clave", "VARCHAR(64)"),
    ("configuracion_whatsapp", "webhook_secreto_cifrado", "TEXT"),
    ("configuracion_whatsapp", "whapi_token_cifrado", "TEXT"),
    ("configuracion_whatsapp", "activado_en", "TIMESTAMPTZ"),
]

COLUMNAS_NUEVAS_TENANT: list[tuple[str, str, str]] = [
    # Clave provisoria del usuario del cliente. Los que ya existen tienen su
    # clave definitiva, así que el DEFAULT correcto es FALSE.
    ("usuario", "debe_cambiar_password", "BOOLEAN DEFAULT FALSE"),
    # Cuenta de un sistema externo con API key. Los usuarios que ya existen son
    # personas, de ahí el DEFAULT.
    ("usuario", "es_integracion", "BOOLEAN DEFAULT FALSE"),
    # Nadie configura el WhatsApp del estudio hasta que la consola se lo permita.
    ("usuario", "puede_configurar_whatsapp", "BOOLEAN DEFAULT FALSE"),
    # De qué reporte salió cada fila de la cartera. Las que ya están se
    # cargaron desde el Excel de Causas, de ahí el DEFAULT: marcarlas como
    # deducidas sería mentir sobre su procedencia.
    ("causa", "origen_dato", "VARCHAR(20) DEFAULT 'causas'"),
    ("causa", "enriquecida_en", "TIMESTAMPTZ"),
    # Causa que dejó de venir en el reporte de su abogado. Nula = sigue en él.
    ("causa", "retirada_en", "TIMESTAMPTZ"),
    ("causa_corte", "retirada_en", "TIMESTAMPTZ"),
    ("causa_corte", "origen_dato", "VARCHAR(20) DEFAULT 'causas'"),
    ("causa_corte", "enriquecida_en", "TIMESTAMPTZ"),
    # Tipo de libro del rol de las causas de corte ("Civil" en "Civil-1620-2026").
    ("causa_corte", "tipo_libro", "VARCHAR(50)"),
    # Causa origen (primera instancia) de una apelación, tomada del detalle PJUD.
    ("causa_corte", "origen_rol", "VARCHAR(100)"),
    ("causa_corte", "origen_tribunal", "VARCHAR(255)"),
    ("causa_corte", "origen_causa_id", "INTEGER"),
    ("movimiento_corte", "tipo_libro", "VARCHAR(50)"),
    ("estado_diario_corte", "tipo_libro", "VARCHAR(50)"),
    # Última vez que la causa apareció en algún reporte. Nula en las filas ya
    # cargadas hasta que corra el cruce: no se puede deducir de la nada.
    ("causa", "ultima_actividad", "DATE"),
    ("causa", "origen_actividad", "VARCHAR(20)"),
    # Abogado de una causa dada de alta por API. Nulo en todo lo existente: esas
    # filas toman el RUT de su archivo y nunca leen esta columna.
    ("causa", "rut_asignado", "VARCHAR(20)"),
    # Credencial del OJV con que un sistema externo descargó una causa de API sin
    # abogado (clave cifrada). Nulas en todo lo existente.
    ("causa", "pjud_rut", "VARCHAR(20)"),
    ("causa", "pjud_clave", "VARCHAR(500)"),
    ("causa", "pjud_metodo_login", "INTEGER"),
    # Cartera armada por el cruce porque el estudio no ha cargado el reporte de
    # Causas. FALSE en todo lo que ya existe: esos archivos los subió alguien.
    ("estado_diario_origen", "deducida", "BOOLEAN DEFAULT FALSE"),
    # Credenciales del abogado en la Oficina Judicial Virtual, para
    # `/sincronizar_civil` de api-pjud. Nulas en los usuarios que ya existen:
    # la función queda inactiva para ellos hasta que las carguen en Mi Perfil.
    ("usuario", "pjud_rut", "VARCHAR(20)"),
    ("usuario", "pjud_clave", "VARCHAR(500)"),
    ("usuario", "pjud_metodo_login", "INTEGER DEFAULT 1"),
    # Marca de asistencia a una audiencia, más su auditoría (quién y cuándo).
    # FALSE en todo lo ya cargado: una audiencia sin marca cuenta como
    # inasistencia en el KPI del dashboard, y ese es el estado correcto para el
    # histórico que nadie alcanzó a marcar.
    ("audiencia", "asistio", "BOOLEAN DEFAULT FALSE"),
    ("audiencia", "asistencia_usuario_id", "INTEGER"),
    ("audiencia", "asistencia_marcada_en", "TIMESTAMPTZ"),
    # Usuario propio del cliente de una integración, sin cuenta en `usuario`.
    ("estado_diario", "usuario_pendiente_externo", "VARCHAR(100)"),
    ("estado_diario_agenda", "usuario_registro_externo", "VARCHAR(100)"),
    # Id del mensaje de WhatsApp en Meta (reemplaza a `twilio_sid`, que queda sin usar).
    ("estado_diario_agenda", "whatsapp_mensaje_id", "VARCHAR(255)"),
]

# Lo que se ELIMINA. Al revés que agregar, esto no es opcional: `usuario.rol`
# es NOT NULL sin default de servidor, así que si el modelo deja de escribirla
# y la columna sigue ahí, el primer INSERT de un usuario revienta con
# NotNullViolation en toda base que ya exista.
#
# Se borra en vez de dejarla: una columna `rol` viva en la base, sin nada que
# la lea, es una trampa para el que venga después.
COLUMNAS_A_BORRAR_TENANT: list[tuple[str, str]] = [
    # Dentro de un estudio ya no hay roles: todos hacen de todo.
    ("usuario", "rol"),
]
COLUMNAS_A_BORRAR_MAESTRA: list[tuple[str, str]] = []

# Tablas que se eliminan. Misma idea: dejarlas invita a creer que el permiso
# sigue vigente.
TABLAS_A_BORRAR_TENANT: list[str] = [
    # Permiso de visibilidad por jurisdicción, eliminado con los roles.
    "usuario_jurisdiccion",
]
# `facturacion_cierre` y `factura_linea` NO van acá aunque ya no tengan modelo.
# Guardan lo que se le cobró a cada cliente antes de que la factura pasara a ser
# mensual, y borrarlas al arrancar destruiría ese historial antes de que nadie
# alcance a correr `app.jobs.migrar_facturas_mensuales`. Se agregan a esta lista
# después de migrar, no antes.
TABLAS_A_BORRAR_MAESTRA: list[str] = []

# (nombre del índice, tabla, columnas[, condición]). create_all() tampoco crea
# índices sobre columnas agregadas a tablas que ya existían. La condición es
# opcional y hace el índice parcial: `CREATE INDEX ... WHERE <condición>`.
INDICES_NUEVOS_MAESTRA: list[tuple[str, ...]] = [
    ("ix_factura_periodo", "factura", "periodo"),
    ("ix_factura_estado", "factura", "estado"),
]
INDICES_NUEVOS_TENANT: list[tuple[str, ...]] = [
    # (Legado de Twilio.) El webhook público buscaba el recordatorio por este SID, y cuando
    # no estaba anotado en `whatsapp_envio` repite la consulta en la base de cada
    # cliente. La tabla ya existe en producción, así que create_all() no crea
    # este índice aunque el modelo lo declare.
    ("ix_estado_diario_agenda_twilio_sid", "estado_diario_agenda", "twilio_sid"),
    # Lo mismo para el id de Meta: el webhook busca el recordatorio por él.
    ("ix_estado_diario_agenda_whatsapp_mensaje_id", "estado_diario_agenda", "whatsapp_mensaje_id"),
    # Se ordena y se filtra por esta columna en el listado de la cartera.
    ("ix_causa_ultima_actividad", "causa", "ultima_actividad"),
    ("ix_causa_corte_origen_rol", "causa_corte", "origen_rol"),
]

# Los nombres son los que usa SQLAlchemy para un `index=True` (ix_<tabla>_<col>):
# si no coincidieran, create_all() intentaría crearlos de nuevo en una base
# nueva y chocaría con el que ya está.
INDICES_UNICOS_MAESTRA: list[tuple[str, ...]] = [
    ("ix_configuracion_smtp_cliente_id", "configuracion_smtp", "cliente_id"),
    ("ix_configuracion_google_cliente_id", "configuracion_google", "cliente_id"),
    ("ix_configuracion_whatsapp_cliente_id", "configuracion_whatsapp", "cliente_id"),
    ("ix_configuracion_whatsapp_webhook_clave", "configuracion_whatsapp", "webhook_clave"),
    # Una factura VIVA por cliente y período: es lo que impide cobrar dos veces
    # el mismo mes si el job del día 1 se dispara dos veces. Parcial sobre las
    # no anuladas porque regenerar un mes anula la anterior y emite otra.
    #
    # En una base con órdenes por rango previas puede fallar al crearse (dos
    # rangos que caían en el mismo mes): queda el error en el log, el listado
    # sigue funcionando y `FacturacionService` valida igual antes de insertar.
    # Se resuelve corriendo `app.jobs.migrar_facturas_mensuales`.
    ("uq_factura_cliente_periodo", "factura", "cliente_id, periodo", "anulada = false"),
]
INDICES_UNICOS_TENANT: list[tuple[str, ...]] = []


# Las 18 tablas que debe tener la base de un cliente. Es una verificación, no
# la fuente: las crea BaseTenant.metadata. Si alguien declara un modelo con la
# Base equivocada, la base del cliente queda incompleta y esto lo delata al
# aprovisionar en vez de a las semanas, con un "relation does not exist".
TABLAS_TENANT = (
    "api_llamado_estado_diario",
    "archivo_causa_detalle",
    "audiencia",
    "causa",
    "causa_corte",
    "correo_log",
    "estado_diario",
    "estado_diario_agenda",
    "estado_diario_corte",
    "estado_diario_origen",
    "google_credencial",
    "jurisdiccion",
    "log_actividades",
    "movimiento",
    "movimiento_corte",
    "pjud_copia",
    "reporte_plantilla",
    "usuario",
    "usuario_password_historial",
    "usuario_rut",
    "webhook_envio",
)


def columna_existe(conn, tabla: str, columna: str) -> bool:
    fila = conn.execute(
        text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = :tabla AND column_name = :columna"
        ),
        {"tabla": tabla, "columna": columna},
    ).first()
    return fila is not None


def indice_existe(conn, nombre: str) -> bool:
    fila = conn.execute(
        text("SELECT 1 FROM pg_indexes WHERE indexname = :nombre"),
        {"nombre": nombre},
    ).first()
    return fila is not None


def tabla_existe(conn, tabla: str) -> bool:
    fila = conn.execute(
        text("SELECT 1 FROM information_schema.tables WHERE table_name = :tabla"),
        {"tabla": tabla},
    ).first()
    return fila is not None


def _sql_indice(
    nombre: str, tabla: str, columnas: str, condicion: str | None, unico: bool
) -> str:
    """El CREATE INDEX, con su WHERE si el índice es parcial.

    Los índices parciales existen desde siempre en PostgreSQL, pero hay que
    escribirlos a mano: `create_all()` sí los sabe crear en una base nueva, y
    esta función es para las que ya existen.
    """
    unicidad = "UNIQUE " if unico else ""
    donde = f" WHERE {condicion}" if condicion else ""
    return f"CREATE {unicidad}INDEX {nombre} ON {tabla} ({columnas}){donde}"


def _aplicar(
    engine: Engine, columnas, indices, indices_unicos, columnas_a_borrar=(), tablas_a_borrar=()
) -> None:
    with engine.begin() as conn:
        # Primero las tablas que se van: pueden tener FK hacia columnas que
        # también se borran más abajo.
        for tabla in tablas_a_borrar:
            try:
                if tabla_existe(conn, tabla):
                    conn.execute(text(f"DROP TABLE {tabla}"))
                    logger.info("Tabla %s eliminada", tabla)
            except Exception as e:
                logger.error("No se pudo eliminar la tabla %s: %s", tabla, e)

        for tabla, columna in columnas_a_borrar:
            try:
                if columna_existe(conn, tabla, columna):
                    conn.execute(text(f"ALTER TABLE {tabla} DROP COLUMN {columna}"))
                    logger.info("Columna %s.%s eliminada", tabla, columna)
            except Exception as e:
                logger.error("No se pudo eliminar %s.%s: %s", tabla, columna, e)

        for tabla, columna, tipo_sql in columnas:
            try:
                if not columna_existe(conn, tabla, columna):
                    conn.execute(text(f"ALTER TABLE {tabla} ADD COLUMN {columna} {tipo_sql}"))
            except Exception as e:
                logger.error("No se pudo agregar %s.%s: %s", tabla, columna, e)

        for indice in indices:
            nombre, tabla, columnas_idx = indice[:3]
            condicion = indice[3] if len(indice) > 3 else None
            try:
                if not indice_existe(conn, nombre):
                    conn.execute(
                        text(_sql_indice(nombre, tabla, columnas_idx, condicion, unico=False))
                    )
            except Exception as e:
                logger.error("No se pudo crear el índice %s: %s", nombre, e)

        for indice in indices_unicos:
            nombre, tabla, columnas_idx = indice[:3]
            condicion = indice[3] if len(indice) > 3 else None
            try:
                if not indice_existe(conn, nombre):
                    conn.execute(
                        text(_sql_indice(nombre, tabla, columnas_idx, condicion, unico=True))
                    )
            except Exception as e:
                logger.error("No se pudo crear el índice único %s: %s", nombre, e)


def aplicar_esquema_maestra(engine: Engine) -> None:
    """Crea/actualiza el esquema de la base principal. Idempotente."""
    BaseMaestra.metadata.create_all(bind=engine)
    _aplicar(
        engine,
        COLUMNAS_NUEVAS_MAESTRA,
        INDICES_NUEVOS_MAESTRA,
        INDICES_UNICOS_MAESTRA,
        COLUMNAS_A_BORRAR_MAESTRA,
        TABLAS_A_BORRAR_MAESTRA,
    )


def aplicar_esquema_tenant(engine: Engine) -> None:
    """Crea/actualiza el esquema de la base de un cliente. Idempotente: se
    corre al crear el cliente y también al desplegar una versión con columnas
    nuevas, sobre cada base existente."""
    BaseTenant.metadata.create_all(bind=engine)
    _aplicar(
        engine,
        COLUMNAS_NUEVAS_TENANT,
        INDICES_NUEVOS_TENANT,
        INDICES_UNICOS_TENANT,
        COLUMNAS_A_BORRAR_TENANT,
        TABLAS_A_BORRAR_TENANT,
    )

    faltantes = set(TABLAS_TENANT) - set(BaseTenant.metadata.tables)
    if faltantes:
        logger.error(
            "Faltan modelos declarados sobre BaseTenant: %s", ", ".join(sorted(faltantes))
        )
