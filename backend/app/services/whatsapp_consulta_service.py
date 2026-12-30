"""Lecturas de la pantalla de WhatsApp, compartidas por la API de los estudios y la
de administración. Lo único que cambia entre las dos es qué `cliente_id` pasan."""

from datetime import date, timedelta
from typing import Literal, Optional

from fastapi import Query
from sqlalchemy.orm import Session

from app.core.config import hoy_local
from app.core.exceptions import BadRequestException
from app.models.maestra.cliente import Cliente
from app.models.maestra.whatsapp_log import WhatsappLog
from app.repositories.whatsapp_log_repository import FiltroWhatsapp, WhatsappLogRepository
from app.schemas.whatsapp_log import (
    WhatsappCitaResponse,
    WhatsappConversacionesResponse,
    WhatsappConversacionResponse,
    WhatsappDiaResponse,
    WhatsappMensajeResponse,
    WhatsappMensajesResponse,
    WhatsappResumenResponse,
)

DIAS_POR_DEFECTO = 30
DIAS_MAXIMO = 366

_CAMPO_POR_TIPO = {
    WhatsappLog.TIPO_ENVIADO: "enviados",
    WhatsappLog.TIPO_RECIBIDO: "recibidos",
    WhatsappLog.TIPO_ERRONEO: "erroneos",
}


def filtros_de_la_peticion(
    desde: Optional[date] = Query(None, description="Por defecto, los últimos 30 días"),
    hasta: Optional[date] = Query(None, description="Inclusive"),
    numero: Optional[str] = Query(None, max_length=100, description="Número o nombre del contacto"),
    rol: Optional[str] = Query(None, max_length=100, description="Rol de la causa"),
    motivo: Optional[str] = Query(None, max_length=200, description="Texto o código del error"),
    tipo: Optional[Literal["enviado", "recibido", "erroneo"]] = Query(None),
    proveedor: Optional[Literal["meta", "twilio", "whapi"]] = Query(None),
) -> FiltroWhatsapp:
    """Dependencia de FastAPI con los filtros comunes. No incluye el cliente a
    propósito: cada API lo resuelve a su manera."""
    if hasta is None:
        hasta = max(hoy_local(), desde) if desde else hoy_local()
    if desde is None:
        desde = hasta - timedelta(days=DIAS_POR_DEFECTO - 1)
    if desde > hasta:
        raise BadRequestException("La fecha «desde» es posterior a «hasta»")
    if (hasta - desde).days >= DIAS_MAXIMO:
        raise BadRequestException("El rango no puede superar un año")
    return FiltroWhatsapp(
        desde=desde, hasta=hasta, numero=numero, rol=rol,
        motivo=motivo, tipo=tipo, proveedor=proveedor,
    )


def _a_mensaje(m: WhatsappLog, cita: Optional[WhatsappLog] = None) -> WhatsappMensajeResponse:
    return WhatsappMensajeResponse(
        id=m.id,
        fecha_hora=m.fecha_hora,
        proveedor=m.proveedor,
        tipo=m.tipo,
        rol=m.rol,
        texto=m.texto,
        estado=m.estado,
        error_codigo=m.error_codigo,
        error_motivo=m.error_motivo,
        intentos=m.intentos or 1,
        fecha_actualizacion=m.fecha_actualizacion,
        cita=WhatsappCitaResponse(id=cita.id, texto=cita.texto) if cita else None,
    )


class WhatsappConsultaService:
    def __init__(self, db_maestra: Session):
        self.db = db_maestra
        self.repo = WhatsappLogRepository(db_maestra)

    def conversaciones(
        self, filtro: FiltroWhatsapp, *, page: int, per_page: int, con_cliente: bool = False
    ) -> WhatsappConversacionesResponse:
        filas, total = self.repo.conversaciones(filtro, page=page, per_page=per_page)
        nombres: dict[int, str] = {}
        ids = {g.cliente_id for g, _ in filas if g.cliente_id is not None}
        if con_cliente and ids:
            nombres = dict(
                self.db.query(Cliente.cliente_id, Cliente.nombre)
                .filter(Cliente.cliente_id.in_(ids))
                .all()
            )
        return WhatsappConversacionesResponse(
            total=total,
            page=page,
            total_pages=max(1, (total + per_page - 1) // per_page),
            conversaciones=[
                WhatsappConversacionResponse(
                    cliente_id=g.cliente_id,
                    cliente_nombre=nombres.get(g.cliente_id),
                    numero=g.numero,
                    contacto=g.contacto,
                    total=g.total,
                    errores=g.errores or 0,
                    ultimo=_a_mensaje(ultimo),
                )
                for g, ultimo in filas
            ],
        )

    def mensajes(
        self, filtro: FiltroWhatsapp, *, cliente_id: Optional[int], numero: str,
        antes: Optional[int], limite: int,
    ) -> WhatsappMensajesResponse:
        filas, hay_mas = self.repo.mensajes(
            filtro, cliente_id=cliente_id, numero=numero, antes=antes, limite=limite
        )
        citas = self.repo.citados(cliente_id, {m.responde_a for m in filas if m.responde_a})
        return WhatsappMensajesResponse(
            mensajes=[_a_mensaje(m, citas.get(m.responde_a)) for m in filas],
            hay_mas=hay_mas,
        )

    def resumen(self, filtro: FiltroWhatsapp) -> WhatsappResumenResponse:
        dias = {
            filtro.desde + timedelta(days=i): WhatsappDiaResponse(dia=filtro.desde + timedelta(days=i))
            for i in range((filtro.hasta - filtro.desde).days + 1)
        }
        totales = dict.fromkeys(_CAMPO_POR_TIPO.values(), 0)
        for dia, tipo, cuantos in self.repo.conteo_diario(filtro):
            campo = _CAMPO_POR_TIPO.get(tipo)
            if campo is None or dia not in dias:
                continue
            setattr(dias[dia], campo, cuantos)
            totales[campo] += cuantos
        return WhatsappResumenResponse(
            desde=filtro.desde, hasta=filtro.hasta, dias=list(dias.values()), **totales
        )
