"""Webhook público de Whapi.

Mismas reglas que el de Meta (ver `whatsapp_webhook_service.py`), con dos diferencias:

- **No viene firmado.** Lo autentica una cabecera secreta que el propio sistema registra
  en el canal (`WhapiWhatsappClient.configurar_webhook`).
- **Avisa de TODO lo que pasa en el número**, que es un WhatsApp común vinculado como
  dispositivo: grupos, conversaciones privadas y lo que la persona escribe desde su
  teléfono. Nada de eso es del sistema y no se guarda: solo cuentan los mensajes de
  alguien a quien el estudio le envió un recordatorio.
"""

import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenException
from app.models.maestra.whatsapp_log import WhatsappLog
from app.services import whatsapp_log_service
from app.services.whatsapp_service import validar_secreto_whapi
from app.services.whatsapp_webhook_service import _sin_procesar, aplicar_respuesta

logger = logging.getLogger(__name__)

# Estados de Whapi → los nuestros. "pending" y "sent" no están: la fila nace enviada.
_ESTADOS_WHAPI = {
    "delivered": WhatsappLog.ESTADO_ENTREGADO,
    "read": WhatsappLog.ESTADO_LEIDO,
    "played": WhatsappLog.ESTADO_LEIDO,
    "failed": WhatsappLog.ESTADO_FALLIDO,
}

_ADJUNTOS_WHAPI = {
    "image": "Imagen", "video": "Video", "gif": "Video", "short": "Video", "audio": "Audio",
    "voice": "Audio", "document": "Documento", "sticker": "Sticker",
    "location": "Ubicación", "live_location": "Ubicación", "contact": "Contacto",
    "contact_list": "Contacto",
}


def _dicts(valor) -> list[dict]:
    return [x for x in valor if isinstance(x, dict)] if isinstance(valor, list) else []


def _sub(datos: dict, clave: str) -> dict:
    valor = datos.get(clave)
    return valor if isinstance(valor, dict) else {}


def _personales(datos: dict) -> list[dict]:
    """Los mensajes que alguien nos escribió, uno a uno: ni propios ni de grupos."""
    return [
        m for m in _dicts(datos.get("messages"))
        if not m.get("from_me")
        and not str(m.get("chat_id") or "").endswith(("@g.us", "@newsletter", "@broadcast"))
    ]


def _boton(mensaje: dict) -> Optional[tuple[str, str]]:
    """`(texto, id)` del botón que se tocó, o None si el mensaje es otra cosa."""
    if mensaje.get("type") != "reply":
        return None
    boton = _sub(_sub(mensaje, "reply"), "buttons_reply")
    if not boton:
        return None
    # Whapi antepone su propio prefijo al id: "ButtonsV3:15".
    return str(boton.get("title") or "").strip(), str(boton.get("id") or "").split(":")[-1].strip()


def _texto(mensaje: dict) -> str:
    boton = _boton(mensaje)
    if boton:
        return boton[0] or "[Mensaje vacío]"
    tipo = str(mensaje.get("type") or "")
    contenido = _sub(mensaje, tipo)
    if tipo in ("text", "link_preview"):
        texto = contenido.get("body")
    else:
        adjunto = f"[{_ADJUNTOS_WHAPI.get(tipo, 'Mensaje no compatible')}]"
        texto = " ".join(p for p in (adjunto, contenido.get("caption")) if p)
    return str(texto or "[Mensaje vacío]").strip()


def _fecha(valor) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(int(float(valor)), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _registrar(config, datos: dict) -> None:
    """Solo registro: nada de lo que falle acá cambia la respuesta a Whapi."""
    try:
        for mensaje in _personales(datos):
            # Reacciones, ediciones y borrados: no son un mensaje nuevo.
            if mensaje.get("type") in ("action", "system"):
                continue
            whatsapp_log_service.registrar_recibido(
                proveedor="whapi",
                cliente_id=config.cliente_id,
                numero=str(mensaje.get("from") or mensaje.get("chat_id") or "").split("@")[0],
                texto=_texto(mensaje),
                mensaje_id=str(mensaje.get("id") or ""),
                responde_a=_sub(mensaje, "context").get("quoted_id"),
                contacto=mensaje.get("from_name"),
                fecha_hora=_fecha(mensaje.get("timestamp")),
                solo_conocidos=True,
            )
        for aviso in _dicts(datos.get("statuses")):
            estado = _ESTADOS_WHAPI.get(aviso.get("status"))
            if estado is None:
                continue
            error = next(iter(_dicts(aviso.get("errors"))), {})
            whatsapp_log_service.actualizar_estado(
                str(aviso.get("id") or ""), estado,
                cliente_id=config.cliente_id,
                codigo=error.get("code"),
                motivo=" · ".join(str(p) for p in (error.get("message"), error.get("details")) if p),
            )
    except Exception:
        logger.exception("No se pudo registrar el callback de Whapi")


def procesar_callback(
    db_maestra: Session, config, datos: dict, secreto: Optional[str] = None
) -> dict:
    """Autentica el callback y delega cada respuesta en la base del estudio."""
    motivo = validar_secreto_whapi(config, secreto)
    if motivo:
        logger.warning("Webhook de Whapi rechazado: %s", motivo)
        raise ForbiddenException("Webhook de Whapi sin autorización")

    _registrar(config, datos)

    resultados = []
    for mensaje in _personales(datos):
        boton = _boton(mensaje)
        original = str(_sub(mensaje, "context").get("quoted_id") or "").strip()
        if boton is None or not original:
            continue
        resultados.append(aplicar_respuesta(
            db_maestra, config, original, *boton, mensaje, canal="request-whapi"
        )["mensaje"])
    if not resultados:
        return _sin_procesar("Sin respuestas de botón (estados de entrega u otros): nada que procesar")
    return {"exito": True, "mensaje": " | ".join(resultados)}
