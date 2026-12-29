"""Envío de recordatorios por WhatsApp con la Cloud API de Meta (plantilla aprobada).

La otra mitad del circuito es el webhook `/request-wa`, que recibe la respuesta
del botón de estos mensajes: lo orquesta `whatsapp_webhook_service.py` y la lógica
sobre la base del cliente vive en `estado_diario_service.webhook_whatsapp`.

Lo que este módulo le aporta al webhook son tres cosas: `token_de_verificacion_valido`
(el GET con que Meta comprueba la URL), `validar_firma_meta`, que autentica cada
callback, y la fila de `WhatsappEnvio` que se escribe al enviar y es lo que después
permite saber de qué cliente era el mensaje.
"""

import base64
import hashlib
import hmac
import logging
import re
from datetime import datetime, timezone
from typing import Optional

import requests
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.crypto import descifrar
from app.models.estado_diario_agenda import EstadoDiarioAgenda
from app.models.maestra.whatsapp_envio import WhatsappEnvio
from app.repositories.configuracion_whatsapp_repository import ConfiguracionWhatsappRepository
from app.repositories.estado_diario_agenda_repository import EstadoDiarioAgendaRepository
from app.services import whatsapp_log_service

logger = logging.getLogger(__name__)

GRAPH_URL = "https://graph.facebook.com"
VERSION_API_POR_DEFECTO = "v21.0"
TIMEOUT_SEGUNDOS = 20


class ErrorMeta(Exception):
    """Meta rechazó la llamada o no hubo forma de hacerla. El mensaje va en español
    y se guarda tal cual en `mensaje_error` del recordatorio.

    `codigo` es el del proveedor (131037, 63016...) o uno nuestro cuando no hubo
    respuesta: con él se agrupan los reintentos y se filtra en la pantalla."""

    def __init__(self, mensaje: str, codigo: Optional[object] = None) -> None:
        super().__init__(mensaje)
        self.codigo = str(codigo) if codigo else "otro"


# ── Verificación y firma del webhook ──────────────────────────────────────


def token_de_verificacion_valido(db_maestra: Session, token: Optional[str]) -> bool:
    """¿El `hub.verify_token` del GET de verificación es el que se configuró?

    Es lo que Meta manda al suscribir la URL del webhook en su panel; la
    comparación es de tiempo constante porque la URL es pública."""
    config = ConfiguracionWhatsappRepository(db_maestra).get_or_create(None)
    if not config.meta_verify_token_cifrado or not token:
        return False
    esperado = descifrar(config.meta_verify_token_cifrado)
    return hmac.compare_digest(esperado.encode(), token.encode())


def validar_firma_meta(
    db_maestra: Session, cuerpo: bytes, firma: Optional[str]
) -> Optional[str]:
    """Verifica la cabecera X-Hub-Signature-256 de un callback de Meta.

    Devuelve None si el request es legítimo y, si no, el motivo del rechazo.

    Meta firma el cuerpo EXACTO (bytes, sin reparsear) con HMAC-SHA256 y el App
    Secret de la app. Si la validación está apagada, o no hay App Secret
    guardado, no se valida y se deja constancia en el log: sin el secreto no hay
    contra qué comparar, y rechazar todo dejaría el webhook mudo.

    Es una función de módulo porque solo necesita la base PRINCIPAL: el webhook la
    llama antes de saber de qué cliente es el callback.
    """
    config = ConfiguracionWhatsappRepository(db_maestra).get_or_create(None)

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
    db_maestra: Session, urls: list[str], params: dict, firma: Optional[str]
) -> Optional[str]:
    """Verifica la cabecera X-Twilio-Signature del webhook `/request-tw`.

    Devuelve None si el request es legítimo (o si la validación está apagada) y,
    si no, el motivo del rechazo.

    Twilio firma con HMAC-SHA1 y el Auth Token: URL exacta que tiene configurada
    en su consola + cada parámetro del POST (nombre y valor, ordenados por
    nombre). Detrás del proxy el backend ve otra URL que la pública, por eso se
    prueban varias candidatas (ver el endpoint).
    """
    config = ConfiguracionWhatsappRepository(db_maestra).get_or_create(None)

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


