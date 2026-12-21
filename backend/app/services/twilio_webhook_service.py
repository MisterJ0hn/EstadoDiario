"""Orquestación del webhook público de Twilio (`/api/v1/estado-diario/request-tw`).

Es el gemelo de `whatsapp_webhook_service.py` (Meta): mismo problema (el callback
no trae JWT, así que hay que averiguar de qué cliente es) y mismo orden por
seguridad — **primero la firma, después el cliente** —, pero con el formato de
Twilio: un POST form-urlencoded con `OriginalRepliedMessageSid`, `ButtonText` y
`ButtonPayload`.

La búsqueda del cliente y la lógica de negocio (resolver o postergar) se
comparten con Meta: el SID de Twilio se guarda en las mismas columnas que el id
de mensaje de Meta (`whatsapp_mensaje_id` / `whatsapp_mensaje.mensaje_id`).
"""

import logging
from typing import Optional

from sqlalchemy.orm import Session

from app.core.database import sesion_tenant
from app.core.exceptions import ForbiddenException
from app.services.estado_diario_service import EstadoDiarioService
from app.services.whatsapp_service import validar_firma_twilio
from app.services.whatsapp_webhook_service import _resolver_cliente, _sin_procesar

logger = logging.getLogger(__name__)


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
