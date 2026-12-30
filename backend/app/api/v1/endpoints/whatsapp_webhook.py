"""Webhooks públicos de WhatsApp, uno por proveedor y con una URL distinta por estudio.

OJO CON LAS DEPENDENCIAS: van contra la base PRINCIPAL y sin `get_db_tenant` ni
`get_usuario_actual`. Quien llama es el proveedor, que no manda `Authorization`; con esas
dependencias FastAPI cortaría con 403 antes de entrar y los botones dejarían de funcionar
sin dejar rastro. Ya pasó una vez.

El estudio sale de la `clave` de la URL, y el callback se valida con sus secretos (ver
`whatsapp_webhook_service.py`).
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db_maestra
from app.core.exceptions import NotFoundException
from app.models.maestra.configuracion_whatsapp import ConfiguracionWhatsapp
from app.repositories.configuracion_whatsapp_repository import ConfiguracionWhatsappRepository
from app.schemas.estado_diario import WebhookResponse
from app.services import twilio_webhook_service, whapi_webhook_service, whatsapp_webhook_service
from app.services.whatsapp_proveedores import CABECERA_WHAPI

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/whatsapp/webhook", tags=["Webhooks de WhatsApp"])


def config_del_estudio(
    clave: str, db: Session = Depends(get_db_maestra)
) -> ConfiguracionWhatsapp:
    config = ConfiguracionWhatsappRepository(db).find_by_clave(clave)
    if config is None:
        raise NotFoundException("Webhook desconocido")
    return config


async def leer_datos_webhook(request: Request) -> dict:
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


def urls_candidatas(request: Request) -> list[str]:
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


@router.get(
    "/meta/{clave}", response_class=PlainTextResponse,
    summary="Verificación de la URL que hace Meta al suscribir el webhook",
)
def verificar_meta(
    config: ConfiguracionWhatsapp = Depends(config_del_estudio),
    modo: Optional[str] = Query(None, alias="hub.mode"),
    token: Optional[str] = Query(None, alias="hub.verify_token"),
    desafio: Optional[str] = Query(None, alias="hub.challenge"),
):
    return whatsapp_webhook_service.verificar_suscripcion(config, modo, token, desafio)


@router.post(
    "/meta/{clave}", response_model=WebhookResponse,
    summary="Callbacks de Meta (valida X-Hub-Signature-256)",
)
async def webhook_meta(
    request: Request,
    config: ConfiguracionWhatsapp = Depends(config_del_estudio),
    db: Session = Depends(get_db_maestra),
):
    # Crudo: la firma es sobre los bytes exactos, y reserializar el JSON los cambiaría.
    cuerpo = await request.body()
    return whatsapp_webhook_service.procesar_callback(
        db, config, cuerpo, firma=request.headers.get("X-Hub-Signature-256")
    )


@router.post(
    "/twilio/{clave}", response_model=WebhookResponse,
    summary="Callbacks de Twilio (valida X-Twilio-Signature)",
)
async def webhook_twilio(
    request: Request,
    config: ConfiguracionWhatsapp = Depends(config_del_estudio),
    db: Session = Depends(get_db_maestra),
):
    return twilio_webhook_service.procesar_callback(
        db, config, await leer_datos_webhook(request),
        firma=request.headers.get("X-Twilio-Signature"),
        urls=urls_candidatas(request),
    )


@router.post(
    "/whapi/{clave}", response_model=WebhookResponse,
    summary="Callbacks de Whapi (valida la cabecera secreta)",
)
async def webhook_whapi(
    request: Request,
    config: ConfiguracionWhatsapp = Depends(config_del_estudio),
    db: Session = Depends(get_db_maestra),
):
    try:
        datos = await request.json()
    except ValueError:
        datos = {}
    return whapi_webhook_service.procesar_callback(
        db, config, datos if isinstance(datos, dict) else {},
        secreto=request.headers.get(CABECERA_WHAPI),
    )
