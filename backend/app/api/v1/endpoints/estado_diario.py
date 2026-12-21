import logging
import os
import re
import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query, Request, UploadFile, File, Form
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import UPLOAD_DIR, settings
from app.core.database import get_db_maestra
from app.core.credenciales_pjud import Sellador, sellador_solicitado
from app.core.filtro_roles import (
    DESC_ROLES, DESC_ROLES_CORTE, DESC_ROLES_ORIGEN, MAX_ROLES_POST, parse_roles,
    parse_roles_corte, parse_roles_origen,
)
from app.core.deps import TenantContexto, get_db_tenant, get_tenant_actual, get_usuario_actual
from app.models.usuario import Usuario
from app.schemas.estado_diario import (
    CorteListResponse,
    CorteResponse,
    MovimientoListResponse,
    MarcarLeidoRequest,
    MarcarLeidoResponse,
    MarcarPendienteRequest,
    AgendaCreateRequest,
    AgendaListResponse,
    CalendarioResponse,
    FinalizarAgendaRequest,
    WebhookResponse,
    EstadoDiarioOrigenListResponse,
    EstadoDiarioOrigenResponse,
    FechaInicialResponse,
)
from app.repositories.estado_diario_corte_repository import EstadoDiarioCorteRepository
from app.services.estado_diario_service import EstadoDiarioService
from app.services.import_service import ImportService
from app.repositories.estado_diario_origen_repository import EstadoDiarioOrigenRepository
from app.services import auditoria_service as auditoria
from app.services import twilio_webhook_service, whatsapp_webhook_service
from app.services.pjud_cola_service import encolar_estado_diario

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/estado-diario", tags=["Estado Diario"])

# UPLOAD_DIR vive en app.core.config: lo comparte la ingesta por correo.


# ── Origenes ──────────────────────────────────────────────

@router.get(
    "/fecha-inicial",
    response_model=FechaInicialResponse,
    summary="Qué día mostrar al abrir el estado diario",
)
def fecha_inicial(
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
):
    """El día por defecto de las pantallas de estado diario.

    Lo resuelve el backend y no cada pantalla porque depende de qué hay cargado
    en la base y de qué día es hoy EN CHILE: el navegador de quien consulta
    puede estar en otro huso, y tres pantallas calculándolo por su cuenta se
    contradirían entre sí.

    `fecha` viene nula cuando el estudio todavía no cargó ningún estado diario;
    en ese caso las pantallas no aplican filtro y muestran todo, que es el
    comportamiento que tenían antes.
    """
    fecha, motivo = EstadoDiarioOrigenRepository(db).fecha_inicial_estado_diario()
    return FechaInicialResponse(fecha=fecha, motivo=motivo)


@router.get(
    "/origenes",
    response_model=EstadoDiarioOrigenListResponse,
    summary="Listar orígenes (archivos cargados)",
)
def listar_origenes(
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    tipo: str | None = Query(
        None, description="estado_diario | movimientos | audiencias | causas"
    ),
    fecha_desde: str | None = Query(None, description="Fecha del reporte (YYYY-MM-DD)"),
    fecha_hasta: str | None = Query(None),
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
):
    repo = EstadoDiarioOrigenRepository(db)
    # Los archivos son del estudio. Lo que se acota por
    # jurisdicción es su contenido, al abrirlos.
    items, total, total_pages = repo.find_all_paginated(
        tipo, page, per_page, fecha_desde, fecha_hasta
    )
    # Cuáles de esta página entraron por la casilla. Se resuelve en UNA consulta
    # sobre los ids de la página y no preguntando por archivo: son 20 filas por
    # pantalla y serían 20 viajes a la base para pintar una columna.
    por_correo = repo.ids_ingresados_por_correo([o.id for o in items])
    origenes = []
    for o in items:
        origenes.append(EstadoDiarioOrigenResponse(
            id=o.id,
            rut=o.rut,
            fecha=o.fecha,
            tipo=o.tipo,
            nombre_archivo=o.nombre_archivo,
            url=o.url,
            fecha_carga=o.fecha_carga,
            usuario_carga=o.usuario_carga.usuario if o.usuario_carga else None,
            total_movimientos=repo.count_registros(o),
            via="correo" if o.id in por_correo else "manual",
        ))
    return EstadoDiarioOrigenListResponse(
        total=total, page=page, total_pages=total_pages, origenes=origenes,
    )


