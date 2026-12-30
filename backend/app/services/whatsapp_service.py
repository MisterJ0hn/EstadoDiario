"""Envío de los recordatorios de un estudio por WhatsApp, y firmas de sus webhooks.

**Cada estudio envía con su propia cuenta** (`configuracion_whatsapp.cliente_id`). Si no
configuró la suya no se envía nada: no hay cuenta de la plataforma como respaldo, porque
un recordatorio que sale de un número ajeno es peor que uno que no sale.

Cómo se habla con cada proveedor está en `whatsapp_proveedores.py`. La otra mitad del
circuito es el webhook que recibe la respuesta de los botones (`whatsapp_webhook_service.py`,
`twilio_webhook_service.py` y `whapi_webhook_service.py`); de acá usan las funciones que
autentican cada callback, que reciben la configuración del estudio dueño de la URL.
"""

import base64
import hashlib
import hmac
import logging
import time
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.core.crypto import descifrar
from app.models.estado_diario_agenda import EstadoDiarioAgenda
from app.repositories.configuracion_whatsapp_repository import ConfiguracionWhatsappRepository
from app.repositories.estado_diario_agenda_repository import EstadoDiarioAgendaRepository
from app.services import whatsapp_log_service
from app.services.whatsapp_proveedores import (
    ErrorMeta,
    Recordatorio,
    limpiar_variable,
    normalizar_telefono,
    proveedor_de,
)

logger = logging.getLogger(__name__)

# ── Verificación y firma del webhook ──────────────────────────────────────


def token_de_verificacion_valido(config, token: Optional[str]) -> bool:
    """¿El `hub.verify_token` del GET de verificación es el que se configuró?

    Es lo que Meta manda al suscribir la URL del webhook en su panel; la
    comparación es de tiempo constante porque la URL es pública."""
    if not config.meta_verify_token_cifrado or not token:
        return False
    esperado = descifrar(config.meta_verify_token_cifrado)
    return hmac.compare_digest(esperado.encode(), token.encode())