# ── Cliente de la Cloud API ───────────────────────────────────────────────


def normalizar_telefono(numero: str) -> str:
    """Solo dígitos, con código de país y sin '+' (el formato que Meta espera en
    `to`): "+56 9 1111 1111" → "56911111111"."""
    return re.sub(r"\D", "", numero or "")


def _error_de_meta(respuesta: requests.Response) -> ErrorMeta:
    try:
        error = (respuesta.json() or {}).get("error") or {}
    except ValueError:
        error = {}
    detalle = (error.get("error_data") or {}).get("details")
    partes = [error.get("message") or f"HTTP {respuesta.status_code}"]
    if detalle and detalle not in partes[0]:
        partes.append(detalle)
    if error.get("code") is not None:
        partes.append(f"código {error['code']}")
    return ErrorMeta(
        "Error de WhatsApp (Meta): " + " · ".join(partes),
        error.get("code") or f"HTTP {respuesta.status_code}",
    )


class MetaWhatsappClient:
    """Las dos llamadas que usa el sistema: enviar una plantilla y probar el token."""

    def __init__(self, config) -> None:
        if not config.meta_token_cifrado or not config.meta_phone_number_id:
            raise ErrorMeta("Falta el token de acceso o el Phone Number ID de Meta")
        self.phone_number_id = config.meta_phone_number_id.strip()
        self._token = descifrar(config.meta_token_cifrado)
        self._version = (config.meta_version_api or VERSION_API_POR_DEFECTO).strip()

    def _llamar(self, metodo: str, ruta: str, **kwargs) -> dict:
        try:
            respuesta = requests.request(
                metodo,
                f"{GRAPH_URL}/{self._version}/{ruta}",
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=TIMEOUT_SEGUNDOS,
                **kwargs,
            )
        except requests.RequestException as e:
            raise ErrorMeta(f"No se pudo contactar a Meta: {e}", "sin conexión") from e
        if respuesta.status_code >= 400:
            raise _error_de_meta(respuesta)
        try:
            return respuesta.json()
        except ValueError as e:
            raise ErrorMeta("Meta respondió algo que no es JSON") from e

    def probar(self) -> str:
        """Lee el número emisor (no envía nada). Devuelve cómo se ve en Meta."""
        datos = self._llamar(
            "GET", self.phone_number_id,
            params={"fields": "display_phone_number,verified_name,quality_rating,name_status,status"},
        )
        numero = datos.get("display_phone_number") or self.phone_number_id
        nombre = datos.get("verified_name")
        texto = f"{numero} ({nombre})" if nombre else str(numero)
        # Un número puede estar CONECTADO y aun así no poder enviar: sin el nombre
        # para mostrar aprobado Meta rechaza todo con el error 131037.
        estado_nombre = datos.get("name_status")
        if estado_nombre:
            texto += f" · estado del nombre: {estado_nombre}"
        if datos.get("status"):
            texto += f" · conexión: {datos['status']}"
        return texto

    def enviar_texto(self, *, telefono: str, texto: str) -> str:
        """Envía un mensaje de texto libre y devuelve el id del mensaje (`wamid...`).

        Meta solo lo entrega si el destinatario escribió al número en las últimas
        24 h; fuera de esa ventana rechaza el envío y hace falta una plantilla."""
        cuerpo = {
            "messaging_product": "whatsapp",
            "to": normalizar_telefono(telefono),
            "type": "text",
            "text": {"body": texto, "preview_url": False},
        }
        datos = self._llamar("POST", f"{self.phone_number_id}/messages", json=cuerpo)
        mensajes = datos.get("messages") or []
        mensaje_id = (mensajes[0].get("id") if mensajes else None) or ""
        if not mensaje_id:
            raise ErrorMeta("Meta aceptó el mensaje pero no devolvió su id")
        return mensaje_id

    def enviar_plantilla(
        self,
        *,
        telefono: str,
        nombre: str,
        idioma: str,
        variables: list[str],
        payloads_botones: list[str],
    ) -> str:
        """Envía la plantilla y devuelve el id del mensaje (`wamid...`)."""
        componentes: list[dict] = []
        if variables:
            componentes.append({
                "type": "body",
                "parameters": [{"type": "text", "text": v} for v in variables],
            })
        # En Meta el payload de un botón de respuesta rápida se fija al enviar.
        for indice, payload in enumerate(payloads_botones):
            componentes.append({
                "type": "button", "sub_type": "quick_reply", "index": str(indice),
                "parameters": [{"type": "payload", "payload": payload}],
            })
        cuerpo = {
            "messaging_product": "whatsapp",
            "to": normalizar_telefono(telefono),
            "type": "template",
            "template": {
                "name": nombre,
                "language": {"code": idioma},
                "components": componentes,
            },
        }
        datos = self._llamar("POST", f"{self.phone_number_id}/messages", json=cuerpo)
        mensajes = datos.get("messages") or []
        mensaje_id = (mensajes[0].get("id") if mensajes else None) or ""
        if not mensaje_id:
            raise ErrorMeta("Meta aceptó el mensaje pero no devolvió su id")
        return mensaje_id