@router.get(
    "/origenes/{origen_id}/movimientos",
    summary="Listar movimientos de un origen",
)
def movimientos_por_origen(
    origen_id: int,
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
):
    from app.repositories.estado_diario_repository import EstadoDiarioRepository
    repo = EstadoDiarioRepository(db)
    items = repo.find_by_origen(origen_id)
    service = EstadoDiarioService(db)
    data = [service._map_movimiento(m, include_pendiente=True) for m in items]
    return {"exito": True, "total": len(data), "movimientos": data}


# Formato actual: estadoDiario_{RUT}_{DV}_{DDMMYYYY}
# El dígito verificador va en un campo propio que suele venir vacío, de ahí el
# doble guion bajo: estadoDiario_16952077__28072026.xls. La fecha viene pegada,
# sin separadores. Se aceptan además el guion como separador del DV y el DV
# ausente sin dejar el campo vacío.
_PATRON_FECHA_PEGADA = re.compile(
    r"^estadoDiario_(\d+)(?:-|_)?([\dkK])?_+(\d{2})(\d{2})(\d{4})$",
    re.IGNORECASE,
)

# Formato anterior, aún soportado para no romper archivos guardados o reenvíos
# viejos: EstadoDiario{RUT}_{DD}_{MM}_{YYYY}.xls
_PATRON_FECHA_SEPARADA = re.compile(
    r"^estadoDiario_?(\d+(?:-[\dkK])?)_+(\d{1,2})_(\d{1,2})_(\d{4})$",
    re.IGNORECASE,
)


def _a_fecha(anio: str, mes: str, dia: str) -> date | None:
    """Los archivos vienen en DDMMYYYY; una fecha imposible (32/13) devuelve
    None para que el llamador lo trate como nombre no reconocido."""
    try:
        return date(int(anio), int(mes), int(dia))
    except ValueError:
        return None


def _parse_filename(filename: str) -> tuple[str | None, date | None]:
    """Extrae RUT y fecha del nombre del archivo de estado diario.

    Acepta los dos formatos que ha usado el PJUD:
      estadoDiario_16952077__28072026.xls   (actual)
      EstadoDiario17314741-4_15_07_2026.xls (anterior)
    """
    name = os.path.splitext(filename or "")[0]

    match = _PATRON_FECHA_PEGADA.match(name)
    if match:
        cuerpo, dv, dia, mes, anio = match.groups()
        rut = f"{cuerpo}-{dv}" if dv else cuerpo
        return rut, _a_fecha(anio, mes, dia)

    match = _PATRON_FECHA_SEPARADA.match(name)
    if match:
        rut, dia, mes, anio = match.groups()
        return rut, _a_fecha(anio, mes, dia)

    return None, None


@router.post(
    "/upload",
    summary="Subir archivo XLS/XLSX de estado diario",
)
def upload_file(
    file: UploadFile = File(...),
    rut: str | None = Form(default=None),
    fecha: str | None = Form(default=None),
    db: Session = Depends(get_db_tenant),
    db_maestra: Session = Depends(get_db_maestra),
    tenant: TenantContexto = Depends(get_tenant_actual),
    current_user: Usuario = Depends(get_usuario_actual),
):
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in (".xls", ".xlsx", ".xlsm"):
        return {"exito": False, "mensaje": "Solo se permiten archivos XLS o XLSX"}

    # Normalizar cadenas vacías a None
    rut = rut.strip() if rut else None
    fecha = fecha.strip() if fecha else None

    # Parsear fecha si viene como string
    fecha_date: date | None = None
    if fecha:
        try:
            fecha_date = date.fromisoformat(fecha)
        except ValueError:
            fecha_date = None

    # Extraer RUT y fecha del nombre del archivo si no se proporcionaron
    parsed_rut, parsed_fecha = _parse_filename(file.filename or "")
    rut_final = rut or parsed_rut
    fecha_final = fecha_date or parsed_fecha

    if not rut_final:
        return {"exito": False, "mensaje": "No se pudo determinar el RUT. Proporciónelo manualmente o use el formato: estadoDiario_{RUT}__{DDMMYYYY}.xls"}
    if not fecha_final:
        return {"exito": False, "mensaje": "No se pudo determinar la fecha. Proporciónela manualmente o use el formato: estadoDiario_{RUT}__{DDMMYYYY}.xls"}

    filename = f"{uuid.uuid4().hex}{ext}"
    filepath = os.path.join(UPLOAD_DIR, filename)

    with open(filepath, "wb") as f:
        content = file.file.read()
        f.write(content)

    try:
        service = ImportService(db)
        result = service.import_file(filepath, rut_final, fecha_final, current_user.id, file.filename)
        # Las causas del archivo quedan en la cola de sincronización con el PJUD
        # (de a una, la procesa el worker); no demora ni puede romper la carga.
        encolar_estado_diario(db, db_maestra, tenant.cliente_id, result.get("origen_id"))
        return {"exito": True, "rut": rut_final, "fecha": str(fecha_final), **result}
    except Exception as e:
        # Sin el traceback en el log, el mensaje que ve el usuario no basta
        # para ubicar la causa (p.ej. errores de encoding de psycopg2).
        logger.exception("Fallo al importar %s", file.filename)
        db.rollback()
        return {"exito": False, "mensaje": f"Error al procesar el archivo: {e}"}


