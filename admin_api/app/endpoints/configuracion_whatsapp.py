import logging

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.crypto import cifrar
from app.core.database import get_db_maestra
from app.models.maestra.usuario_admin import UsuarioAdmin

from admin_api.app.deps import require_admin
from app.repositories.configuracion_whatsapp_repository import ConfiguracionWhatsappRepository
from app.services.whatsapp_service import ErrorMeta, MetaWhatsappClient, TwilioWhatsappClient
from app.schemas.configuracion_whatsapp import (
    ConfiguracionWhatsappResponse,
    ConfiguracionWhatsappUpdate,
    OperacionResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/configuracion-whatsapp",
    tags=["Configuración de WhatsApp"],
    dependencies=[Depends(require_admin)],
)


def _a_response(config) -> ConfiguracionWhatsappResponse:
    return ConfiguracionWhatsappResponse(
        activo=config.activo,
        tiene_token=bool(config.meta_token_cifrado),
        meta_phone_number_id=config.meta_phone_number_id,
        tiene_verify_token=bool(config.meta_verify_token_cifrado),
        tiene_app_secret=bool(config.meta_app_secret_cifrado),
        meta_version_api=config.meta_version_api,
        modo_envio=config.modo_envio or "plantilla",
        proveedor=config.proveedor or "meta",
        twilio_account_sid=config.twilio_account_sid,
        tiene_twilio_token=bool(config.twilio_auth_token_cifrado),
        twilio_numero_whatsapp=config.twilio_numero_whatsapp,
        plantilla_content_sid=config.plantilla_content_sid,
        plantilla_nombre=config.plantilla_nombre,
        plantilla_idioma=config.plantilla_idioma,
        plantilla_botones=config.plantilla_botones,
        validar_firma_webhook=config.validar_firma_webhook,
        url_webhook=f"{settings.PUBLIC_BASE_URL.rstrip('/')}/api/v1/estado-diario/request-wa",
        url_webhook_twilio=f"{settings.PUBLIC_BASE_URL.rstrip('/')}/api/v1/estado-diario/request-tw",
        fecha_modificacion=config.fecha_modificacion,
    )


@router.get(
    "",
    response_model=ConfiguracionWhatsappResponse,
    summary="Obtener la configuración de WhatsApp (Meta)",
)
def obtener_configuracion(db: Session = Depends(get_db_maestra)):
    return _a_response(ConfiguracionWhatsappRepository(db).get_or_create(None))


@router.put(
    "",
    response_model=ConfiguracionWhatsappResponse,
    summary="Guardar la configuración de WhatsApp (Meta)",
)
def guardar_configuracion(
    datos: ConfiguracionWhatsappUpdate,
    db: Session = Depends(get_db_maestra),
    admin: UsuarioAdmin = Depends(require_admin),
):
    repo = ConfiguracionWhatsappRepository(db)
    config = repo.get_or_create(None)

    config.activo = datos.activo
    config.meta_phone_number_id = (datos.meta_phone_number_id or "").strip() or None
    config.meta_version_api = (datos.meta_version_api or "").strip() or "v21.0"
    config.modo_envio = datos.modo_envio
    config.proveedor = datos.proveedor
    config.twilio_account_sid = (datos.twilio_account_sid or "").strip() or None
    config.twilio_numero_whatsapp = (datos.twilio_numero_whatsapp or "").strip() or None
    config.plantilla_content_sid = (datos.plantilla_content_sid or "").strip() or None
    config.plantilla_nombre = (datos.plantilla_nombre or "").strip() or None
    config.plantilla_idioma = (datos.plantilla_idioma or "").strip() or "es"
    config.plantilla_botones = ",".join(
        p.strip() for p in (datos.plantilla_botones or "").split(",") if p.strip()
    ) or None
    config.validar_firma_webhook = datos.validar_firma_webhook

    # Campo vacío = el admin no quiso cambiar el secreto existente
    if datos.meta_token:
        config.meta_token_cifrado = cifrar(datos.meta_token.strip())
    if datos.twilio_auth_token:
        config.twilio_auth_token_cifrado = cifrar(datos.twilio_auth_token.strip())
    if datos.meta_verify_token:
        config.meta_verify_token_cifrado = cifrar(datos.meta_verify_token.strip())
    if datos.meta_app_secret:
        config.meta_app_secret_cifrado = cifrar(datos.meta_app_secret.strip())

    repo.save(config)
    logger.info("Configuración de WhatsApp actualizada por %s", admin.usuario)
    return _a_response(config)


@router.post(
    "/probar-conexion",
    response_model=OperacionResponse,
    summary="Probar el token de Meta leyendo el número emisor (no envía nada)",
)
def probar_conexion(db: Session = Depends(get_db_maestra)):
    config = ConfiguracionWhatsappRepository(db).get_or_create(None)
    try:
        if (config.proveedor or "meta") == "twilio":
            return OperacionResponse(
                exito=True, mensaje=f"Conexión correcta. {TwilioWhatsappClient(config).probar()}"
            )
        numero = MetaWhatsappClient(config).probar()
    except ErrorMeta as e:
        return OperacionResponse(exito=False, mensaje=str(e))
    except Exception as e:
        return OperacionResponse(exito=False, mensaje=f"No se pudo conectar: {e}")
    return OperacionResponse(exito=True, mensaje=f"Conexión correcta. Número emisor: {numero}.")
