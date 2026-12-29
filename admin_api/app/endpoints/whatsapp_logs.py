"""Los mensajes de WhatsApp de todos los estudios, vistos desde la consola.

Es la misma pantalla que tiene cada estudio, con dos diferencias: se puede mirar a
todos juntos (el cliente es un filtro más) y se ven los mensajes entrantes que no
se pudieron atribuir a ningún estudio.

Es de solo lectura: el registro lo escribe el backend de los estudios al enviar y al
recibir los webhooks (`app/services/whatsapp_log_service.py`).
"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db_maestra
from app.repositories.whatsapp_log_repository import FiltroWhatsapp
from app.schemas.whatsapp_log import (
    WhatsappConversacionesResponse,
    WhatsappMensajesResponse,
    WhatsappResumenResponse,
)
from app.services.whatsapp_consulta_service import (
    WhatsappConsultaService,
    filtros_de_la_peticion,
)

from admin_api.app.deps import require_admin

router = APIRouter(
    prefix="/admin/whatsapp",
    tags=["Mensajes de WhatsApp"],
    dependencies=[Depends(require_admin)],
)


def filtro_de_la_consola(
    filtro: FiltroWhatsapp = Depends(filtros_de_la_peticion),
    cliente_id: int | None = Query(None, description="Filtrar por un estudio"),
) -> FiltroWhatsapp:
    return filtro if cliente_id is None else filtro.del_cliente(cliente_id)


@router.get(
    "/conversaciones",
    response_model=WhatsappConversacionesResponse,
    summary="Conversaciones de WhatsApp, una por estudio y número",
)
def listar_conversaciones(
    filtro: FiltroWhatsapp = Depends(filtro_de_la_consola),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db_maestra),
):
    return WhatsappConsultaService(db).conversaciones(
        filtro, page=page, per_page=per_page, con_cliente=True
    )


@router.get(
    "/mensajes",
    response_model=WhatsappMensajesResponse,
    summary="Mensajes de una conversación, del más nuevo al más viejo",
)
def listar_mensajes(
    conversacion: str = Query(..., max_length=30, description="Número de la conversación"),
    conversacion_cliente_id: int | None = Query(
        None, description="Estudio de la conversación; sin él, los que no son de ninguno"
    ),
    antes: int | None = Query(None, description="Id desde el que seguir hacia atrás"),
    limite: int = Query(50, ge=1, le=200),
    filtro: FiltroWhatsapp = Depends(filtro_de_la_consola),
    db: Session = Depends(get_db_maestra),
):
    return WhatsappConsultaService(db).mensajes(
        filtro, cliente_id=conversacion_cliente_id, numero=conversacion,
        antes=antes, limite=limite,
    )


@router.get(
    "/resumen",
    response_model=WhatsappResumenResponse,
    summary="Enviados, recibidos y erróneos por día",
)
def resumen(
    filtro: FiltroWhatsapp = Depends(filtro_de_la_consola),
    db: Session = Depends(get_db_maestra),
):
    return WhatsappConsultaService(db).resumen(filtro)