@router.delete(
    "/origenes/{origen_id}",
    summary="Eliminar un origen y sus movimientos",
)
def eliminar_origen(
    origen_id: int,
    request: Request,
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
):
    repo = EstadoDiarioOrigenRepository(db)
    origen = repo.find_by_id(origen_id)
    if not origen:
        return {"exito": False, "mensaje": "Origen no encontrado"}

    # Se describe ANTES de borrar: después el objeto ya no tiene nombre que
    # poner en la bitácora, y "se eliminó el origen 7" no le sirve a nadie.
    descripcion = f"{origen.tipo}: {origen.nombre_archivo or f'origen {origen.id}'}"
    repo.delete(origen)
    auditoria.registrar(
        db, auditoria.MODULO_ESTADO_DIARIO, auditoria.ACCION_ELIMINAR,
        usuario_id=current_user.id, ip=auditoria.ip_de(request), detalle=descripcion,
    )
    db.commit()
    return {"exito": True}


# ── Movimientos filtrados ─────────────────────────────────

def _con_credenciales(resultado: dict, db: Session, sellador: Sellador | None) -> dict:
    """Si la request las pidió y la key puede recibirlas, agrega el sello de las
    credenciales del OJV de los abogados dueños y la referencia en cada fila."""
    if sellador is None:
        return resultado
    filas = resultado["movimientos"]
    entrega = sellador.entregar(db, [f.get("rut") for f in filas])
    for fila, ref in zip(filas, entrega.refs):
        fila["credencial_ref"] = ref
    resultado["credenciales_pjud"] = entrega.credenciales_pjud
    resultado["api_pjud"] = entrega.api_pjud
    resultado["pjud_habilitado"] = entrega.pjud_habilitado
    return resultado


@router.get(
    "/no-leidos",
    response_model=MovimientoListResponse,
    summary="Movimientos no leídos",
)
def no_leidos(
    jurisdiccion: int | None = Query(None),
    fecha_desde: str | None = Query(None),
    fecha_hasta: str | None = Query(None),
    rut: str | None = Query(None),
    page: int | None = Query(None),
    limit: int | None = Query(None),
    roles: str | None = Query(None, description=DESC_ROLES),
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
    sellador: Sellador | None = Depends(sellador_solicitado),
):
    service = EstadoDiarioService(db)
    resultado = service.get_movimientos_no_leidos(
        jurisdiccion, fecha_desde, fecha_hasta, rut, page, limit,
        parse_roles(roles),
    )
    return _con_credenciales(resultado, db, sellador)


@router.get(
    "/leidos",
    response_model=MovimientoListResponse,
    summary="Movimientos leídos (resueltos)",
)
def leidos(
    jurisdiccion: int | None = Query(None),
    fecha_desde: str | None = Query(None),
    fecha_hasta: str | None = Query(None),
    rut: str | None = Query(None),
    page: int | None = Query(None),
    limit: int | None = Query(None),
    roles: str | None = Query(None, description=DESC_ROLES),
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
    sellador: Sellador | None = Depends(sellador_solicitado),
):
    service = EstadoDiarioService(db)
    resultado = service.get_movimientos_leidos(
        jurisdiccion, fecha_desde, fecha_hasta, rut, page, limit,
        parse_roles(roles),
    )
    return _con_credenciales(resultado, db, sellador)


