"""Los proveedores que entregan los WhatsApp: Meta (Cloud API), Twilio y Whapi.

Los tres se usan igual: `falta(config)` dice qué queda por configurar, `probar()`
comprueba las credenciales sin enviar nada y `enviar(recordatorio)` manda el mensaje y
devuelve su id. El que envía (`whatsapp_service.py`) no sabe cuál le tocó, y agregar
otro es una clase más en `PROVEEDORES`.

Las credenciales son siempre las del estudio: cada uno tiene su propia cuenta.
"""

import json
import re
from dataclasses import dataclass
from typing import Optional

import requests

from app.core.config import settings
from app.core.crypto import descifrar

GRAPH_URL = "https://graph.facebook.com"
VERSION_API_POR_DEFECTO = "v21.0"
TIMEOUT_SEGUNDOS = 20

RUTA_WEBHOOK = "/api/v1/whatsapp/webhook"


def url_webhook(proveedor: str, clave: str) -> str:
    """La URL pública de un estudio para ese proveedor. La clave lo identifica."""
    return f"{settings.PUBLIC_BASE_URL.rstrip('/')}{RUTA_WEBHOOK}/{proveedor}/{clave}"


@dataclass(frozen=True)
class Recordatorio:
    """Lo que hay que decir, sin formato de ningún proveedor."""

    telefono: str
    rol: str
    detalle: str
    movimiento_id: int
    # Lo mismo, en texto corrido, para cuando no hay plantilla.
    texto: str

    @property
    def variables(self) -> list[str]:
        """Las variables del cuerpo de la plantilla: rol y detalle."""
        return [limpiar_variable(self.rol), limpiar_variable(self.detalle)]


def es_modo_texto(config) -> bool:
    return (config.modo_envio or "plantilla") == "texto"


class ErrorMeta(Exception):
    """El proveedor (cualquiera, el nombre es histórico) rechazó la llamada o no hubo
    forma de hacerla. El mensaje va en español y se guarda tal cual en `mensaje_error` del recordatorio.

    `codigo` es el del proveedor (131037, 63016...) o uno nuestro cuando no hubo
    respuesta: con él se agrupan los reintentos y se filtra en la pantalla."""

    def __init__(self, mensaje: str, codigo: Optional[object] = None) -> None:
        super().__init__(mensaje)
        self.codigo = str(codigo) if codigo else "otro"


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
    """WhatsApp Cloud API de Meta."""

    NOMBRE = "Meta"
    # Segundos entre un mensaje y el siguiente.
    PAUSA_SEGUNDOS = 0.0

    @staticmethod
    def falta(config) -> Optional[str]:
        """Qué queda por configurar para poder enviar, o None si está completo."""
        if not config.meta_token_cifrado or not config.meta_phone_number_id:
            return "Falta configurar el token y el Phone Number ID de Meta"
        if not es_modo_texto(config) and not config.plantilla_nombre:
            return "Falta el nombre de la plantilla aprobada"
        return None

    def __init__(self, config) -> None:
        self._config = config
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

    def enviar(self, r: Recordatorio) -> str:
        if es_modo_texto(self._config):
            return self.enviar_texto(telefono=r.telefono, texto=r.texto)
        return self.enviar_plantilla(
            telefono=r.telefono,
            nombre=self._config.plantilla_nombre.strip(),
            idioma=(self._config.plantilla_idioma or "es").strip(),
            variables=r.variables,
            payloads_botones=[
                p.strip() for p in (self._config.plantilla_botones or "").split(",") if p.strip()
            ],
        )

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


def _canal_twilio(numero: str) -> str:
    """"+56 9 1111 1111" o "whatsapp:+569..." → "whatsapp:+56911111111"."""
    digitos = normalizar_telefono((numero or "").replace("whatsapp:", ""))
    return f"whatsapp:+{digitos}"


