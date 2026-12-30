"""Los mensajes de WhatsApp del propio estudio, de solo lectura.

**El aislamiento es la parte delicada.** La tabla (`whatsapp_log`) está en la base
principal y tiene los mensajes de todos los estudios, así que acá no basta con
abrir la base correcta: `cliente_id` sale del **token** y se le impone a cada
consulta. Ningún endpoint lo acepta como parámetro.

Dentro del estudio todos ven todo, igual que con los recordatorios. Los mensajes que
no se pudieron atribuir a ningún estudio solo los ve la consola de administración.

El módulo no está en `PREFIJOS_LECTURA` de `app/core/api_key.py`: los sistemas
externos no leen conversaciones.
"""

from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db_maestra
from app.core.deps import TenantContexto, get_tenant_actual, get_usuario_actual
from app.models.usuario import Usuario
from app.repositories.whatsapp_log_repository import FiltroWhatsapp
from app.schemas.configuracion_whatsapp import EstadoWhatsappResponse
from app.schemas.whatsapp_log import (
    WhatsappConversacionesResponse,
    WhatsappMensajesResponse,
    WhatsappResumenResponse,
)
from app.services.configuracion_whatsapp_service import ConfiguracionWhatsappService
from app.services.whatsapp_consulta_service import (
    WhatsappConsultaService,
    filtros_de_la_peticion,
)

router = APIRouter(
    prefix="/whatsapp",
    tags=["WhatsApp"],
    # Que el usuario siga activo: el token por sí solo no lo dice.
    dependencies=[Depends(get_usuario_actual)],
)


def filtro_del_estudio(
    filtro: FiltroWhatsapp = Depends(filtros_de_la_peticion),
    tenant: TenantContexto = Depends(get_tenant_actual),
) -> FiltroWhatsapp:
    return filtro.del_cliente(tenant.cliente_id)


@router.get(
    "/conversaciones",
    response_model=WhatsappConversacionesResponse,
    summary="Conversaciones de WhatsApp del estudio, una por número",
)
def listar_conversaciones(
    filtro: FiltroWhatsapp = Depends(filtro_del_estudio),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db_maestra),
):
    return WhatsappConsultaService(db).conversaciones(filtro, page=page, per_page=per_page)


@router.get(
    "/mensajes",
    response_model=WhatsappMensajesResponse,
    summary="Mensajes de una conversación, del más nuevo al más viejo",
)
def listar_mensajes(
    conversacion: str = Query(..., max_length=30, description="Número de la conversación"),
    antes: Optional[int] = Query(None, description="Id desde el que seguir hacia atrás"),
    limite: int = Query(50, ge=1, le=200),
    filtro: FiltroWhatsapp = Depends(filtro_del_estudio),
    db: Session = Depends(get_db_maestra),
):
    return WhatsappConsultaService(db).mensajes(
        filtro, cliente_id=filtro.cliente_id, numero=conversacion, antes=antes, limite=limite
    )


@router.get(
    "/resumen",
    response_model=WhatsappResumenResponse,
    summary="Enviados, recibidos y erróneos por día",
)
def resumen(
    filtro: FiltroWhatsapp = Depends(filtro_del_estudio),
    db: Session = Depends(get_db_maestra),
):
    return WhatsappConsultaService(db).resumen(filtro)


@router.get(
    "/estado",
    response_model=EstadoWhatsappResponse,
    summary="Si el estudio tiene WhatsApp listo para enviar",
)
def estado(
    tenant: TenantContexto = Depends(get_tenant_actual),
    usuario: Usuario = Depends(get_usuario_actual),
    db: Session = Depends(get_db_maestra),
):
    respuesta = ConfiguracionWhatsappService(db, tenant.cliente_id).estado()
    respuesta.puede_configurar = bool(usuario.puede_configurar_whatsapp)
    return respuesta