@router.get(
    "/pendientes",
    response_model=MovimientoListResponse,
    summary="Movimientos pendientes",
)
def pendientes(
    jurisdiccion: int | None = Query(None),
    fecha_desde: str | None = Query(None),
    fecha_hasta: str | None = Query(None),
    rut: str | None = Query(None),
    page: int | None = Query(None),
    limit: int | None = Query(None),
    roles: str | None = Query(None, description=DESC_ROLES),
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
    sellador: Sellador | None = Depends(sellador_solicitado),
):
    service = EstadoDiarioService(db)
    resultado = service.get_movimientos_pendientes(
        jurisdiccion, fecha_desde, fecha_hasta, rut, page, limit,
        parse_roles(roles),
    )
    return _con_credenciales(resultado, db, sellador)


# ── Búsqueda por POST (lista de roles larga) ──────────────
# Los GET de arriba llevan `roles` en la URL y con carteras grandes el proxy
# responde 414. Estos reciben lo mismo en el body: mismos filtros, misma
# respuesta, pero sin el tope de la URL (MAX_ROLES_POST). `incluir_credenciales`
# sigue siendo query param porque lo resuelve el `sellador`.

class BuscarMovimientosRequest(BaseModel):
    jurisdiccion: int | None = None
    fecha_desde: str | None = None
    fecha_hasta: str | None = None
    rut: str | None = None
    page: int | None = None
    limit: int | None = None
    roles: list[str] | str | None = Field(
        None,
        description=(
            "Opcional. Lista de causas, cada una `rol` o `rol|tribunal` "
            "(también se acepta un string separado por comas). "
            f"Máximo {MAX_ROLES_POST}. Sin roles, no se filtra."
        ),
    )


def _buscar(metodo: str, body: BuscarMovimientosRequest, db: Session, sellador):
    service = EstadoDiarioService(db)
    resultado = getattr(service, metodo)(
        body.jurisdiccion, body.fecha_desde, body.fecha_hasta, body.rut,
        body.page, body.limit, parse_roles(body.roles, MAX_ROLES_POST),
    )
    return _con_credenciales(resultado, db, sellador)


@router.post(
    "/no-leidos/buscar",
    response_model=MovimientoListResponse,
    summary="Movimientos no leídos (filtros en el body)",
)
def no_leidos_buscar(
    body: BuscarMovimientosRequest,
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
    sellador: Sellador | None = Depends(sellador_solicitado),
):
    return _buscar("get_movimientos_no_leidos", body, db, sellador)


@router.post(
    "/leidos/buscar",
    response_model=MovimientoListResponse,
    summary="Movimientos leídos (filtros en el body)",
)
def leidos_buscar(
    body: BuscarMovimientosRequest,
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
    sellador: Sellador | None = Depends(sellador_solicitado),
):
    return _buscar("get_movimientos_leidos", body, db, sellador)


@router.post(
    "/pendientes/buscar",
    response_model=MovimientoListResponse,
    summary="Movimientos pendientes (filtros en el body)",
)
def pendientes_buscar(
    body: BuscarMovimientosRequest,
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
    sellador: Sellador | None = Depends(sellador_solicitado),
):
    return _buscar("get_movimientos_pendientes", body, db, sellador)


@router.get(
    "/calendario",
    response_model=CalendarioResponse,
    summary="Recordatorios vigentes (no finalizados) para el calendario",
)
def calendario(
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
):
    """Admin ve los recordatorios de todos; cada usuario ve solo los suyos."""
    service = EstadoDiarioService(db)
    return service.get_calendario(current_user)


# ── Detalle ───────────────────────────────────────────────

# ── Causas de corte (submenú Corte) ───────────────────────


