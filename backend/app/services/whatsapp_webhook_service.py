"""Webhook público de Meta, y lo que comparten los tres proveedores.

**Quien llama es el proveedor y no trae JWT**, así que el estudio no puede salir de un
token: sale de la URL. Cada uno tiene la suya, con una clave aleatoria
(`ConfiguracionWhatsapp.webhook_clave`), y el callback se valida con los secretos de ESE
estudio. A partir de ahí todo ocurre dentro de su base: un id de mensaje de otro estudio
simplemente no existe ahí, de modo que nadie puede tocar lo ajeno ni con una firma válida.

El orden importa: **primero se autentica, después se abre la base del cliente.**

**Las URL antiguas** (`/estado-diario/request-wa` y `request-tw`) eran una sola para
todos. Siguen recibiendo, sin `cliente_id` en la configuración, solo las respuestas a los
mensajes que salieron con la cuenta de la plataforma; el estudio se busca por el id del
mensaje en `whatsapp_mensaje` (ver `WhatsappEnvio`). Se pueden quitar cuando ya nadie
responda esos mensajes.

El webhook recibe todo lo que pasa con la línea: respuestas, estados de entrega
("sent", "delivered", "read", "failed") y texto libre. Todo queda en el registro que
muestra la pantalla de WhatsApp (`_registrar`), pero solo las respuestas a un botón de un
recordatorio HACEN algo; el resto se responde 200 y nada más, porque Meta reintenta lo
que contesta con error.
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.core.database import sesion_tenant
from app.core.exceptions import ForbiddenException
from app.models.maestra.cliente import Cliente
from app.models.maestra.whatsapp_envio import WhatsappEnvio
from app.models.maestra.whatsapp_log import WhatsappLog
from app.repositories.cliente_repository import ClienteRepository
from app.services import whatsapp_log_service
from app.services.estado_diario_service import EstadoDiarioService
from app.services.whatsapp_service import token_de_verificacion_valido, validar_firma_meta

logger = logging.getLogger(__name__)


# Estados de entrega de Meta → los nuestros. "sent" no está: la fila nace enviada.
_ESTADOS_META = {
    "delivered": WhatsappLog.ESTADO_ENTREGADO,
    "read": WhatsappLog.ESTADO_LEIDO,
    "failed": WhatsappLog.ESTADO_FALLIDO,
}

# Cómo se nombra en el registro lo que llega sin texto. El archivo no se guarda.
_ADJUNTOS_META = {
    "image": "Imagen", "video": "Video", "audio": "Audio", "document": "Documento",
    "sticker": "Sticker", "location": "Ubicación", "contacts": "Contacto",
}


@dataclass(frozen=True)
class RespuestaBoton:
    """Una persona tocó un botón de un recordatorio."""

    mensaje_id: str  # id del mensaje ORIGINAL que enviamos (`context.id`)
    texto: str  # lo que dice el botón ("Resuelto")
    payload: str  # lo que fijamos al enviar (minutos de postergación)
    crudo: dict  # el mensaje tal como llegó, para la bitácora


def verificar_suscripcion(
    config, modo: Optional[str], token: Optional[str], desafio: Optional[str]
) -> str:
    """Respuesta al GET con que Meta comprueba la URL al suscribir el webhook:
    devuelve `hub.challenge` si el `hub.verify_token` es el configurado."""
    if modo != "subscribe" or not token_de_verificacion_valido(config, token):
        logger.warning("Verificación del webhook de WhatsApp rechazada (modo=%s)", modo)
        raise ForbiddenException("Token de verificación inválido")
    return desafio or ""


def extraer_respuestas(cuerpo: dict) -> list[RespuestaBoton]:
    """Las respuestas a botones que trae un callback de Meta.

    Un botón de plantilla llega como `type: "button"` (`button.payload` y
    `button.text`); uno de mensaje interactivo, como `type: "interactive"` con
    `button_reply`. En los dos casos `context.id` es el mensaje al que responde.
    """
    respuestas: list[RespuestaBoton] = []
    for entrada in cuerpo.get("entry") or []:
        for cambio in (entrada or {}).get("changes") or []:
            valor = (cambio or {}).get("value") or {}
            for mensaje in valor.get("messages") or []:
                mensaje_id = str(((mensaje.get("context") or {}).get("id")) or "").strip()
                if not mensaje_id:
                    continue
                tipo = mensaje.get("type")
                if tipo == "button":
                    boton = mensaje.get("button") or {}
                    texto, payload = boton.get("text"), boton.get("payload")
                elif tipo == "interactive":
                    respuesta = (mensaje.get("interactive") or {}).get("button_reply") or {}
                    texto, payload = respuesta.get("title"), respuesta.get("id")
                else:
                    continue
                respuestas.append(RespuestaBoton(
                    mensaje_id=mensaje_id,
                    texto=str(texto or "").strip(),
                    payload=str(payload or "").strip(),
                    crudo=mensaje,
                ))
    return respuestas


def _texto_recibido(mensaje: dict) -> str:
    """Lo que se lee en el chat de un mensaje entrante, sea del tipo que sea."""
    tipo = str(mensaje.get("type") or "")
    contenido = mensaje.get(tipo)
    contenido = contenido if isinstance(contenido, dict) else {}
    if tipo == "text":
        texto = contenido.get("body")
    elif tipo == "button":
        texto = contenido.get("text")
    elif tipo == "interactive":
        opcion = contenido.get("button_reply") or contenido.get("list_reply") or {}
        texto = opcion.get("title")
    elif tipo == "reaction":
        texto = contenido.get("emoji")
    else:
        adjunto = f"[{_ADJUNTOS_META.get(tipo, 'Mensaje no compatible')}]"
        texto = " ".join(p for p in (adjunto, contenido.get("caption")) if p)
    return str(texto or "[Mensaje vacío]").strip()


def _fecha_de_meta(valor) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(int(valor), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _registrar(config, cuerpo: dict) -> None:
    """Deja en `whatsapp_log` los mensajes y los avisos de entrega del callback.

    Es solo registro: nada de lo que falle acá cambia la respuesta a Meta."""
    try:
        for entrada in cuerpo.get("entry") or []:
            for cambio in (entrada or {}).get("changes") or []:
                valor = (cambio or {}).get("value") or {}
                nombres = {
                    c.get("wa_id"): (c.get("profile") or {}).get("name")
                    for c in valor.get("contacts") or []
                }
                for mensaje in valor.get("messages") or []:
                    whatsapp_log_service.registrar_recibido(
                        proveedor="meta",
                        cliente_id=config.cliente_id,
                        numero=str(mensaje.get("from") or ""),
                        texto=_texto_recibido(mensaje),
                        mensaje_id=str(mensaje.get("id") or ""),
                        responde_a=(mensaje.get("context") or {}).get("id"),
                        contacto=nombres.get(mensaje.get("from")),
                        fecha_hora=_fecha_de_meta(mensaje.get("timestamp")),
                    )
                for aviso in valor.get("statuses") or []:
                    estado = _ESTADOS_META.get(aviso.get("status"))
                    if estado is None:
                        continue
                    error = (aviso.get("errors") or [{}])[0] or {}
                    detalle = (error.get("error_data") or {}).get("details")
                    partes = [error.get("title") or error.get("message"), detalle]
                    whatsapp_log_service.actualizar_estado(
                        str(aviso.get("id") or ""), estado,
                        cliente_id=config.cliente_id,
                        codigo=error.get("code"),
                        motivo=" · ".join(dict.fromkeys(str(p) for p in partes if p)),
                    )
    except Exception:
        logger.exception("No se pudo registrar el callback de WhatsApp")


def procesar_callback(
    db_maestra: Session, config, cuerpo: bytes, firma: Optional[str] = None
) -> dict:
    """Autentica el callback y delega cada respuesta en la base del estudio.

    `config` es la del estudio dueño de la URL, o la antigua de la plataforma.

    Devuelve `exito=True` con el motivo cuando el callback es legítimo pero no
    hay nada que hacer con él (sin respuestas, id desconocido): Meta reintenta lo
    que responde con error, y reintentar algo que no va a cambiar es ruido
    eterno. Solo la firma inválida corta con 403.
    """
    motivo = validar_firma_meta(config, cuerpo, firma)
    if motivo:
        # No queda en `api_llamado_estado_diario`: esa tabla vive en la base de
        # un cliente y no se abre por un callback sin autenticar.
        logger.warning("Webhook de WhatsApp rechazado: %s", motivo)
        raise ForbiddenException("Firma de WhatsApp inválida")

    try:
        datos = json.loads(cuerpo or b"{}")
    except ValueError:
        return _sin_procesar("El cuerpo no es JSON: nada que procesar")
    if not isinstance(datos, dict):
        return _sin_procesar("El cuerpo no es un objeto JSON: nada que procesar")

    _registrar(config, datos)

    respuestas = extraer_respuestas(datos)
    if not respuestas:
        return _sin_procesar("Sin respuestas de botón (estados de entrega u otros): nada que procesar")

    resultados = [
        aplicar_respuesta(db_maestra, config, r.mensaje_id, r.texto, r.payload, r.crudo)["mensaje"]
        for r in respuestas
    ]
    return {"exito": True, "mensaje": " | ".join(resultados)}


# ── Común a los tres proveedores ──────────────────────────────────────────


def aplicar_respuesta(
    db_maestra: Session, config, mensaje_id: str, texto: str, payload: str,
    crudo: dict, canal: str = "request-wa",
) -> dict:
    """Resuelve o posterga el recordatorio, en la base del estudio que corresponde."""
    guid = _resolver_cliente(db_maestra, config.cliente_id, mensaje_id)
    if guid is None:
        return _sin_procesar(f"No hay recordatorio con el mensaje {mensaje_id}")
    with sesion_tenant(guid) as db:
        return EstadoDiarioService(db).webhook_whatsapp(
            mensaje_id, texto, payload, crudo, canal=canal
        )


def _sin_procesar(mensaje: str) -> dict:
    """Callback legítimo que no corresponde a ningún recordatorio nuestro.

    Mismo formato de respuesta que da el servicio cuando sí encuentra el
    cliente, para que Meta vea siempre lo mismo.
    """
    logger.info("Webhook de WhatsApp: %s", mensaje)
    return {"exito": True, "mensaje": mensaje}


def _resolver_cliente(
    db_maestra: Session, cliente_id: Optional[int], mensaje_id: str
) -> Optional[str]:
    """Guid del estudio en cuya base hay que buscar el mensaje, o None.

    Con `cliente_id` (el dueño de la URL) no hay nada que averiguar. Sin él, el callback
    es de la antigua cuenta de la plataforma y solo vale lo anotado en `whatsapp_mensaje`.
    """
    if cliente_id is None:
        # La más reciente: `mensaje_id` no es único (ver el modelo).
        envio = (
            db_maestra.query(WhatsappEnvio)
            .filter(WhatsappEnvio.mensaje_id == mensaje_id)
            .order_by(WhatsappEnvio.id.desc())
            .first()
        )
        if envio is None:
            return None
        cliente_id = envio.cliente_id

    cliente = ClienteRepository(db_maestra).find_by_id(cliente_id)
    if cliente is None or cliente.estado_aprovisionamiento != Cliente.APROV_LISTO:
        return None
    return cliente.guid
