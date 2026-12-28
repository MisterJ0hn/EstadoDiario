from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import String, Boolean, DateTime, Text, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import BaseMaestra


class ConfiguracionWhatsapp(BaseMaestra):
    """Credenciales de la WhatsApp Cloud API de Meta para los recordatorios.
    Vive en la base principal: una fila global del sistema y, si hace falta,
    una por cliente (ver `cliente_id`)."""

    __tablename__ = "configuracion_whatsapp"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    # Configuración POR CLIENTE. NULL = fila global del sistema, que es la que
    # se usa cuando el cliente no tiene la suya: las credenciales del proveedor
    # (Meta, la cuenta SMTP de salida, el proyecto de Google Cloud) suelen
    # ser del SaaS y no del estudio, pero un cliente grande puede querer las
    # propias. OJO: en PostgreSQL el UNIQUE no agrupa los NULL, así que no
    # impide dos filas globales; el repositorio toma la de menor id.
    cliente_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("cliente.cliente_id"), unique=True, index=True
    )

    activo: Mapped[bool] = mapped_column(Boolean, default=False)

    # Quién entrega los mensajes: 'meta' (Cloud API) o 'twilio'. Cada uno tiene
    # sus propias credenciales abajo; se puede dejar ambas cargadas y alternar.
    proveedor: Mapped[str] = mapped_column(String(10), default="meta", server_default="meta")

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
