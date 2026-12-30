from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import String, Integer, DateTime, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import BaseMaestra


class WhatsappEnvio(BaseMaestra):
    """De qué cliente es cada mensaje que salió por la ANTIGUA cuenta de la plataforma.

    **Ya no se escribe.** Hoy cada estudio envía con su cuenta y su webhook lo
    identifica (`ConfiguracionWhatsapp.webhook_clave`). Cuando había un solo número para
    todos, el callback no decía de quién era y esta tabla lo respondía a partir del id
    del mensaje.

    Se conserva para las respuestas a esos mensajes, que siguen llegando a las URL
    antiguas, y es también su límite: por ahí solo se puede tocar lo que está acá, nunca
    un mensaje enviado con la cuenta de un estudio.
    """

    __tablename__ = "whatsapp_mensaje"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    # El id que Meta devuelve al enviar ("wamid...") y manda de vuelta como
    # `context.id` cuando la persona toca un botón.
    #
    # Indexada pero NO única, a propósito: las filas se insertan todas juntas y se
    # confirman en un solo commit al final del envío, así que un UNIQUE
    # convertiría un id repetido en la pérdida del índice de TODO el lote. Se
    # resuelve leyendo la más reciente, igual que hace el repositorio del lado del
    # cliente.
    mensaje_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)

    cliente_id: Mapped[int] = mapped_column(
        ForeignKey("cliente.cliente_id"), nullable=False, index=True
    )

    # Para poder purgar lo viejo más adelante: un recordatorio contestado meses
    # después no existe, y estas filas solo crecen.
    fecha_envio: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

    # Id de la fila de `estado_diario_agenda` en la base del cliente. No es
    # ForeignKey: apunta a OTRA base de datos y PostgreSQL no puede validar esa
    # referencia (mismo caso que `ConfiguracionCorreo.usuario_destino_id`).
    # Es informativo, para poder rastrear un envío desde la base principal.
    agenda_id: Mapped[Optional[int]] = mapped_column(Integer)
