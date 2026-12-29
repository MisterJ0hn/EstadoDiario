"""Orquestación del webhook público de Twilio (`/api/v1/estado-diario/request-tw`).

Es el gemelo de `whatsapp_webhook_service.py` (Meta): mismo problema (el callback
no trae JWT, así que hay que averiguar de qué cliente es) y mismo orden por
seguridad — **primero la firma, después el cliente** —, pero con el formato de
Twilio: un POST form-urlencoded con `OriginalRepliedMessageSid`, `ButtonText` y
`ButtonPayload`. Acá llegan además los avisos de entrega, que se piden en cada
envío (`TwilioWhatsappClient._aviso_de_entrega`): solo alimentan el registro.

La búsqueda del cliente y la lógica de negocio (resolver o postergar) se
comparten con Meta: el SID de Twilio se guarda en las mismas columnas que el id
de mensaje de Meta (`whatsapp_mensaje_id` / `whatsapp_mensaje.mensaje_id`).
"""

import logging
from typing import Optional

from sqlalchemy.orm import Session

from app.core.database import sesion_tenant
from app.core.exceptions import ForbiddenException
from app.models.maestra.whatsapp_log import WhatsappLog
from app.services import whatsapp_log_service
from app.services.estado_diario_service import EstadoDiarioService
from app.services.whatsapp_service import validar_firma_twilio
from app.services.whatsapp_webhook_service import _resolver_cliente, _sin_procesar

logger = logging.getLogger(__name__)

# Estados de Twilio → los nuestros. "queued", "sending" y "sent" no están: la fila
# nace enviada.
_ESTADOS_TWILIO = {
    "delivered": WhatsappLog.ESTADO_ENTREGADO,
    "read": WhatsappLog.ESTADO_LEIDO,
    "undelivered": WhatsappLog.ESTADO_FALLIDO,
    "failed": WhatsappLog.ESTADO_FALLIDO,
}


def _registrar(datos: dict) -> None:
    """Deja en `whatsapp_log` el mensaje recibido o el aviso de entrega.

    Es solo registro: nada de lo que falle acá cambia la respuesta a Twilio."""
    try:
        mensaje_id = str(datos.get("MessageSid") or "")
        # `MessageStatus` solo viene en los avisos de entrega; un mensaje entrante
        # trae `SmsStatus=received`.
        if datos.get("MessageStatus"):
            estado = _ESTADOS_TWILIO.get(str(datos["MessageStatus"]).lower())
            if estado is not None:
                whatsapp_log_service.actualizar_estado(
                    mensaje_id, estado,
                    codigo=datos.get("ErrorCode"),
                    motivo=datos.get("ChannelStatusMessage") or datos.get("ErrorMessage"),
                )
            return

        texto = str(datos.get("ButtonText") or datos.get("Body") or "").strip()
        if str(datos.get("NumMedia") or "0") != "0":
            texto = f"[Archivo adjunto] {texto}".strip()
        whatsapp_log_service.registrar_recibido(
            proveedor="twilio",
            numero=str(datos.get("From") or ""),
            texto=texto or "[Mensaje vacío]",
            mensaje_id=mensaje_id,
            responde_a=str(datos.get("OriginalRepliedMessageSid") or "").strip() or None,
            contacto=datos.get("ProfileName"),
        )
    except Exception:
        logger.exception("No se pudo registrar el callback de Twilio")


def procesar_callback(
    db_maestra: Session,
    datos: dict,
    firma: Optional[str] = None,
    urls: Optional[list[str]] = None,
) -> dict:
    """Autentica el callback, ubica al cliente y delega en su base.

    Devuelve `exito=True` con el motivo cuando el callback es legítimo pero no
    hay nada que hacer con él (estados de entrega, SID desconocido): Twilio
    reintenta lo que responde con error. Solo la firma inválida corta con 403.
    """
    motivo = validar_firma_twilio(db_maestra, urls or [], datos, firma)
    if motivo:
        logger.warning("Webhook de Twilio rechazado: %s", motivo)
        raise ForbiddenException("Firma de Twilio inválida")

    _registrar(datos)

    sid = str(datos.get("OriginalRepliedMessageSid") or "").strip()
    if not sid:
        return _sin_procesar("Sin OriginalRepliedMessageSid (estado de entrega u otro): nada que procesar")

    guid = _resolver_cliente(db_maestra, sid)
    if guid is None:
        return _sin_procesar(f"No hay recordatorio con el SID {sid}")

    with sesion_tenant(guid) as db:
        return EstadoDiarioService(db).webhook_whatsapp(
            sid,
            str(datos.get("ButtonText") or "").strip(),
            str(datos.get("ButtonPayload") or "").strip(),
            dict(datos),
            canal="request-tw",
        )
