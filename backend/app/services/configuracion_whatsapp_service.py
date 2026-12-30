"""La cuenta de WhatsApp de un estudio: leerla, guardarla, probarla y conectar su webhook.

Todo trabaja sobre la fila de UN cliente, el del constructor. Los secretos entran y se
cifran, pero no vuelven a salir: la respuesta solo dice si hay uno guardado.
"""

import secrets
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.crypto import cifrar, descifrar
from app.core.exceptions import BadRequestException
from app.models.maestra.configuracion_whatsapp import ConfiguracionWhatsapp
from app.repositories.configuracion_whatsapp_repository import ConfiguracionWhatsappRepository
from app.schemas.configuracion_whatsapp import (
    ConfiguracionWhatsappResponse,
    ConfiguracionWhatsappUpdate,
    EstadoWhatsappResponse,
    OperacionResponse,
)
from app.services.whatsapp_proveedores import (
    ErrorMeta,
    WhapiWhatsappClient,
    proveedor_de,
    url_webhook,
)

# (campo del formulario, columna cifrada)
_SECRETOS = (
    ("meta_token", "meta_token_cifrado"),
    ("meta_verify_token", "meta_verify_token_cifrado"),
    ("meta_app_secret", "meta_app_secret_cifrado"),
    ("twilio_auth_token", "twilio_auth_token_cifrado"),
    ("whapi_token", "whapi_token_cifrado"),
)
_TEXTOS = (
    "meta_phone_number_id",
    "twilio_account_sid",
    "twilio_numero_whatsapp",
    "plantilla_content_sid",
    "plantilla_nombre",
)


def _limpio(texto: Optional[str]) -> Optional[str]:
    return (texto or "").strip() or None


class ConfiguracionWhatsappService:
    def __init__(self, db_maestra: Session, cliente_id: int):
        self.cliente_id = cliente_id
        self.repo = ConfiguracionWhatsappRepository(db_maestra)

    def obtener(self) -> ConfiguracionWhatsappResponse:
        # Consultar no crea la fila: que exista significa que el estudio la configuró.
        return self._a_response(self.repo.find_by_cliente(self.cliente_id))

    def estado(self) -> EstadoWhatsappResponse:
        config = self.repo.find_by_cliente(self.cliente_id)
        if config is None:
            return EstadoWhatsappResponse(disponible=False, motivo="WhatsApp sin configurar")
        motivo = (
            proveedor_de(config).falta(config) if config.activo else "WhatsApp está desactivado"
        )
        return EstadoWhatsappResponse(
            disponible=motivo is None, proveedor=config.proveedor or "meta", motivo=motivo
        )

    def guardar(self, datos: ConfiguracionWhatsappUpdate) -> ConfiguracionWhatsappResponse:
        config = self.repo.find_by_cliente(self.cliente_id)
        if config is None:
            config = ConfiguracionWhatsapp(cliente_id=self.cliente_id, activo=False)
        if not config.webhook_clave:
            config.webhook_clave = secrets.token_urlsafe(32)
        if not config.webhook_secreto_cifrado:
            config.webhook_secreto_cifrado = cifrar(secrets.token_urlsafe(32))

        config.proveedor = datos.proveedor
        config.modo_envio = datos.modo_envio
        config.validar_firma_webhook = datos.validar_firma_webhook
        for campo in _TEXTOS:
            setattr(config, campo, _limpio(getattr(datos, campo)))
        config.meta_version_api = _limpio(datos.meta_version_api) or "v21.0"
        config.plantilla_idioma = _limpio(datos.plantilla_idioma) or "es"
        config.plantilla_botones = ",".join(
            p.strip() for p in (datos.plantilla_botones or "").split(",") if p.strip()
        ) or None
        for campo, columna in _SECRETOS:
            # Vacío = no se quiso cambiar el guardado.
            valor = _limpio(getattr(datos, campo))
            if valor:
                setattr(config, columna, cifrar(valor))

        if datos.activo:
            falta = proveedor_de(config).falta(config)
            if falta:
                raise BadRequestException(f"No se puede activar: {falta[0].lower()}{falta[1:]}")
            if not config.activo:
                config.activado_en = datetime.now(timezone.utc)
        config.activo = datos.activo
        return self._a_response(self.repo.save(config))

    def probar(self) -> OperacionResponse:
        """Comprueba lo GUARDADO, sin enviar nada."""
        config = self.repo.find_by_cliente(self.cliente_id)
        if config is None:
            return OperacionResponse(exito=False, mensaje="Guarde la configuración antes de probarla")
        try:
            detalle = proveedor_de(config)(config).probar()
        except ErrorMeta as e:
            return OperacionResponse(exito=False, mensaje=str(e))
        return OperacionResponse(exito=True, mensaje=f"Conexión correcta. {detalle}")

    def configurar_webhook(self) -> OperacionResponse:
        """Registra el webhook en el canal de Whapi. En Meta y Twilio se pega a mano."""
        config = self.repo.find_by_cliente(self.cliente_id)
        if config is None or not config.whapi_token_cifrado:
            return OperacionResponse(exito=False, mensaje="Guarde primero el token del canal de Whapi")
        if not settings.PUBLIC_BASE_URL.startswith("https://"):
            return OperacionResponse(
                exito=False,
                mensaje="El servidor no tiene una dirección pública https (PUBLIC_BASE_URL)",
            )
        try:
            WhapiWhatsappClient(config).configurar_webhook(
                url_webhook("whapi", config.webhook_clave),
                descifrar(config.webhook_secreto_cifrado),
            )
        except ErrorMeta as e:
            return OperacionResponse(exito=False, mensaje=str(e))
        return OperacionResponse(
            exito=True, mensaje="Webhook configurado: las respuestas de los botones ya llegan al sistema."
        )

    @staticmethod
    def _a_response(config: Optional[ConfiguracionWhatsapp]) -> ConfiguracionWhatsappResponse:
        if config is None:
            return ConfiguracionWhatsappResponse(
                activo=False, meta_phone_number_id=None, meta_version_api="v21.0",
                plantilla_nombre=None, plantilla_idioma="es", plantilla_botones=None,
                validar_firma_webhook=True,
            )
        clave = config.webhook_clave
        return ConfiguracionWhatsappResponse(
            activo=config.activo,
            proveedor=config.proveedor or "meta",
            modo_envio=config.modo_envio or "plantilla",
            tiene_token=bool(config.meta_token_cifrado),
            meta_phone_number_id=config.meta_phone_number_id,
            tiene_verify_token=bool(config.meta_verify_token_cifrado),
            tiene_app_secret=bool(config.meta_app_secret_cifrado),
            meta_version_api=config.meta_version_api,
            twilio_account_sid=config.twilio_account_sid,
            tiene_twilio_token=bool(config.twilio_auth_token_cifrado),
            twilio_numero_whatsapp=config.twilio_numero_whatsapp,
            plantilla_content_sid=config.plantilla_content_sid,
            tiene_whapi_token=bool(config.whapi_token_cifrado),
            plantilla_nombre=config.plantilla_nombre,
            plantilla_idioma=config.plantilla_idioma,
            plantilla_botones=config.plantilla_botones,
            validar_firma_webhook=config.validar_firma_webhook,
            url_webhook=url_webhook("meta", clave) if clave else "",
            url_webhook_twilio=url_webhook("twilio", clave) if clave else "",
            url_webhook_whapi=url_webhook("whapi", clave) if clave else "",
            fecha_modificacion=config.fecha_modificacion,
        )
