from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import String, Boolean, DateTime, Text, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import BaseMaestra


class ConfiguracionWhatsapp(BaseMaestra):
    """La cuenta de WhatsApp con que CADA estudio envía sus recordatorios.

    Vive en la base principal porque el webhook, que llega sin sesión, la busca antes
    de saber a qué base de cliente ir (ver `webhook_clave`)."""

    __tablename__ = "configuracion_whatsapp"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    # De qué estudio es. La fila con NULL es la antigua cuenta de la plataforma: ya no
    # envía nada ni se puede editar, y solo sirve para validar las respuestas a los
    # mensajes que salieron con ella (`/estado-diario/request-wa` y `request-tw`).
    cliente_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("cliente.cliente_id"), unique=True, index=True
    )

    activo: Mapped[bool] = mapped_column(Boolean, default=False)
    # Cuándo se activó por última vez: lo que venció antes no se envía.
    activado_en: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    # Identifica al estudio en la URL de su webhook
    # (`/api/v1/whatsapp/webhook/{proveedor}/{webhook_clave}`). Aleatoria: con el guid
    # bastaría conocer la casilla de ingesta del estudio para armar la URL.
    webhook_clave: Mapped[Optional[str]] = mapped_column(String(64), unique=True, index=True)

    # Quién entrega los mensajes: 'meta' (Cloud API), 'twilio' o 'whapi'. Cada uno
    # tiene sus credenciales abajo; se pueden dejar varias cargadas y alternar.
    proveedor: Mapped[str] = mapped_column(String(10), default="meta", server_default="meta")

    # ── Whapi ──
    # Token del canal. Cifrado.
    whapi_token_cifrado: Mapped[Optional[str]] = mapped_column(Text)
    # Lo que Whapi tiene que mandar en una cabecera de cada callback, porque no los
    # firma. Lo genera el sistema y lo registra en el canal. Cifrado.
    webhook_secreto_cifrado: Mapped[Optional[str]] = mapped_column(Text)

    # ── Twilio ──
    twilio_account_sid: Mapped[Optional[str]] = mapped_column(String(64))
    # Auth Token de la cuenta. Cifrado.
    twilio_auth_token_cifrado: Mapped[Optional[str]] = mapped_column(Text)
    # Número emisor, con o sin el prefijo: "+14155238886" o "whatsapp:+14155238886".
    twilio_numero_whatsapp: Mapped[Optional[str]] = mapped_column(String(40))
    # Content SID (HX...) de la plantilla aprobada; solo para el modo plantilla.
    plantilla_content_sid: Mapped[Optional[str]] = mapped_column(String(64))

    # ── WhatsApp Cloud API de Meta ──
    # Token de acceso (de usuario del sistema, permanente). Cifrado.
    meta_token_cifrado: Mapped[Optional[str]] = mapped_column(Text)
    # Id del número emisor en Meta (NO es el número de teléfono).
    meta_phone_number_id: Mapped[Optional[str]] = mapped_column(String(40))
    # Texto que se define en el panel de Meta al suscribir el webhook; Meta lo
    # devuelve en el GET de verificación. Cifrado como el resto de los secretos.
    meta_verify_token_cifrado: Mapped[Optional[str]] = mapped_column(Text)
    # App Secret de la app de Meta: con él se valida X-Hub-Signature-256 de cada
    # callback. Opcional (ver `validar_firma_webhook`). Cifrado.
    meta_app_secret_cifrado: Mapped[Optional[str]] = mapped_column(Text)
    meta_version_api: Mapped[Optional[str]] = mapped_column(String(10), default="v21.0")

    # Cómo se envía el recordatorio: 'plantilla' (aprobada en Meta, con botones) o
    # 'texto' (mensaje de texto libre, para cuando las plantillas aún no están
    # habilitadas). Meta solo entrega texto libre dentro de las 24 h posteriores
    # al último mensaje del destinatario, y no admite botones de respuesta rápida.
    modo_envio: Mapped[str] = mapped_column(String(10), default="plantilla", server_default="plantilla")

    # Plantilla aprobada en Meta (requerida para mensajes que inicia la empresa).
    # Se envía por nombre e idioma, con 2 variables en el cuerpo: rol y detalle.
    plantilla_nombre: Mapped[Optional[str]] = mapped_column(String(100))
    plantilla_idioma: Mapped[Optional[str]] = mapped_column(String(10), default="es")
    # Payload de cada botón de respuesta rápida de la plantilla, en orden y separados
    # por coma: Meta los fija al ENVIAR, no en la plantilla. El botón "Resuelto" se
    # reconoce por su texto; cualquier otro posterga lo que diga su texto
    # ("Recordar en 5 min") y, si no dice una duración, esta cantidad de minutos
    # (p. ej. "0,60,1440"). Vacío = no se manda payload; los botones igual funcionan.
    plantilla_botones: Mapped[Optional[str]] = mapped_column(String(100))

    # Validar la cabecera X-Hub-Signature-256 de los callbacks. El webhook es
    # público y sin esto cualquiera que conozca la URL y un id de mensaje puede
    # marcar movimientos como resueltos. Solo tiene efecto si hay App Secret.
    validar_firma_webhook: Mapped[bool] = mapped_column(Boolean, default=True)

    fecha_modificacion: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
