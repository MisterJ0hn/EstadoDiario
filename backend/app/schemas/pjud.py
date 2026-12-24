"""Schemas de la consulta de detalle PJUD (api-pjud.codifica.cl).

Espejan los del proveedor (`CausaDetalle`, `MovimientosResponse`, etc.) con
todo lo que la pantalla de "Detalle Causa Civil" muestra: cabecera, documentos
de la causa, anexos, información del receptor y las cinco pestañas (Historia,
Litigantes, Notificaciones, Escritos por Resolver, Exhortos).

El scrape del proveedor es ASÍNCRONO: la primera vez que se pide una causa,
`api-pjud` la encola y responde `estado="Sincronizando"` sin cuadernos durante
varios minutos. Por eso la respuesta de este módulo lleva un `estado`
(`listo` | `sincronizando`) y el endpoint devuelve 202 mientras no esté lista,
en vez de tratar ese caso como un error.
"""

from datetime import datetime
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from app.schemas.causa import CausaCorteResponse, CausaResponse


class PjudCallbackRequest(BaseModel):
    """Aviso de api-pjud al terminar un `sincronizar_*` (ver `callback_url`).

    Éxito: `{"exito": true, "job_id": "..."}`. Error:
    `{"exito": false, "mensaje_error": "...", "job_id": "..."}`. Acepta también
    `éxito` con tilde, tal como lo describió el proveedor."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    exito: bool = Field(validation_alias=AliasChoices("exito", "éxito"))
    job_id: str
    mensaje_error: str | None = None

    @field_validator("job_id", mode="before")
    @classmethod
    def _job_id_numerico(cls, valor):
        """api-pjud responde el `job_id` del encolado como número (`727`) y el callback
        puede repetirlo así. Pydantic no convierte un número en `str`: sin esto el aviso
        daba 422 y el job quedaba `sincronizando` aunque la sincronización hubiera
        terminado. Se guarda como texto, igual que al registrarlo."""
        if isinstance(valor, bool):
            return valor
        if isinstance(valor, float) and valor.is_integer():
            valor = int(valor)
        return str(valor) if isinstance(valor, int) else valor


class PjudCallbackResponse(BaseModel):
    # Lo que api-pjud espera como acuse: {"exito": true}. False cuando el `job_id`
    # no es de ningún job nuestro: se responde 200 igual
    # para que el proveedor no reintente un aviso que nunca vamos a poder aplicar.
    exito: bool


class PjudDocumentoRef(BaseModel):
    """Un PDF de la causa (texto de demanda, certificado de envío, ebook)."""

    nombre_archivo: str | None = None
    url: str | None = None


class PjudAnexoCausaItem(BaseModel):
    folio: str | None = None
    fecha: str | None = None
    referencia: str | None = None
    nombre_doc: str | None = None
    doc: str | None = None


class PjudInformacionReceptorItem(BaseModel):
    cuaderno: str | None = None
    datos_retiro: str | None = None
    fecha_retiro: str | None = None
    estado: str | None = None


class PjudCuaderno(BaseModel):
    id: int
    nombre: str
    # Actualización 16-09-2026: Estado Proc. y Etapa cambian por cuaderno, no
    # son fijos de la causa. El frontend los pinta en la cabecera y los
    # refresca al cambiar de cuaderno.
    estado_proceso: str | None = None
    etapa: str | None = None


class PjudCausaOrigen(BaseModel):
    """Causa Civil de la que proviene esta (p.ej. un cuaderno de ejecución
    incidental). Se pinta en la cabecera junto al resto de los datos."""

    rol: str | None = None
    tribunal: str | None = None


class PjudCausaDetalle(BaseModel):
    identificador: str
    estado: str
    rol: str | None = None
    caratula: str | None = None
    tribunal: str | None = None
    fecha_ingreso: str | None = None
    etapa: str | None = None
    estado_proceso: str | None = None
    est_adm: str | None = None
    proceso: str | None = None
    ubicacion: str | None = None
    fecha_ultima_sincronizacion: str | None = None
    causa_origen: PjudCausaOrigen | None = None
    texto_demanda: PjudDocumentoRef | None = None
    certificado_envio: PjudDocumentoRef | None = None
    ebook: PjudDocumentoRef | None = None
    anexos_causa: list[PjudAnexoCausaItem] = []
    informacion_receptor: list[PjudInformacionReceptorItem] = []
    cuadernos: list[PjudCuaderno] = []


class PjudHistoriaAnexoItem(BaseModel):
    doc: str | None = None
    fecha: str | None = None
    referencia: str | None = None


class PjudDocumentoTramite(BaseModel):
    """Un documento de un trámite de la historia.

    El proveedor manda `doc` como lista de 0-2 objetos: `{"doc": ...}` es el
    documento principal (escrito/resolución) y `{"doc2": ...}` el certificado.
    En el OJV se pintan como PDF rojo y azul respectivamente."""

    url: str
    tipo: Literal["principal", "certificado"] = "principal"
    # Color del ícono si el proveedor lo manda; si no, el frontend pinta el
    # primero rojo y el segundo azul.
    color: str | None = None


class PjudGeoreferenciaMapa(BaseModel):
    latitud: str | None = None
    longitud: str | None = None
    corrector: str | None = None


class PjudGeoreferenciaImagen(BaseModel):
    img: str | None = None


class PjudGeoreferencia(BaseModel):
    """Georeferencia de un movimiento (p.ej. una diligencia con ubicación).
    Compartida por Civil (`historia`) y Familia (`movimientos`). `videos`
    todavía no tiene un ejemplo real del proveedor: se deja como lista de
    objetos sueltos hasta poder confirmar su forma."""

    mapa: PjudGeoreferenciaMapa | None = None
    imagenes: list[PjudGeoreferenciaImagen] = []
    videos: list[dict] = []


class PjudMovimientoItem(BaseModel):
    """Una fila de `historia`: un trámite del cuaderno.

    El proveedor manda `doc` como lista (`[{"doc": ...}, {"doc2": ...}]`): un
    trámite puede traer 0, 1 o 2 documentos. El servicio la resuelve a
    `documentos`, ya lista para enlazar."""

    # `folio_texto` es el folio tal como lo muestra el OJV: casi siempre un
    # número, pero puede venir con sufijo ("1 bis", "12-A"), así que es string.
    folio_texto: str | None = None
    etapa: str | None = None
    tramite: str | None = None
    descripcion_tramite: str | None = None
    fecha_tramite: str | None = None
    foja: int | None = None
    anexo: list[PjudHistoriaAnexoItem] = []
    documentos: list[PjudDocumentoTramite] = []
    georeferencia: PjudGeoreferencia | None = None


class PjudLitiganteItem(BaseModel):
    participante: str | None = None
    rut: str | None = None
    persona: str | None = None
    razon_social: str | None = None


class PjudNotificacionItem(BaseModel):
    rol: str | None = None
    tipo_notificacion: str | None = None
    estado_notificacion: str | None = None
    fecha_tramite: str | None = None
    tipo_part: str | None = None
    nombre: str | None = None
    tramite: str | None = None
    observacion_fallida: str | None = None


class PjudEscritoResolverItem(BaseModel):
    doc: str | None = None
    # Actualización 16-09-2026: antes era una URL suelta; ahora es un array
    # como el anexo de Historia (mismo orden en que lo entrega el PJUD).
    anexo: list[PjudHistoriaAnexoItem] = []
    tipo_escrito: str | None = None
    solicitante: str | None = None
    fecha_ingreso: str | None = None


class PjudExhortoRolItem(BaseModel):
    doc: str | None = None
    fecha: str | None = None
    referencia: str | None = None
    tramite: str | None = None


class PjudExhortoRolDestinoItem(BaseModel):
    nombre: str | None = None
    roles: list[PjudExhortoRolItem] = []


class PjudExhortoItem(BaseModel):
    rol_origen: str | None = None
    tipo_exhorto: str | None = None
    rol_destino: list[PjudExhortoRolDestinoItem] = []
    fecha_ordena_exhorto: str | None = None
    fecha_ingreso_exhorto: str | None = None
    tribunal_destino: str | None = None
    estado_exhorto: str | None = None


class PjudPiezaExhortoItem(BaseModel):
    """Una fila de `piezas_exhorto`: solo aparece cuando la causa ES un
    exhorto (tipo de rol "E"), no cuando tiene exhortos asociados (eso es la
    pestaña `exhortos`). `folio` y `foja` pueden venir vacíos o con letras, así
    que van como texto. La forma de `anexo` todavía no está confirmada contra
    la API real; se deja como lista de objetos sueltos."""

    folio: str | None = None
    doc: str | None = None
    cuaderno: str | None = None
    anexo: list[dict] = []
    etapa: str | None = None
    tramite: str | None = None
    descripcion_tramite: str | None = None
    fecha_tramite: str | None = None
    foja: str | None = None


class PjudMovimientosResponse(BaseModel):
    # `sincronizando` = api-pjud está scrapeando la causa por primera vez.
    # `causa` y las secciones vienen con lo que el proveedor ya haya expuesto
    # (puede ser todo vacío al principio, luego la cabecera, luego la historia).
    # El frontend muestra el aviso y el `detalle_estado` (progreso del worker)
    # por encima de esos datos parciales y ofrece "Reintentar".
    # `error` = el scrape del proveedor terminó mal; `detalle_estado` trae el
    # motivo y el modal lo muestra en rojo.
    # `sin_credenciales` = hay que sincronizar pero la persona no cargó su clave
    # del OJV; el modal la manda a Mi Perfil.
    # `listo` = todo lo demás está poblado.
    estado: Literal["listo", "sincronizando", "error", "sin_credenciales"] = "listo"
    mensaje: str | None = None
    ultimo_error: str | None = None
    # Campo `detalle_estado` de `/consultar_civil`: texto legible con el avance
    # de la sincronización o el motivo del fallo. Null si el proveedor no lo manda.
    detalle_estado: str | None = None
    causa: PjudCausaDetalle | None = None
    cuaderno_consultado_id: int | None = None
    historia: list[PjudMovimientoItem] = []
    litigantes: list[PjudLitiganteItem] = []
    notificaciones: list[PjudNotificacionItem] = []
    escritos_resolver: list[PjudEscritoResolverItem] = []
    exhortos: list[PjudExhortoItem] = []
    # Solo se puebla cuando la causa es un Exhorto (tipo de rol "E"); el
    # frontend usa que venga vacío para no mostrar la pestaña.
    piezas_exhorto: list[PjudPiezaExhortoItem] = []


# ── Familia ────────────────────────────────────────────────────
# El detalle de Familia comparte con Civil la cabecera y el manejo de
# documentos, pero la respuesta de movimientos es distinta: la sección se llama
# `movimientos` (no `historia`), no hay `escritos_resolver` ni `exhortos`, y
# suma `materias`, `plazos` y `diligencias`. Familia tampoco expone cuadernos.


class PjudFamiliaCausaDetalle(BaseModel):
    identificador: str
    estado: str
    rit: str | None = None
    caratula: str | None = None
    fecha_ingreso: str | None = None
    ruc: str | None = None
    proceso: str | None = None
    forma_inicio: str | None = None
    est_adm: str | None = None
    etapa: str | None = None
    estado_proceso: str | None = None
    tribunal: str | None = None
    fecha_ultima_sincronizacion: str | None = None
    anexos_causa: list[PjudAnexoCausaItem] = []
    certificado_envio: PjudDocumentoRef | None = None
    ebook: PjudDocumentoRef | None = None


class PjudFamiliaAnexoItem(BaseModel):
    folio: int | None = None
    doc: str | None = None
    fecha: str | None = None
    nombre_documento: str | None = None
    observacion: str | None = None


class PjudFamiliaMovimientoItem(BaseModel):
    folio_texto: str | None = None
    etapa: str | None = None
    estado: str | None = None
    tramite: str | None = None
    descripcion_tramite: str | None = None
    fecha_tramite: str | None = None
    anexo: list[PjudFamiliaAnexoItem] = []
    documentos: list[PjudDocumentoTramite] = []
    georeferencia: PjudGeoreferencia | None = None


class PjudFamiliaLitiganteItem(BaseModel):
    sujeto: str | None = None
    rut: str | None = None
    persona: str | None = None
    razon_social: str | None = None


class PjudMateriaItem(BaseModel):
    codigo: str | None = None
    glosa_de_materia: str | None = None
    estado: str | None = None
    fecha_termino: str | None = None


class PjudPlazoItem(BaseModel):
    tipo_plazo: str | None = None
    ambito_afectado: str | None = None
    fecha_inicio: str | None = None
    fecha_termino: str | None = None
    duracion: str | None = None
    estado: str | None = None
    tramite: str | None = None
    fecha_suspension: str | None = None
    fecha_reactivacion: str | None = None


class PjudFamiliaNotificacionItem(BaseModel):
    estado_fecha_notif: str | None = None
    tipo_notif: str | None = None
    ente_notif: str | None = None
    rit: str | None = None
    ruc: str | None = None
    fecha_tramite: str | None = None
    tipo_parte: str | None = None
    nombre: str | None = None
    tramite: str | None = None
    certificacion: str | None = None


class PjudDiligenciaItem(BaseModel):
    doc_solicitud: str | None = None
    doc_respuesta: str | None = None
    estado_diligencia: str | None = None
    tipo_diligencia: str | None = None
    fecha_tramite: str | None = None


class PjudFamiliaMovimientosResponse(BaseModel):
    # Mismos estados y semántica que `PjudMovimientosResponse` (ver ahí).
    estado: Literal["listo", "sincronizando", "error", "sin_credenciales"] = "listo"
    mensaje: str | None = None
    ultimo_error: str | None = None
    detalle_estado: str | None = None
    causa: PjudFamiliaCausaDetalle | None = None
    movimientos: list[PjudFamiliaMovimientoItem] = []
    litigantes: list[PjudFamiliaLitiganteItem] = []
    notificaciones: list[PjudFamiliaNotificacionItem] = []
    materias: list[PjudMateriaItem] = []
    plazos: list[PjudPlazoItem] = []
    diligencias: list[PjudDiligenciaItem] = []


# ── Laboral ────────────────────────────────────────────────────
# Comparte con Civil y Familia la cabecera, el manejo de documentos y la
# georeferencia, pero: la cabecera trae `texto_demanda` (una lista, cada fila
# con un ícono de estado) y `audio_laboral` en vez de un único documento; la
# sección de trámites se llama `movimiento` (singular, no `historia` ni
# `movimientos`); y suma `diligencias`, `liquidacion` y `escritos_pendientes`
# a litigantes/notificaciones/materias. Como Civil (y a diferencia de
# Familia), SÍ necesita el `corte`/`tribunal` reales del catálogo del
# proveedor, porque el árbol de tribunales de Laboral es propio.


class PjudTextoDemandaItem(BaseModel):
    """Una fila de `texto_demanda`: en el OJV el primer `td` trae un ícono de
    estado (`fa-minus` = 0, `fa-check` = 1) que se captura en `doc_demanda`."""

    doc_demanda: int | None = None
    doc: str | None = None
    fecha: str | None = None
    referencia: str | None = None


class PjudAudioLaboralItem(BaseModel):
    numero: int | None = None
    audio: str | None = None
    fecha: str | None = None
    referencia: str | None = None


class PjudLaboralCausaDetalle(BaseModel):
    identificador: str
    estado: str
    rit: str | None = None
    caratula: str | None = None
    fecha_ingreso: str | None = None
    ruc: str | None = None
    proceso: str | None = None
    forma_inicio: str | None = None
    est_adm: str | None = None
    etapa: str | None = None
    estado_proceso: str | None = None
    tribunal: str | None = None
    fecha_ultima_sincronizacion: str | None = None
    texto_demanda: list[PjudTextoDemandaItem] = []
    tramites: str | None = None
    ebook: PjudDocumentoRef | None = None
    certificado_envio: PjudDocumentoRef | None = None
    audio_laboral: list[PjudAudioLaboralItem] = []


class PjudLaboralLitiganteItem(BaseModel):
    """`estado` es el mismo ícono de estado que `PjudTextoDemandaItem.doc_demanda`
    (`fa-minus` = 0, `fa-check` = 1), acá sobre la fila del litigante."""

    estado: int | None = None
    defensor: str | None = None
    sujeto: str | None = None
    rut: str | None = None
    persona: str | None = None
    razon_social: str | None = None


class PjudLaboralMovimientoItem(BaseModel):
    """Una fila de `movimiento`. Trae `folio` (numérico) y `folio_texto` (tal
    cual lo muestra el OJV, con sufijos de exhorto tipo `[6E]`), igual que la
    `historia` de Civil.

    `doc` llega igual que en Civil/Familia (lista de 0-2 `{"doc": ...}`) y el
    servicio la resuelve a `documentos`. `anexo` no está confirmado contra la
    API real (el ejemplo del proveedor siempre lo trae vacío); se asume la
    misma forma que el anexo de Historia (Civil) — `doc`/`fecha`/`referencia`
    — porque el frontend lo muestra igual, en el mismo popup secundario."""

    folio: int | None = None
    folio_texto: str | None = None
    documentos: list[PjudDocumentoTramite] = []
    anexo: list[PjudHistoriaAnexoItem] = []
    etapa: str | None = None
    tramite: str | None = None
    descripcion_tramite: str | None = None
    fecha_tramite: str | None = None
    estado: str | None = None
    georeferencia: PjudGeoreferencia | None = None


class PjudLaboralNotificacionItem(BaseModel):
    estado_notificacion: str | None = None
    fecha_tramite: str | None = None
    tipo_part: str | None = None
    nombre: str | None = None
    tramite: str | None = None
    observacion_fallida: str | None = None


class PjudLaboralDiligenciaItem(BaseModel):
    doc_ida: str | None = None
    doc_vta: str | None = None
    estado_diligencia: str | None = None
    rit: str | None = None
    ruc: str | None = None
    tipo_diligencia: str | None = None
    referencia: str | None = None
    fecha_tramite: str | None = None


class PjudLaboralLiquidacionItem(BaseModel):
    liquidacion: str | None = None
    rut: str | None = None
    nombre: str | None = None
    monto_liquido: str | None = None


class PjudLaboralMateriaItem(BaseModel):
    """Como `PjudMateriaItem` de Familia, pero el proveedor llama a la glosa
    `glosa_materia` acá (Familia la manda como `glosa_de_materia`)."""

    codigo: str | None = None
    glosa_materia: str | None = None
    estado: str | None = None
    fecha_termino: str | None = None


class PjudLaboralEscritoPendienteItem(BaseModel):
    doc: str | None = None
    # Forma sin confirmar contra la API real: el ejemplo del proveedor trae
    # "" en vez de una lista, a diferencia del `anexo` de Historia/Movimiento.
    anexo: str | None = None
    fecha_ing: str | None = None
    referencia: str | None = None
    solicitante: str | None = None
    tipo_ingreso: str | None = None


class PjudLaboralMovimientosResponse(BaseModel):
    # Mismos estados y semántica que `PjudMovimientosResponse` (ver ahí).
    estado: Literal["listo", "sincronizando", "error", "sin_credenciales"] = "listo"
    mensaje: str | None = None
    ultimo_error: str | None = None
    detalle_estado: str | None = None
    causa: PjudLaboralCausaDetalle | None = None
    movimiento: list[PjudLaboralMovimientoItem] = []
    litigantes: list[PjudLaboralLitiganteItem] = []
    notificaciones: list[PjudLaboralNotificacionItem] = []
    diligencias: list[PjudLaboralDiligenciaItem] = []
    liquidacion: list[PjudLaboralLiquidacionItem] = []
    materias: list[PjudLaboralMateriaItem] = []
    escritos_pendientes: list[PjudLaboralEscritoPendienteItem] = []


# ── Cobranza ───────────────────────────────────────────────────
# El detalle de Cobranza es el cuarto gemelo (junto a Civil/Familia/Laboral),
# armado desde "Solicitud cobranza.md" (raíz de `ionic_app/`, no versionado en
# `datos/`). Comparte con Civil los cuadernos y la cabecera con anexos de la
# causa e información del receptor; con Familia/Laboral, `doc`/`anexo` como
# `PjudDocumentoTramite`/`PjudHistoriaAnexoItem`. Cambia respecto a los tres:
#   - la cabecera suma `titulo_ejec` (otro PDF de la causa), `juez_asignado`
#     y `doc_demanda` (un único documento, como Civil/Laboral, pero el
#     proveedor lo manda con la clave `ruta` en vez de `url`: se remapea en
#     el servicio antes de construir este schema);
#   - la cabecera también suma `documentos_laboral` (misma forma que
#     `anexos_causa`; el frontend lo abre en un popup aparte, con su propio
#     ícono de carpeta);
#   - la sección de trámites se llama `historia` (como Civil) y cada fila
#     suma `estado_firma` (no confirmado contra la API real);
#   - litigantes/notificaciones/diligencias/liquidacion tienen forma propia,
#     ninguna calza con las de Civil/Familia/Laboral;
#   - no hay escritos por resolver, exhortos ni materias/plazos.


class PjudCobranzaCausaDetalle(BaseModel):
    identificador: str
    estado: str
    rit: str | None = None
    caratula: str | None = None
    fecha_ingreso: str | None = None
    ruc: str | None = None
    proceso: str | None = None
    forma_inicio: str | None = None
    estado_proceso: str | None = None
    etapa: str | None = None
    est_adm: str | None = None
    titulo_ejec: PjudDocumentoRef | None = None
    juez_asignado: str | None = None
    tribunal: str | None = None
    fecha_ultima_sincronizacion: str | None = None
    doc_demanda: PjudDocumentoRef | None = None
    anexos_causa: list[PjudAnexoCausaItem] = []
    # Misma forma que `anexos_causa` (fecha/referencia/nombre_doc/doc); el
    # frontend lo muestra en un popup aparte, no en el desplegable de anexos.
    documentos_laboral: list[PjudAnexoCausaItem] = []
    ebook: PjudDocumentoRef | None = None
    certificado_envio: PjudDocumentoRef | None = None
    informacion_receptor: list[PjudInformacionReceptorItem] = []
    cuadernos: list[PjudCuaderno] = []


class PjudCobranzaHistoriaItem(BaseModel):
    """Una fila de `historia`, igual que en Civil salvo por `estado_firma` (sin
    confirmar contra la API real) y sin `foja` (el ejemplo del proveedor no la
    trae). `descripcion_tramite` a veces llega como objeto
    (`{"descripcion": ..., "doc": {"nombre", "ruta"}}`) en vez de texto plano;
    el servicio lo aplana a texto y deja su documento en
    `descripcion_tramite_doc` (el frontend pinta la descripción como link a
    ese documento en vez de sumarlo a `documentos`)."""

    folio: int | None = None
    folio_texto: str | None = None
    documentos: list[PjudDocumentoTramite] = []
    anexo: list[PjudHistoriaAnexoItem] = []
    etapa: str | None = None
    tramite: str | None = None
    descripcion_tramite: str | None = None
    descripcion_tramite_doc: str | None = None
    estado_firma: str | None = None
    fecha_tramite: str | None = None
    georeferencia: PjudGeoreferencia | None = None


class PjudCobranzaLitiganteItem(BaseModel):
    sujeto: str | None = None
    rut: str | None = None
    persona: str | None = None
    razon_social: str | None = None


class PjudCobranzaNotificacionItem(BaseModel):
    tipo_notificacion: str | None = None
    estado_notificacion: str | None = None
    fecha_notificacion: str | None = None
    fecha_tramite: str | None = None
    tramite: str | None = None
    tipo_part: str | None = None
    nombre: str | None = None


class PjudCobranzaDiligenciaItem(BaseModel):
    doc_ida: str | None = None
    doc_vta: str | None = None
    estado_diligencia: str | None = None
    rit: str | None = None
    ruc: str | None = None
    tipo_diligencia: str | None = None
    fecha_tramite: str | None = None
    destinatario: str | None = None
    responsable: str | None = None


class PjudCobranzaLiquidacionItem(BaseModel):
    # No es una glosa de texto: es la URL de un documento, resuelta por el
    # servicio con el mismo criterio que el "Doc." de Historia.
    liquidacion: str | None = None
    fecha_liquidacion: str | None = None
    cuaderno: str | None = None
    estado: str | None = None
    monto_liquido: str | None = None


class PjudCobranzaMovimientosResponse(BaseModel):
    # Mismos estados y semántica que `PjudMovimientosResponse` (ver ahí).
    estado: Literal["listo", "sincronizando", "error", "sin_credenciales"] = "listo"
    mensaje: str | None = None
    ultimo_error: str | None = None
    detalle_estado: str | None = None
    causa: PjudCobranzaCausaDetalle | None = None
    cuaderno_consultado_id: int | None = None
    historia: list[PjudCobranzaHistoriaItem] = []
    litigantes: list[PjudCobranzaLitiganteItem] = []
    notificaciones: list[PjudCobranzaNotificacionItem] = []
    diligencias: list[PjudCobranzaDiligenciaItem] = []
    liquidacion: list[PjudCobranzaLiquidacionItem] = []


# ── Penal ──────────────────────────────────────────────────────
# Armado desde "Solicitud Penal.md" (raíz del repo). Como Laboral/Cobranza
# necesita el `corte`/`tribunal` reales del catálogo del proveedor
# (`competencia=penal`, árbol propio). Cambia respecto a los otros detalles:
#   - `tipo` del request es una palabra ("Ordinaria", "Exhorto"...) que sale
#     del Tipo Causa de la cartera, no la letra del RIT;
#   - expone cuadernos: los movimientos se piden por `cuaderno`;
#   - la cabecera trae `acumulada` y `certificado_envio` como URL suelta (no
#     como objeto `{nombre_archivo, url}`), y `procedimiento`/`ubicacion`;
#   - `historia` no lleva georeferencia, pero cada documento y anexo trae un
#     `color` (el del ícono en el OJV) y cada fila `fecha_firma`;
#   - la georeferencia vive en las `notificaciones` (clave `geo`);
#   - hay `relaciones` (el proveedor las manda como `Relaciones`) en vez de
#     materias/plazos/diligencias.


class PjudPenalCuaderno(BaseModel):
    id: int
    nombre: str
    estado_proceso: str | None = None
    etapa: str | None = None


class PjudPenalCausaDetalle(BaseModel):
    identificador: str
    estado: str
    rol: str | None = None
    fecha_ingreso: str | None = None
    caratula: str | None = None
    ruc: str | None = None
    estado_adm: str | None = None
    procedimiento: str | None = None
    proceso: str | None = None
    forma_inicio: str | None = None
    estado_proceso: str | None = None
    ubicacion: str | None = None
    etapa: str | None = None
    tribunal: str | None = None
    fecha_ultima_sincronizacion: str | None = None
    acumulada: str | None = None
    certificado_envio: str | None = None
    cuadernos: list[PjudPenalCuaderno] = []


class PjudPenalDocumento(BaseModel):
    """Un documento de la columna "Doc." de un trámite. `color` es el del
    ícono en el OJV (distingue el tipo de documento)."""

    url: str
    color: str | None = None


class PjudPenalAnexoItem(BaseModel):
    doc: str | None = None
    color: str | None = None
    fecha: str | None = None
    referencia: str | None = None


class PjudPenalHistoriaItem(BaseModel):
    folio: int | None = None
    # Folio tal como lo muestra el OJV: "1", o "[6E]" en un exhorto.
    folio_texto: str | None = None
    documentos: list[PjudPenalDocumento] = []
    anexo: list[PjudPenalAnexoItem] = []
    tramite: str | None = None
    descripcion_tramite: str | None = None
    fecha_tramite: str | None = None
    fecha_firma: str | None = None
    estado: str | None = None


class PjudPenalLitiganteItem(BaseModel):
    participantes: str | None = None
    rut: str | None = None
    persona: str | None = None
    razon_social: str | None = None


class PjudPenalNotificacionItem(BaseModel):
    tipo_notificacion: str | None = None
    estado_notificacion: str | None = None
    fecha_notificacion: str | None = None
    nombre: str | None = None
    estampado: str | None = None
    geo: PjudGeoreferencia | None = None


class PjudPenalRelacionItem(BaseModel):
    nombre: str | None = None
    materia: str | None = None
    estado_causa: str | None = None
    fecha_cambio_estado: str | None = None


class PjudPenalMovimientosResponse(BaseModel):
    # Mismos estados y semántica que `PjudMovimientosResponse` (ver ahí).
    estado: Literal["listo", "sincronizando", "error", "sin_credenciales"] = "listo"
    mensaje: str | None = None
    ultimo_error: str | None = None
    detalle_estado: str | None = None
    causa: PjudPenalCausaDetalle | None = None
    cuaderno_consultado_id: int | None = None
    historia: list[PjudPenalHistoriaItem] = []
    litigantes: list[PjudPenalLitiganteItem] = []
    notificaciones: list[PjudPenalNotificacionItem] = []
    relaciones: list[PjudPenalRelacionItem] = []


# ── Corte de Apelaciones ───────────────────────────────────────
# Armado desde "solicitud apelaciones.md" (raíz del repo). La causa se pide por
# `{rol, anio, corte}` (sin catálogo ni cuadernos) y se consulta sobre una
# `CausaCorte`, no una `Causa`. `exhortos` e `incompetencia` todavía no tienen un
# ejemplo del proveedor: quedan como objetos sueltos.


class PjudApelacionesDocumento(BaseModel):
    url: str
    color: str | None = None


class PjudApelacionesIcono(BaseModel):
    """Par ícono/color de `doc_principal` (p.ej. `fa-check` / `#AD5454`)."""

    icono: str | None = None
    color: str | None = None


class PjudApelacionesTextoItem(BaseModel):
    id: int | None = None
    doc_principal: PjudApelacionesIcono | None = None
    doc: PjudApelacionesDocumento | None = None
    fecha: str | None = None
    referencia: str | None = None


class PjudApelacionesAnexoCausaItem(BaseModel):
    id: int | None = None
    doc: PjudApelacionesDocumento | None = None
    codigo: str | None = None
    tipo_documento: str | None = None
    cantidad: str | None = None
    observacion_documento: str | None = None


class PjudApelacionesExpedientePrimera(BaseModel):
    causa_origen: str | None = None
    caratulado: str | None = None
    materia: str | None = None
    tribunal: str | None = None


class PjudApelacionesCausaDetalle(BaseModel):
    identificador: str
    estado: str | None = None
    fecha_ultima_sincronizacion: str | None = None
    libro: str | None = None
    fecha: str | None = None
    estado_recurso: str | None = None
    estado_procesal: str | None = None
    ubicacion: str | None = None
    recurso: str | None = None
    corte: str | None = None
    certificado_envio: PjudApelacionesDocumento | None = None
    ebook: PjudApelacionesDocumento | None = None
    texto: list[PjudApelacionesTextoItem] = []
    anexo: list[PjudApelacionesAnexoCausaItem] = []
    expediente_primera: PjudApelacionesExpedientePrimera | None = None


class PjudApelacionesMovimientoItem(BaseModel):
    folio: int | None = None
    documentos: list[PjudApelacionesDocumento] = []
    anexo: list[PjudPenalAnexoItem] = []
    tramite: str | None = None
    descripcion: str | None = None
    fecha: str | None = None
    sala: str | None = None
    estado: str | None = None
    georeferencia: PjudGeoreferencia | None = None


class PjudApelacionesLiquidanteItem(BaseModel):
    sujeto: str | None = None
    rut: str | None = None
    persona: str | None = None
    razon_social: str | None = None


class PjudApelacionesCausaOrigen(BaseModel):
    """La causa de la cartera que calza con `expediente_primera.causa_origen`."""

    id: int
    rol: str | None = None
    tribunal: str | None = None
    materia: str | None = None
    caratulado: str | None = None


class PjudApelacionesMovimientosResponse(BaseModel):
    # Mismos estados y semántica que `PjudMovimientosResponse` (ver ahí).
    estado: Literal["listo", "sincronizando", "error", "sin_credenciales"] = "listo"
    mensaje: str | None = None
    ultimo_error: str | None = None
    detalle_estado: str | None = None
    causa: PjudApelacionesCausaDetalle | None = None
    causa_origen: PjudApelacionesCausaOrigen | None = None
    movimientos: list[PjudApelacionesMovimientoItem] = []
    liquidantes: list[PjudApelacionesLiquidanteItem] = []
    exhortos: list[dict] = []
    incompetencia: list[dict] = []


class PjudErrorResponse(BaseModel):
    exito: bool = False
    mensaje: str


class PjudDisponibleResponse(BaseModel):
    disponible: bool


class PjudPorRolResponse(BaseModel):
    """Resuelve, por rol y tribunal, la Causa Civil, Familia, Laboral o
    Cobranza de la cartera vigente que corresponde: es lo que ofrece el botón
    "Detalle PJUD"
    en pantallas que no tienen el id de la Causa (Estado Diario, Movimientos) y
    solo conocen su rol y tribunal. `causa` viene en `null` si no hay cartera
    cargada, no calza ninguna, o la que calza no es de una materia que expone
    la API del PJUD."""

    causa: CausaResponse | None = None


class PjudPorIngresoResponse(BaseModel):
    """Lo mismo que `PjudPorRolResponse` para Corte de Apelaciones: resuelve la
    causa de corte de la cartera por número de ingreso y corte, para el estado
    diario de Corte. `null` si no calza ninguna."""

    causa: CausaCorteResponse | None = None


class PjudSincronizarResponse(BaseModel):
    """Respuesta de `POST /causas/{id}/pjud/sincronizar` (sistemas externos).

    `ya_en_curso`: había un job sin terminar y NO se encoló otro. Para saber
    cuándo termina, consultar `consultar_estado`; los datos, `consultar_detalle`."""

    causa_id: int
    materia: str
    estado: Literal["sincronizando", "listo", "error", "sin_credenciales"]
    job_id: str | None = None
    ya_en_curso: bool = False
    mensaje: str | None = None
    consultar_estado: str
    consultar_detalle: str


class PjudEstadoSincronizacionResponse(BaseModel):
    """Respuesta de `GET /causas/{id}/pjud/estado`: el último job de sincronización
    de la causa, leído de la base (no consulta a api-pjud)."""

    causa_id: int
    materia: str
    estado: Literal["sin_sincronizar", "sincronizando", "listo", "error"]
    job_id: str | None = None
    mensaje_error: str | None = None
    iniciado_en: datetime | None = None
    actualizado_en: datetime | None = None
    consultar_detalle: str
