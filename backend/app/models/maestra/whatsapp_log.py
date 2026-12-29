from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import BaseMaestra


class WhatsappLog(BaseMaestra):
    """Un mensaje de WhatsApp: el que salió, el que llegó o el que falló.

    Es lo que dibuja la pantalla "WhatsApp" (la conversación, el gráfico y los
    filtros), igual para Meta y para Twilio.

    **Vive en la base principal** aunque tenga texto de los recordatorios: el
    número emisor es uno solo para todos los estudios, la consola necesita verlos
    juntos y un mensaje entrante puede no ser de ningún estudio reconocible. El
    aislamiento lo pone la consulta: la API de los estudios filtra SIEMPRE por el
    `cliente_id` del token (ver `app/api/v1/endpoints/whatsapp.py`).

    No confundir con `whatsapp_mensaje` (`WhatsappEnvio`), que es el índice con
    que el webhook ubica al cliente: ése es parte del circuito, esto es solo el
    registro. Si esta tabla falla, los mensajes se envían y se procesan igual.
    """

    __tablename__ = "whatsapp_log"

    # Qué le pasó al mensaje. Es lo que se cuenta en el gráfico.
    TIPO_ENVIADO = "enviado"
    TIPO_RECIBIDO = "recibido"
    TIPO_ERRONEO = "erroneo"

    # Hasta dónde llegó un mensaje nuestro (los tics). Nulo en los recibidos.
    ESTADO_ENVIADO = "enviado"
    ESTADO_ENTREGADO = "entregado"
    ESTADO_LEIDO = "leido"
    ESTADO_FALLIDO = "fallido"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    fecha_hora: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
        index=True,
    )

    # 'meta' o 'twilio'.
    proveedor: Mapped[str] = mapped_column(String(10), nullable=False)
    tipo: Mapped[str] = mapped_column(String(10), nullable=False)

    # Nulo: llegó un mensaje que no se puede atribuir a un estudio con certeza.
    # Esas filas solo las ve la consola de administración.
    cliente_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("cliente.cliente_id"), index=True
    )

    # El número de la PERSONA (nunca el emisor), solo dígitos y con código de
    # país. Vacío si el recordatorio no tenía un número utilizable.
    numero: Mapped[str] = mapped_column(String(30), nullable=False, default="", index=True)
    contacto: Mapped[Optional[str]] = mapped_column(String(255))
    # Rol de la causa del recordatorio.
    rol: Mapped[Optional[str]] = mapped_column(String(100))
    texto: Mapped[Optional[str]] = mapped_column(Text)

    # Id del mensaje en el proveedor ("wamid..." o "SM..."). Único: el proveedor
    # reintenta los callbacks y así un mensaje recibido no se repite. Nulo cuando
    # el proveedor rechazó el envío (nunca llegó a tener id).
    mensaje_id: Mapped[Optional[str]] = mapped_column(String(255), unique=True)
    # Id del mensaje al que contesta (el botón tocado): es lo que se cita.
    responde_a: Mapped[Optional[str]] = mapped_column(String(255))

    # Id de `estado_diario_agenda` en la base del cliente. No es FK: es otra base.
    agenda_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)

    estado: Mapped[Optional[str]] = mapped_column(String(15))
    error_codigo: Mapped[Optional[str]] = mapped_column(String(20))
    error_motivo: Mapped[Optional[str]] = mapped_column(Text)

    # El cron reintenta cada 5 minutos lo que falla: en vez de una fila por
    # intento (288 al día por recordatorio) se cuenta acá.
    intentos: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # Último intento o último aviso de entrega.
    fecha_actualizacion: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
