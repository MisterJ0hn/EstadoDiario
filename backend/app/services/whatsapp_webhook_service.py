"""Orquestación del webhook público de WhatsApp (`/api/v1/estado-diario/request-wa`).

Este módulo existe por una razón puntual: **el callback de Meta no trae JWT**,
y sin JWT no hay guid de cliente, y sin guid no se sabe a qué base ir. Todo lo
que hay acá es resolver esa pregunta antes de poder trabajar. La lógica de
negocio —marcar leído, postergar, dejar la llamada en la bitácora— no cambió de
lugar: sigue en `EstadoDiarioService.webhook_whatsapp`, sobre la base del cliente.

El orden importa por seguridad: **primero se valida la firma, después se busca
el cliente.** Validar la firma solo necesita la configuración global (base
principal), así que un callback falso se rechaza sin haber abierto una sola
conexión contra la base de ningún estudio. Al revés, cualquiera que conociera la
URL podría hacernos recorrer todas las bases con un id inventado.

El mismo webhook recibe de Meta todo lo que pasa con la línea: respuestas, estados
de entrega ("sent", "delivered", "read", "failed") y mensajes de texto libre. Todo
eso queda en el registro que muestra la pantalla de WhatsApp (`_registrar`), pero
solo las respuestas a un botón de un recordatorio HACEN algo; el resto se responde
200 y nada más, porque Meta reintenta lo que contesta con error.

Cómo se resuelve el cliente, en orden:

1. `whatsapp_mensaje` en la base principal, que se escribe al enviar el mensaje
   (ver `WhatsappService.enviar_pendientes`). Es una consulta y es el camino
   normal.
2. Si el id no está anotado, se recorren los clientes activos buscándolo, igual
   que hace `app/jobs/enviar_recordatorios_whatsapp.py`. De paso rellena la
   tabla: cada id se recorre una vez y nunca más.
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
from app.repositories.estado_diario_agenda_repository import EstadoDiarioAgendaRepository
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
    db_maestra: Session, modo: Optional[str], token: Optional[str], desafio: Optional[str]
) -> str:
    """Respuesta al GET con que Meta comprueba la URL al suscribir el webhook:
    devuelve `hub.challenge` si el `hub.verify_token` es el configurado."""
    if modo != "subscribe" or not token_de_verificacion_valido(db_maestra, token):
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


def _registrar(cuerpo: dict) -> None:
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
                        codigo=error.get("code"),
                        motivo=" · ".join(dict.fromkeys(str(p) for p in partes if p)),
                    )
    except Exception:
        logger.exception("No se pudo registrar el callback de WhatsApp")


def procesar_callback(
    db_maestra: Session, cuerpo: bytes, firma: Optional[str] = None
) -> dict:
    """Autentica el callback, ubica al cliente de cada respuesta y delega en su base.

    Devuelve `exito=True` con el motivo cuando el callback es legítimo pero no
    hay nada que hacer con él (sin respuestas, id desconocido): Meta reintenta lo
    que responde con error, y reintentar algo que no va a cambiar es ruido
    eterno. Solo la firma inválida corta con 403.
    """
    motivo = validar_firma_meta(db_maestra, cuerpo, firma)
    if motivo:
        # No queda en `api_llamado_estado_diario`: esa tabla vive en la base de
        # un cliente y acá todavía no se sabe cuál (ni si existe). El log de la
        # aplicación es el único lugar posible.
        logger.warning("Webhook de WhatsApp rechazado: %s", motivo)
        raise ForbiddenException("Firma de WhatsApp inválida")

    try:
        datos = json.loads(cuerpo or b"{}")
    except ValueError:
        return _sin_procesar("El cuerpo no es JSON: nada que procesar")
    if not isinstance(datos, dict):
        return _sin_procesar("El cuerpo no es un objeto JSON: nada que procesar")

    _registrar(datos)

    respuestas = extraer_respuestas(datos)
    if not respuestas:
        return _sin_procesar("Sin respuestas de botón (estados de entrega u otros): nada que procesar")

    resultados: list[str] = []
    for respuesta in respuestas:
        guid = _resolver_cliente(db_maestra, respuesta.mensaje_id)
        if guid is None:
            resultados.append(_sin_procesar(f"No hay recordatorio con el mensaje {respuesta.mensaje_id}")["mensaje"])
            continue
        with sesion_tenant(guid) as db:
            resultados.append(EstadoDiarioService(db).webhook_whatsapp(
                respuesta.mensaje_id, respuesta.texto, respuesta.payload, respuesta.crudo
            )["mensaje"])
    return {"exito": True, "mensaje": " | ".join(resultados)}


def _sin_procesar(mensaje: str) -> dict:
    """Callback legítimo que no corresponde a ningún recordatorio nuestro.

    Mismo formato de respuesta que da el servicio cuando sí encuentra el
    cliente, para que Meta vea siempre lo mismo.
    """
    logger.info("Webhook de WhatsApp: %s", mensaje)
    return {"exito": True, "mensaje": mensaje}


def _resolver_cliente(db_maestra: Session, mensaje_id: str) -> Optional[str]:
    """Guid del cliente dueño del mensaje, o None si no lo reconoce nadie."""
    # La más reciente: `mensaje_id` no es único (ver el modelo), por el mismo
    # motivo por el que `find_by_mensaje_id` ordena igual del lado del cliente.
    envio = (
        db_maestra.query(WhatsappEnvio)
        .filter(WhatsappEnvio.mensaje_id == mensaje_id)
        .order_by(WhatsappEnvio.id.desc())
        .first()
    )
    if envio is not None:
        cliente = ClienteRepository(db_maestra).find_by_id(envio.cliente_id)
        if cliente is not None:
            return cliente.guid
        # La fila apunta a un cliente que ya no está: se cae al recorrido, que
        # como mucho no lo va a encontrar tampoco.
        logger.warning(
            "El envío %s apunta al cliente %s, que no existe", mensaje_id, envio.cliente_id
        )

    return _buscar_recorriendo_clientes(db_maestra, mensaje_id)


def _buscar_recorriendo_clientes(db_maestra: Session, mensaje_id: str) -> Optional[str]:
    """Respaldo: abre cada base de cliente hasta encontrar el mensaje.

    Cuando lo encuentra anota la fila que faltaba, así que cada mensaje paga este
    recorrido una sola vez.

    Una base caída no puede dejar sin respuesta a un callback que quizá era de
    otro cliente: se registra y se sigue con el siguiente.
    """
    for cliente in ClienteRepository(db_maestra).find_activos():
        if cliente.estado_aprovisionamiento != Cliente.APROV_LISTO:
            # Su base puede ni existir; intentar abrirla sería un error de
            # conexión por cada callback.
            continue
        try:
            with sesion_tenant(cliente.guid) as db:
                agenda = EstadoDiarioAgendaRepository(db).find_by_mensaje_id(mensaje_id)
                agenda_id = agenda.id if agenda else None
        except Exception:
            logger.exception(
                "No se pudo revisar la base del cliente %s buscando el mensaje %s",
                cliente.guid,
                mensaje_id,
            )
            continue

        if agenda_id is None:
            continue

        logger.info(
            "Mensaje %s resuelto por recorrido: es del cliente %s", mensaje_id, cliente.guid
        )
        _anotar_envio_faltante(db_maestra, mensaje_id, cliente.cliente_id, agenda_id)
        return cliente.guid

    return None


def _anotar_envio_faltante(
    db_maestra: Session, mensaje_id: str, cliente_id: int, agenda_id: int
) -> None:
    """Rellena `whatsapp_mensaje` con lo que el recorrido acaba de averiguar.

    Que falle no cambia el resultado del callback, que ya está resuelto: solo
    significa que el próximo del mismo mensaje vuelve a recorrer.
    """
    try:
        db_maestra.add(WhatsappEnvio(
            mensaje_id=mensaje_id,
            cliente_id=cliente_id,
            agenda_id=agenda_id,
            fecha_envio=datetime.now(timezone.utc),
        ))
        db_maestra.commit()
    except Exception:
        db_maestra.rollback()
        logger.exception("No se pudo anotar el envío %s encontrado por recorrido", mensaje_id)
