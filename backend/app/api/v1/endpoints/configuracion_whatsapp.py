"""La cuenta de WhatsApp del estudio, manejada por el propio estudio.

El cliente sale del token, nunca de un parámetro, y además hace falta el permiso
`puede_configurar_whatsapp`: no cualquiera cambia el número desde el que se escribe.
"""

import logging

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.database import get_db_maestra
from app.core.deps import (
    TenantContexto,
    get_db_tenant,
    get_tenant_actual,
    require_configura_whatsapp,
)
from app.models.usuario import Usuario
from app.schemas.configuracion_whatsapp import (
    ConfiguracionWhatsappResponse,
    ConfiguracionWhatsappUpdate,
    OperacionResponse,
)
from app.services import auditoria_service as auditoria
from app.services.configuracion_whatsapp_service import ConfiguracionWhatsappService

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/configuracion-whatsapp",
    tags=["Configuración de WhatsApp"],
    dependencies=[Depends(require_configura_whatsapp)],
)


def _servicio(
    db: Session = Depends(get_db_maestra),
    tenant: TenantContexto = Depends(get_tenant_actual),
) -> ConfiguracionWhatsappService:
    return ConfiguracionWhatsappService(db, tenant.cliente_id)


@router.get("", response_model=ConfiguracionWhatsappResponse, summary="Cuenta de WhatsApp del estudio")
def obtener_configuracion(servicio: ConfiguracionWhatsappService = Depends(_servicio)):
    return servicio.obtener()


@router.put("", response_model=ConfiguracionWhatsappResponse, summary="Guardar la cuenta de WhatsApp")
def guardar_configuracion(
    datos: ConfiguracionWhatsappUpdate,
    request: Request,
    servicio: ConfiguracionWhatsappService = Depends(_servicio),
    usuario: Usuario = Depends(require_configura_whatsapp),
    db: Session = Depends(get_db_tenant),
):
    respuesta = servicio.guardar(datos)
    auditoria.registrar(
        db, auditoria.MODULO_CONFIGURACION, auditoria.ACCION_EDITAR,
        usuario_id=usuario.id, ip=auditoria.ip_de(request),
        detalle=f"WhatsApp: proveedor {respuesta.proveedor}, "
                f"{'activo' if respuesta.activo else 'desactivado'}",
    )
    db.commit()
    return respuesta


@router.post(
    "/probar-conexion", response_model=OperacionResponse,
    summary="Probar las credenciales guardadas (no envía nada)",
)
def probar_conexion(servicio: ConfiguracionWhatsappService = Depends(_servicio)):
    return servicio.probar()


@router.post(
    "/configurar-webhook", response_model=OperacionResponse,
    summary="Registrar el webhook en el canal de Whapi",
)
def configurar_webhook(servicio: ConfiguracionWhatsappService = Depends(_servicio)):
    return servicio.configurar_webhook()