@router.get(
    "/cortes",
    response_model=CorteListResponse,
    summary="Causas de Corte Suprema y Corte de Apelaciones",
)
def listar_cortes(
    tipo: str | None = Query(None, description="suprema | apelaciones"),
    busqueda: str | None = Query(None, description="Busca en carátula y número de ingreso"),
    corte: str | None = Query(None, description="Nombre de la corte, coincidencia parcial"),
    fecha_desde: str | None = Query(None, description="Fecha del archivo (YYYY-MM-DD)"),
    fecha_hasta: str | None = Query(None),
    roles: str | None = Query(None, description=DESC_ROLES_CORTE),
    roles_origen: str | None = Query(None, description=DESC_ROLES_ORIGEN),
    page: int | None = Query(None, ge=1),
    limit: int | None = Query(None, ge=1, le=500),
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
):
    """Las causas que el Excel trae en las hojas de corte.

    Están en otra tabla y en otra pantalla porque no comparten columnas con las
    de materia: no traen rol único, ni tribunal, ni estado de la causa. Se
    acotan con el mismo permiso por jurisdicción que el resto del sistema.
    """
    return _listar_cortes(
        tipo, busqueda, corte, fecha_desde, fecha_hasta,
        parse_roles_corte(roles), parse_roles_origen(roles_origen),
        page, limit, db,
    )


class BuscarCortesRequest(BaseModel):
    """Los filtros de `GET /estado-diario/cortes`, en el body: con una cartera
    grande `roles` no cabe en la URL (414)."""
    tipo: str | None = Field(None, description="suprema | apelaciones")
    busqueda: str | None = None
    corte: str | None = None
    fecha_desde: str | None = None
    fecha_hasta: str | None = None
    roles: list[str] | str | None = Field(
        None, description=f"{DESC_ROLES_CORTE} Acepta lista. Máximo {MAX_ROLES_POST}."
    )
    roles_origen: list[str] | str | None = Field(None, description=DESC_ROLES_ORIGEN)
    page: int | None = Field(None, ge=1)
    limit: int | None = Field(None, ge=1, le=500)


@router.post(
    "/cortes/buscar",
    response_model=CorteListResponse,
    summary="Causas de Corte (filtros en el body)",
)
def buscar_cortes(
    body: BuscarCortesRequest,
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
):
    return _listar_cortes(
        body.tipo, body.busqueda, body.corte, body.fecha_desde, body.fecha_hasta,
        parse_roles_corte(body.roles, MAX_ROLES_POST),
        parse_roles_origen(body.roles_origen, MAX_ROLES_POST),
        body.page, body.limit, db,
    )


def _listar_cortes(
    tipo, busqueda, corte, fecha_desde, fecha_hasta, roles, roles_origen,
    page, limit, db,
):
    repo = EstadoDiarioCorteRepository(db)

    items, total, pagina, total_pages = repo.find_filtered(
        tipo=tipo,
        busqueda=busqueda,
        corte=corte,
        fecha_desde=fecha_desde,
        fecha_hasta=fecha_hasta,
        roles=roles,
        roles_origen=roles_origen,
        page=page,
        limit=limit,
    )

    return CorteListResponse(
        total=total,
        page=pagina,
        total_pages=total_pages,
        cortes=[
            CorteResponse(
                id=c.id,
                tipo=c.tipo,
                numero_ingreso=c.numero_ingreso,
                tipo_libro=c.tipo_libro,
                fecha_ingreso=c.fecha_ingreso,
                caratulado=c.caratulado,
                ubicacion=c.ubicacion,
                fecha_ubicacion=c.fecha_ubicacion,
                corte=c.corte,
                tipo_recurso=c.tipo_recurso,
                fecha_archivo=c.estado_diario_origen.fecha if c.estado_diario_origen else None,
            )
            for c in items
        ],
        cortes_disponibles=repo.listar_cortes(),
        conteo_por_tipo=repo.contar_por_tipo_filtrado(
            busqueda=busqueda,
            corte=corte,
            fecha_desde=fecha_desde,
            fecha_hasta=fecha_hasta,
            roles=roles,
            roles_origen=roles_origen,
        ),
    )


# OJO CON EL ORDEN: esta ruta tiene que declararse ANTES de `GET /{estado_diario_id}`.
# FastAPI prueba las rutas en el orden en que están declaradas, y esa captura
# cualquier path de un segmento: si va después, el GET de verificación de Meta cae
# ahí y responde 403 "Not authenticated" sin llegar nunca a este handler (Meta
# muestra "No se pudo validar la URL de devolución de llamada"). El POST de abajo
# no tiene el problema porque `/{estado_diario_id}` es solo GET.
@router.get(
    "/request-wa",
    response_class=PlainTextResponse,
    summary="Verificación del webhook de WhatsApp (la usa Meta al suscribir la URL)",
)
def verificar_webhook_whatsapp(
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
    db_maestra: Session = Depends(get_db_maestra),
):
    """Meta hace un GET con `hub.challenge` al guardar la URL del webhook en su
    panel, y exige recibirlo de vuelta como texto plano si `hub.verify_token`
    es el que se configuró en Administración → WhatsApp."""
    return whatsapp_webhook_service.verificar_suscripcion(
        db_maestra, hub_mode, hub_verify_token, hub_challenge
    )