def validar_firma_meta(config, cuerpo: bytes, firma: Optional[str]) -> Optional[str]:
    """Verifica la cabecera X-Hub-Signature-256 de un callback de Meta.

    Devuelve None si el request es legítimo y, si no, el motivo del rechazo.

    Meta firma el cuerpo EXACTO (bytes, sin reparsear) con HMAC-SHA256 y el App
    Secret de la app. Si la validación está apagada, o no hay App Secret
    guardado, no se valida y se deja constancia en el log: sin el secreto no hay
    contra qué comparar, y rechazar todo dejaría el webhook mudo. Aun así hace falta
    conocer la clave de la URL, que es aleatoria y distinta en cada estudio.
    """
    if not config.validar_firma_webhook:
        return None
    if not config.meta_app_secret_cifrado:
        logger.warning(
            "Webhook de WhatsApp sin validar la firma: falta el App Secret de Meta en la configuración"
        )
        return None
    if not firma:
        return "Falta la cabecera X-Hub-Signature-256"

    secreto = descifrar(config.meta_app_secret_cifrado).encode()
    esperada = "sha256=" + hmac.new(secreto, cuerpo, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(esperada, firma.strip()):
        return "Firma X-Hub-Signature-256 inválida"
    return None


def validar_firma_twilio(
    config, urls: list[str], params: dict, firma: Optional[str]
) -> Optional[str]:
    """Verifica la cabecera X-Twilio-Signature de un callback de Twilio.

    Devuelve None si el request es legítimo (o si la validación está apagada) y,
    si no, el motivo del rechazo.

    Twilio firma con HMAC-SHA1 y el Auth Token: URL exacta que tiene configurada
    en su consola + cada parámetro del POST (nombre y valor, ordenados por
    nombre). Detrás del proxy el backend ve otra URL que la pública, por eso se
    prueban varias candidatas (ver el endpoint).
    """
    if not config.validar_firma_webhook:
        return None
    if not config.twilio_auth_token_cifrado:
        return "La validación de firma está activa pero falta el Auth Token de Twilio"
    if not firma:
        return "Falta la cabecera X-Twilio-Signature"

    token = descifrar(config.twilio_auth_token_cifrado).encode()
    parametros = "".join(f"{k}{params[k]}" for k in sorted(params))
    for url in urls:
        digest = hmac.new(token, (url + parametros).encode(), hashlib.sha1).digest()
        if hmac.compare_digest(base64.b64encode(digest).decode(), firma.strip()):
            return None
    return f"Firma X-Twilio-Signature inválida (URLs probadas: {', '.join(urls) or 'ninguna'})"


def validar_secreto_whapi(config, secreto: Optional[str]) -> Optional[str]:
    """Verifica la cabecera que el propio sistema registró en el canal de Whapi
    (`WhapiWhatsappClient.configurar_webhook`). Mismo contrato que las otras dos, pero
    esta no se puede apagar: no depende de ningún dato que haya que ir a buscar."""
    if not config.webhook_secreto_cifrado:
        return "El webhook de Whapi no está configurado"
    esperado = descifrar(config.webhook_secreto_cifrado)
    if not secreto or not hmac.compare_digest(esperado.encode(), secreto.encode()):
        return "Cabecera secreta ausente o inválida"
    return None


# ── Envío ─────────────────────────────────────────────────────────────────


class WhatsappService:
    def __init__(self, db: Session, db_maestra: Session, cliente_id: int):
        # Base del cliente: los recordatorios y su estado de envío.
        self.db = db
        # De qué cliente es esa base; el servicio no puede deducirlo de `db` porque
        # una sesión no sabe a qué cliente pertenece.
        self.cliente_id = cliente_id
        # Base principal: las credenciales del estudio.
        self.config_repo = ConfiguracionWhatsappRepository(db_maestra)
        self.agenda_repo = EstadoDiarioAgendaRepository(db)

    def enviar_pendientes(self) -> dict:
        config = self.config_repo.find_by_cliente(self.cliente_id)

        # No tener WhatsApp, o tenerlo apagado, es una elección del estudio y no un
        # error de la corrida.
        if config is None or not config.activo:
            motivo = "WhatsApp sin configurar" if config is None else "El envío de WhatsApp está desactivado"
            return {"exito": True, "mensaje": motivo, "procesados": 0}
        proveedor = proveedor_de(config)
        falta = proveedor.falta(config)
        if falta:
            return {"exito": False, "mensaje": falta, "procesados": 0}
        try:
            cliente = proveedor(config)
        except ErrorMeta as e:
            return {"exito": False, "mensaje": str(e), "procesados": 0}

        # Lo que venció antes de activar el WhatsApp no se manda: al encenderlo
        # saldrían de golpe semanas de avisos viejos.
        pendientes = self.agenda_repo.find_pendientes_whatsapp(
            datetime.now(timezone.utc), desde=config.activado_en
        )
        logger.info("Envío de WhatsApp: %d recordatorios pendientes", len(pendientes))

        enviados = errores = 0
        for agenda in pendientes:
            if not agenda.whatsapp_telefono or not normalizar_telefono(agenda.whatsapp_telefono):
                agenda.mensaje_error = "Sin número de teléfono destino"
                errores += 1
                self._registrar(config, agenda, codigo="sin número")
                self.db.commit()
                continue

            if proveedor.PAUSA_SEGUNDOS and enviados + errores:
                time.sleep(proveedor.PAUSA_SEGUNDOS)
            try:
                mensaje_id = cliente.enviar(self._recordatorio(agenda))
                agenda.enviado = True
                agenda.fecha_envio = datetime.now(timezone.utc)
                agenda.whatsapp_mensaje_id = mensaje_id
                agenda.mensaje_error = None
                enviados += 1
                self._registrar(config, agenda)
            except ErrorMeta as e:
                logger.warning("Error de %s enviando agenda %s: %s", proveedor.NOMBRE, agenda.id, e)
                agenda.mensaje_error = str(e)
                errores += 1
                self._registrar(config, agenda, codigo=e.codigo)
            except Exception as e:
                logger.exception("Fallo inesperado enviando WhatsApp para agenda %s", agenda.id)
                agenda.mensaje_error = str(e)
                errores += 1
                self._registrar(config, agenda, codigo="interno")
            # Uno por uno: la respuesta puede llegar en segundos y el webhook la busca
            # por el id recién guardado; y si la corrida se corta a la mitad, lo que ya
            # salió no se vuelve a enviar.
            self.db.commit()

        return {
            "exito": True,
            "mensaje": f"{enviados} enviados, {errores} con error",
            "procesados": len(pendientes),
            "enviados": enviados,
            "errores": errores,
        }

    def _recordatorio(self, agenda: EstadoDiarioAgenda) -> Recordatorio:
        movimiento = agenda.estado_diario
        return Recordatorio(
            telefono=agenda.whatsapp_telefono,
            rol=str(movimiento.rol or ""),
            detalle=str(agenda.detalle or ""),
            movimiento_id=movimiento.id,
            texto=self._texto_recordatorio(agenda, movimiento),
        )

    def _registrar(self, config, agenda: EstadoDiarioAgenda, codigo: Optional[str] = None) -> None:
        """Deja el mensaje en `whatsapp_log`, que es lo que muestra la pantalla de
        WhatsApp. Sin `codigo`, salió; con él, falló con `agenda.mensaje_error`.

        El try cubre armar los datos: a esta altura el mensaje ya salió, y una
        excepción acá lo daría por fallido y se enviaría dos veces."""
        try:
            movimiento = agenda.estado_diario
            usuario = getattr(agenda, "usuario_registro", None)
            datos = dict(
                proveedor=config.proveedor or "meta",
                cliente_id=self.cliente_id,
                agenda_id=agenda.id,
                numero=agenda.whatsapp_telefono,
                contacto=usuario.nombre_completo if usuario else None,
                rol=movimiento.rol if movimiento else None,
                # Con plantilla, el texto exacto lo tiene el proveedor: acá va lo
                # mismo que en modo texto, que son los datos que sí conocemos.
                texto=self._texto_recordatorio(agenda, movimiento) if movimiento else agenda.detalle,
            )
            if codigo is None:
                whatsapp_log_service.registrar_envio(
                    mensaje_id=agenda.whatsapp_mensaje_id, **datos
                )
            else:
                whatsapp_log_service.registrar_error_envio(
                    codigo=codigo, motivo=agenda.mensaje_error or "", **datos
                )
        except Exception:
            logger.exception("No se pudo registrar el WhatsApp de la agenda %s", agenda.id)

    @staticmethod
    def _texto_recordatorio(agenda: EstadoDiarioAgenda, movimiento) -> str:
        # Los datos de la plantilla y el número de movimiento, en texto libre.
        return (
            "Recordatorio de Estado Diario\n"
            f"Rol: {limpiar_variable(str(movimiento.rol or ''))}\n"
            f"Detalle: {limpiar_variable(str(agenda.detalle or ''))}\n"
            f"Movimiento N°: {movimiento.id}"
        )