class TwilioWhatsappClient:
    """API REST de Twilio (sin el SDK)."""

    NOMBRE = "Twilio"
    PAUSA_SEGUNDOS = 0.0

    @staticmethod
    def falta(config) -> Optional[str]:
        if not config.twilio_account_sid or not config.twilio_auth_token_cifrado:
            return "Falta el Account SID o el Auth Token de Twilio"
        if not config.twilio_numero_whatsapp:
            return "Falta el número de WhatsApp emisor de Twilio"
        if not es_modo_texto(config) and not config.plantilla_content_sid:
            return "Falta el Content SID de la plantilla de Twilio"
        return None

    def __init__(self, config) -> None:
        self._config = config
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

    def _aviso_de_entrega(self) -> dict:
        """Meta avisa la entrega sola; Twilio, solo si se le pide en cada envío. Y
        casi todos sus errores llegan así, después de haber aceptado el mensaje.

        Sin una URL pública https no se manda: Twilio rechazaría el envío entero."""
        clave = self._config.webhook_clave
        if not clave or not settings.PUBLIC_BASE_URL.startswith("https://"):
            return {}
        return {"StatusCallback": url_webhook("twilio", clave)}

    def enviar(self, r: Recordatorio) -> str:
        if es_modo_texto(self._config):
            return self.enviar_texto(telefono=r.telefono, texto=r.texto)
        return self.enviar_plantilla(
            telefono=r.telefono,
            content_sid=self._config.plantilla_content_sid.strip(),
            # Solo Twilio lleva el id: su plantilla usa {{3}} como id del botón.
            variables=[*r.variables, str(r.movimiento_id)],
        )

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
        return self._enviar(telefono, {
            "ContentSid": content_sid,
            "ContentVariables": json.dumps({str(i + 1): v for i, v in enumerate(variables)}),
        })


def limpiar_variable(texto: str) -> str:
    """Meta no admite saltos de línea, tabulaciones ni más de 4 espacios seguidos en
    una variable de plantilla, y rechaza una variable vacía."""
    limpio = re.sub(r"\s+", " ", texto or "").strip()
    return limpio or "-"


# ── Whapi ─────────────────────────────────────────────────────────────────

WHAPI_URL = "https://gate.whapi.cloud"
# Whapi no firma sus callbacks, pero deja agregarles cabeceras: esta lleva el secreto
# del estudio y es lo que los autentica.
CABECERA_WHAPI = "X-Webhook-Secreto"

# (id, texto). El webhook decide por el texto, igual que con los otros proveedores.
# Whapi admite hasta 3 botones de respuesta y 25 caracteres en cada uno.
BOTONES_WHAPI = (
    ("resuelto", "Resuelto"),
    ("5", "Recordar en 5 min"),
    ("15", "Recordar en 15 min"),
)

_ESTADOS_CANAL_WHAPI = {
    "QR": "el número no está vinculado. Escanee el código QR en el panel de Whapi",
    "NOT_INIT": "el canal está apagado. Espere un minuto y pruebe de nuevo",
    "INIT": "el canal está iniciando. Espere un minuto y pruebe de nuevo",
    "LAUNCH": "el canal está iniciando. Espere un minuto y pruebe de nuevo",
    "SYNC_ERROR": "el canal no pudo sincronizarse. Revíselo en el panel de Whapi",
    "ERROR": "el canal tiene un error. Revíselo en el panel de Whapi",
}

_ERRORES_WHAPI = {
    401: "El token no es válido o el número ya no está vinculado; revise el canal en Whapi",
    402: "Se alcanzó el límite del plan de prueba de Whapi",
    429: "Whapi está limitando los envíos por ir demasiado rápido",
}