TWILIO_URL = "https://api.twilio.com/2010-04-01"
RUTA_WEBHOOK_TWILIO = "/api/v1/estado-diario/request-tw"


def _canal_twilio(numero: str) -> str:
    """"+56 9 1111 1111" o "whatsapp:+569..." → "whatsapp:+56911111111"."""
    digitos = normalizar_telefono((numero or "").replace("whatsapp:", ""))
    return f"whatsapp:+{digitos}"


class TwilioWhatsappClient:
    """Lo mismo que `MetaWhatsappClient`, por la API REST de Twilio (sin el SDK)."""

    def __init__(self, config) -> None:
        if not config.twilio_account_sid or not config.twilio_auth_token_cifrado:
            raise ErrorMeta("Falta el Account SID o el Auth Token de Twilio")
        if not config.twilio_numero_whatsapp:
            raise ErrorMeta("Falta el número de WhatsApp emisor de Twilio")
        self._sid = config.twilio_account_sid.strip()
        self._token = descifrar(config.twilio_auth_token_cifrado)
        self.numero = _canal_twilio(config.twilio_numero_whatsapp)

    def _llamar(self, metodo: str, ruta: str, **kwargs) -> dict:
        try:
            respuesta = requests.request(
                metodo,
                f"{TWILIO_URL}/Accounts/{self._sid}{ruta}",
                auth=(self._sid, self._token),
                timeout=TIMEOUT_SEGUNDOS,
                **kwargs,
            )
        except requests.RequestException as e:
            raise ErrorMeta(f"No se pudo contactar a Twilio: {e}", "sin conexión") from e
        try:
            datos = respuesta.json()
        except ValueError:
            datos = {}
        if respuesta.status_code >= 400:
            detalle = datos.get("message") or f"HTTP {respuesta.status_code}"
            codigo = f" · código {datos['code']}" if datos.get("code") else ""
            raise ErrorMeta(
                f"Error de Twilio: {detalle}{codigo}",
                datos.get("code") or f"HTTP {respuesta.status_code}",
            )
        return datos

    def probar(self) -> str:
        """Lee la cuenta (no envía nada)."""
        datos = self._llamar("GET", ".json")
        nombre = datos.get("friendly_name") or self._sid
        return f"Cuenta: {nombre} ({datos.get('status', 'sin estado')}). Emisor: {self.numero}"

    @staticmethod
    def _aviso_de_entrega() -> dict:
        """Meta avisa la entrega sola; Twilio, solo si se le pide en cada envío. Y
        casi todos sus errores llegan así, después de haber aceptado el mensaje.

        Sin una URL pública https no se manda: Twilio rechazaría el envío entero."""
        base = settings.PUBLIC_BASE_URL.rstrip("/")
        if not base.startswith("https://"):
            return {}
        return {"StatusCallback": f"{base}{RUTA_WEBHOOK_TWILIO}"}

    def _enviar(self, telefono: str, campos: dict) -> str:
        datos = self._llamar(
            "POST", "/Messages.json",
            data={
                "From": self.numero, "To": _canal_twilio(telefono),
                **self._aviso_de_entrega(), **campos,
            },
        )
        sid = datos.get("sid") or ""
        if not sid:
            raise ErrorMeta("Twilio aceptó el mensaje pero no devolvió su SID")
        return sid

    def enviar_texto(self, *, telefono: str, texto: str) -> str:
        """Texto libre: Twilio/WhatsApp lo entrega solo dentro de las 24 h
        posteriores al último mensaje del destinatario (o en el sandbox, tras
        unirse con el código)."""
        return self._enviar(telefono, {"Body": texto})

    def enviar_plantilla(self, *, telefono: str, content_sid: str, variables: list[str]) -> str:
        import json
        return self._enviar(telefono, {
            "ContentSid": content_sid,
            "ContentVariables": json.dumps({str(i + 1): v for i, v in enumerate(variables)}),
        })