@router.get(
    "/{estado_diario_id}",
    summary="Detalle de un movimiento",
)
def detalle_movimiento(
    estado_diario_id: int,
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
    sellador: Sellador | None = Depends(sellador_solicitado),
):
    service = EstadoDiarioService(db)
    resultado = service.get_movimiento_detalle(estado_diario_id)
    if sellador is not None:
        entrega = sellador.entregar(db, [resultado["movimiento"].get("rut")])
        resultado["movimiento"]["credencial_ref"] = entrega.refs[0]
        resultado["credenciales_pjud"] = entrega.credenciales_pjud
        resultado["api_pjud"] = entrega.api_pjud
        resultado["pjud_habilitado"] = entrega.pjud_habilitado
    return resultado


# ── Acciones ──────────────────────────────────────────────

@router.post(
    "/{estado_diario_id}/leido",
    response_model=MarcarLeidoResponse,
    summary="Marcar como leído",
)
def marcar_leido(
    estado_diario_id: int,
    request: Request,
    body: MarcarLeidoRequest | None = None,
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
):
    """La observación es opcional: el body completo puede venir vacío, que es
    como lo llaman los clientes que solo marcan resuelto sin comentario."""
    service = EstadoDiarioService(db)
    return service.marcar_leido(
        estado_diario_id,
        current_user.id,
        body.observacion if body else None,
        ip=auditoria.ip_de(request),
    )


@router.post(
    "/{estado_diario_id}/no-leido",
    response_model=MarcarLeidoResponse,
    summary="Deshacer 'resuelto': volver a No Leído",
)
def marcar_no_leido(
    estado_diario_id: int,
    request: Request,
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
):
    service = EstadoDiarioService(db)
    return service.marcar_no_leido(
        estado_diario_id,
        current_user.id,
        ip=auditoria.ip_de(request),
    )


@router.post(
    "/{estado_diario_id}/pendiente",
    summary="Marcar como pendiente",
)
def marcar_pendiente(
    estado_diario_id: int,
    body: MarcarPendienteRequest,
    request: Request,
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
):
    service = EstadoDiarioService(db)
    return service.marcar_pendiente(
        estado_diario_id, body.nivel, body.username, body.mensaje, body.fecha_hora,
        body.notificar_whatsapp, body.whatsapp_telefono, body.fecha_hora_whatsapp,
        usuario_id=current_user.id, ip=auditoria.ip_de(request),
        integracion=current_user if current_user.es_integracion else None,
    )


# ── Agenda ────────────────────────────────────────────────

@router.get(
    "/{estado_diario_id}/agendas",
    response_model=AgendaListResponse,
    summary="Listar agendas de un movimiento",
)
def listar_agendas(
    estado_diario_id: int,
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
):
    service = EstadoDiarioService(db)
    return service.get_agendas(estado_diario_id)


@router.post(
    "/{estado_diario_id}/agenda",
    summary="Crear entrada de agenda",
)
def crear_agenda(
    estado_diario_id: int,
    body: AgendaCreateRequest,
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
):
    service = EstadoDiarioService(db)
    return service.crear_agenda(
        estado_diario_id, body.detalle, body.fecha_hora, body.username,
    )


@router.post(
    "/agendas/{agenda_id}/finalizar",
    summary="Finalizar un recordatorio (con opción de marcar el movimiento resuelto)",
)
def finalizar_agenda(
    agenda_id: int,
    body: FinalizarAgendaRequest,
    request: Request,
    db: Session = Depends(get_db_tenant),
    current_user: Usuario = Depends(get_usuario_actual),
):
    service = EstadoDiarioService(db)
    return service.finalizar_agenda(
        agenda_id, body.marcar_resuelto, current_user, ip=auditoria.ip_de(request),
    )