class WhapiWhatsappClient:
    """Whapi.Cloud: un número de WhatsApp vinculado como dispositivo (tipo WhatsApp Web).

    No es la API oficial: no hay plantillas que aprobar, y los botones dependen de que
    WhatsApp los siga aceptando desde un dispositivo vinculado.
    """

    NOMBRE = "Whapi"
    # WhatsApp restringe los números que envían en ráfaga.
    PAUSA_SEGUNDOS = 2.0

    @staticmethod
    def falta(config) -> Optional[str]:
        return None if config.whapi_token_cifrado else "Falta el token del canal de Whapi"

    def __init__(self, config) -> None:
        motivo = self.falta(config)
        if motivo:
            raise ErrorMeta(motivo)
        self._config = config
        self._token = descifrar(config.whapi_token_cifrado)

    def _llamar(self, metodo: str, ruta: str, **kwargs) -> dict:
        try:
            respuesta = requests.request(
                metodo,
                f"{WHAPI_URL}{ruta}",
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=TIMEOUT_SEGUNDOS,
                **kwargs,
            )
        except requests.RequestException as e:
            raise ErrorMeta(f"No se pudo contactar a Whapi: {e}", "sin conexión") from e
        try:
            datos = respuesta.json()
        except ValueError:
            datos = {}
        datos = datos if isinstance(datos, dict) else {}
        if respuesta.status_code >= 400:
            error = datos.get("error")
            error = error if isinstance(error, dict) else {}
            codigo = error.get("code") or respuesta.status_code
            partes = [
                _ERRORES_WHAPI.get(respuesta.status_code),
                error.get("message") or f"HTTP {respuesta.status_code}",
                error.get("details"),
                f"código {codigo}",
            ]
            raise ErrorMeta("Error de Whapi: " + " · ".join(str(p) for p in partes if p), codigo)
        return datos

    def probar(self) -> str:
        """Lee el estado del canal (no envía nada). Falla si no hay un número vinculado."""
        datos = self._llamar("GET", "/health")
        estado = str((datos.get("status") or {}).get("text") or "").upper()
        if estado != "AUTH":
            motivo = _ESTADOS_CANAL_WHAPI.get(estado, f"el canal está en estado {estado or 'desconocido'}")
            raise ErrorMeta(f"El token es válido, pero {motivo}.", estado)
        usuario = datos.get("user") or {}
        numero = usuario.get("phone") or str(usuario.get("id") or "").split("@")[0]
        texto = f"Número vinculado: +{numero.lstrip('+')}" if numero else "Número vinculado"
        nombre = usuario.get("name") or usuario.get("pushname")
        return f"{texto} ({nombre})" if nombre else texto

    def enviar(self, r: Recordatorio) -> str:
        if es_modo_texto(self._config):
            return self._enviar("/messages/text", r.telefono, {"body": r.texto})
        return self._enviar("/messages/interactive", r.telefono, {
            "type": "button",
            "body": {"text": r.texto},
            "action": {"buttons": [
                {"type": "quick_reply", "id": id_, "title": titulo} for id_, titulo in BOTONES_WHAPI
            ]},
        })

    def _enviar(self, ruta: str, telefono: str, campos: dict) -> str:
        datos = self._llamar("POST", ruta, json={"to": normalizar_telefono(telefono), **campos})
        mensaje_id = (datos.get("message") or {}).get("id") or ""
        if not mensaje_id:
            raise ErrorMeta("Whapi aceptó el mensaje pero no devolvió su id")
        return mensaje_id

    def configurar_webhook(self, url: str, secreto: str) -> None:
        """Registra nuestra URL en el canal, sin tocar nada más.

        El PATCH de Whapi REEMPLAZA la lista de webhooks y devuelve a su valor por
        defecto los ajustes que no se manden: por eso se lee todo primero y se vuelve a
        mandar entero.
        """
        ajustes = {k: v for k, v in self._llamar("GET", "/settings").items() if v is not None}
        otros = [
            w for w in ajustes.get("webhooks") or []
            # Los nuestros anteriores salen: con dos, cada respuesta llegaría dos veces.
            if isinstance(w, dict) and f"{RUTA_WEBHOOK}/whapi/" not in str(w.get("url") or "")
        ]
        ajustes["webhooks"] = [*otros, {
            "url": url,
            "mode": "body",
            "events": [
                {"type": "messages", "method": "post"},
                {"type": "statuses", "method": "post"},
            ],
            "headers": {CABECERA_WHAPI: secreto},
        }]
        self._llamar("PATCH", "/settings", json=ajustes)


PROVEEDORES = {
    "meta": MetaWhatsappClient,
    "twilio": TwilioWhatsappClient,
    "whapi": WhapiWhatsappClient,
}


def proveedor_de(config):
    """La clase del proveedor elegido por el estudio."""
    return PROVEEDORES[config.proveedor or "meta"]