def _limpiar_variable(texto: str) -> str:
    """Meta no admite saltos de línea, tabulaciones ni más de 4 espacios seguidos en
    una variable de plantilla, y rechaza una variable vacía."""
    limpio = re.sub(r"\s+", " ", texto or "").strip()
    return limpio or "-"


class WhatsappService:
    def __init__(self, db: Session, db_maestra: Session, cliente_id: int):
        # Base del cliente: los recordatorios y su estado de envío.
        self.db = db
        # Base principal: las credenciales de Meta y el índice de envíos.
        self.db_maestra = db_maestra
        # De qué cliente es la base tenant que se recibió. Hace falta para
        # anotar el envío en la base principal; el servicio no puede deducirlo
        # de `db` porque una sesión no sabe a qué cliente pertenece.
        self.cliente_id = cliente_id
        self.config_repo = ConfiguracionWhatsappRepository(db_maestra)
        self.agenda_repo = EstadoDiarioAgendaRepository(db)

    def enviar_pendientes(self) -> dict:
        config = self.config_repo.get_or_create(None)

        if not config.activo:
            return {"exito": False, "mensaje": "El envío de WhatsApp está desactivado", "procesados": 0}
        usa_twilio = (config.proveedor or "meta") == "twilio"
        modo_texto = (config.modo_envio or "plantilla") == "texto"

        if usa_twilio:
            if not modo_texto and not config.plantilla_content_sid:
                return {"exito": False, "mensaje": "Falta el Content SID de la plantilla de Twilio", "procesados": 0}
        else:
            if not config.meta_token_cifrado or not config.meta_phone_number_id:
                return {"exito": False, "mensaje": "Falta configurar el token y el Phone Number ID de Meta", "procesados": 0}
            if not modo_texto and not config.plantilla_nombre:
                return {"exito": False, "mensaje": "Falta el nombre de la plantilla aprobada", "procesados": 0}

        try:
            cliente_meta = TwilioWhatsappClient(config) if usa_twilio else MetaWhatsappClient(config)
        except ErrorMeta as e:
            return {"exito": False, "mensaje": str(e), "procesados": 0}

        idioma = (config.plantilla_idioma or "es").strip()
        payloads = [p.strip() for p in (config.plantilla_botones or "").split(",") if p.strip()]

        ahora = datetime.now(timezone.utc)
        pendientes = self.agenda_repo.find_pendientes_whatsapp(ahora)
        logger.info("Envío de WhatsApp: %d recordatorios pendientes", len(pendientes))

        enviados = errores = 0
        for agenda in pendientes:
            if not agenda.whatsapp_telefono or not normalizar_telefono(agenda.whatsapp_telefono):
                agenda.mensaje_error = "Sin número de teléfono destino"
                errores += 1
                self._registrar(config, agenda, codigo="sin número")
                continue

            try:
                movimiento = agenda.estado_diario
                if modo_texto:
                    mensaje_id = cliente_meta.enviar_texto(
                        telefono=agenda.whatsapp_telefono,
                        texto=self._texto_recordatorio(agenda, movimiento),
                    )
                elif usa_twilio:
                    mensaje_id = cliente_meta.enviar_plantilla(
                        telefono=agenda.whatsapp_telefono,
                        content_sid=config.plantilla_content_sid.strip(),
                        # Solo Twilio lleva el id: su plantilla usa {{3}} como
                        # id del botón.
                        variables=[*self._variables_plantilla(agenda, movimiento), str(movimiento.id)],
                    )
                else:
                    mensaje_id = cliente_meta.enviar_plantilla(
                        telefono=agenda.whatsapp_telefono,
                        nombre=config.plantilla_nombre.strip(),
                        idioma=idioma,
                        variables=self._variables_plantilla(agenda, movimiento),
                        payloads_botones=payloads,
                    )
                agenda.enviado = True
                agenda.fecha_envio = datetime.now(timezone.utc)
                agenda.whatsapp_mensaje_id = mensaje_id
                agenda.mensaje_error = None
                # En la base principal, para que el webhook público sepa después
                # en qué base buscar este mensaje. Ver `WhatsappEnvio`.
                self.db_maestra.add(WhatsappEnvio(
                    mensaje_id=mensaje_id,
                    cliente_id=self.cliente_id,
                    agenda_id=agenda.id,
                    fecha_envio=datetime.now(timezone.utc),
                ))
                enviados += 1
                self._registrar(config, agenda)
            except ErrorMeta as e:
                logger.warning("Error de Meta enviando agenda %s: %s", agenda.id, e)
                agenda.mensaje_error = str(e)
                errores += 1
                self._registrar(config, agenda, codigo=e.codigo)
            except Exception as e:
                logger.exception("Fallo inesperado enviando WhatsApp para agenda %s", agenda.id)
                agenda.mensaje_error = str(e)
                errores += 1
                self._registrar(config, agenda, codigo="interno")

        self.db.commit()

        # Segunda base, segundo commit. Si este falla los mensajes ya salieron y
        # quedaron bien guardados en la base del cliente: lo único que se pierde
        # es el atajo del webhook, que igual tiene su respaldo por recorrido. No
        # es motivo para reportar el envío como fallido.
        try:
            self.db_maestra.commit()
        except Exception:
            self.db_maestra.rollback()
            logger.exception(
                "No se pudo anotar en la base principal el índice de envíos de "
                "WhatsApp del cliente %s; el webhook tendrá que resolverlos "
                "recorriendo los clientes",
                self.cliente_id,
            )

        return {
            "exito": True,
            "mensaje": f"{enviados} enviados, {errores} con error",
            "procesados": len(pendientes),
            "enviados": enviados,
            "errores": errores,
        }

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
            f"Rol: {_limpiar_variable(str(movimiento.rol or ''))}\n"
            f"Detalle: {_limpiar_variable(str(agenda.detalle or ''))}\n"
            f"Movimiento N°: {movimiento.id}"
        )

    @staticmethod
    def _variables_plantilla(agenda: EstadoDiarioAgenda, movimiento) -> list[str]:
        # Las variables del cuerpo: rol / detalle. En Meta el payload de los
        # botones va aparte, al enviar (`ConfiguracionWhatsapp.plantilla_botones`).
        return [
            _limpiar_variable(str(movimiento.rol or "")),
            _limpiar_variable(str(agenda.detalle or "")),
        ]