# ── Webhook de WhatsApp (Meta) ────────────────────────────

# OJO CON LAS DEPENDENCIAS DE ESTOS ENDPOINTS: van contra la base PRINCIPAL y no
# llevan `get_db_tenant` ni `get_usuario_actual`. No es un descuido.
#
# Quien llama es Meta, que no manda `Authorization`. `get_db_tenant` arrastra
# `get_tenant_actual` → `HTTPBearer()`, que con `auto_error=True` corta con 403
# "Not authenticated" ANTES de entrar al cuerpo de la función. Puesta acá, esa
# dependencia deja el webhook mudo: los botones del WhatsApp dejan de hacer
# efecto y no queda ni un registro que lo explique, porque la bitácora se
# escribe dentro del handler que nunca corre. Ya pasó una vez.
#
# El tenant no puede salir de un token que no existe: lo resuelve
# `whatsapp_webhook_service` por el id del mensaje. Mismo caso que el retorno de
# Webpay en `pagos.py`, que tampoco puede exigir sesión.


@router.post(
    "/request-wa",
    response_model=WebhookResponse,
    summary="Webhook de WhatsApp (sin autenticación, valida X-Hub-Signature-256)",
)
async def webhook_whatsapp(
    request: Request,
    db_maestra: Session = Depends(get_db_maestra),
):
    """Endpoint público para recibir los callbacks de Meta.

    No lleva Bearer token porque quien llama es Meta; lo que autentica el
    request es la firma X-Hub-Signature-256 sobre el cuerpo exacto (se valida
    con el App Secret de la configuración de WhatsApp, ver
    ConfiguracionWhatsapp.validar_firma_webhook). Por eso se lee el cuerpo
    crudo: reserializar el JSON cambiaría los bytes y rompería la firma.
    """
    cuerpo = await request.body()
    return whatsapp_webhook_service.procesar_callback(
        db_maestra,
        cuerpo,
        firma=request.headers.get("X-Hub-Signature-256"),
    )


# Webhook de Twilio. Mismas reglas que `/request-wa` (ver el OJO de arriba): va
# contra la base PRINCIPAL y sin `get_db_tenant`, porque Twilio no manda Bearer.
async def _leer_datos_webhook(request: Request) -> dict:
    """Twilio postea application/x-www-form-urlencoded; se aceptan además JSON y
    query string para poder probar el endpoint a mano."""
    try:
        formulario = await request.form()
        if formulario:
            return {clave: str(valor) for clave, valor in formulario.multi_items()}
    except Exception:
        logger.warning("No se pudo leer el body como formulario", exc_info=True)

    try:
        cuerpo = await request.json()
        if isinstance(cuerpo, dict) and cuerpo:
            return cuerpo
    except Exception:
        pass  # Body vacío o no-JSON: se cae a los query params.

    return dict(request.query_params)


def _urls_candidatas(request: Request) -> list[str]:
    """URLs contra las que se prueba la firma de Twilio.

    Twilio firma la URL exacta de su consola. El backend corre detrás de un proxy
    y ve otra (http y un host interno): se prueba primero la pública
    (PUBLIC_BASE_URL), luego lo que reporta el proxy y por último la propia.
    """
    ruta = request.url.path
    if request.url.query:
        ruta = f"{ruta}?{request.url.query}"

    candidatas = [f"{settings.PUBLIC_BASE_URL.rstrip('/')}{ruta}"]
    proto = request.headers.get("x-forwarded-proto")
    host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    if proto and host:
        candidatas.append(f"{proto}://{host}{ruta}")
    candidatas.append(str(request.url))
    return list(dict.fromkeys(candidatas))


@router.post(
    "/request-tw",
    response_model=WebhookResponse,
    summary="Webhook de Twilio (sin autenticación, valida X-Twilio-Signature)",
)
async def webhook_twilio(
    request: Request,
    db_maestra: Session = Depends(get_db_maestra),
):
    """Endpoint público para los callbacks de Twilio; lo autentica la firma
    X-Twilio-Signature (se apaga con `validar_firma_webhook`)."""
    datos = await _leer_datos_webhook(request)
    return twilio_webhook_service.procesar_callback(
        db_maestra,
        datos,
        firma=request.headers.get("X-Twilio-Signature"),
        urls=_urls_candidatas(request),
    )
