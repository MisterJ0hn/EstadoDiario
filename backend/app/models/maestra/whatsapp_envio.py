from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import String, Integer, DateTime, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import BaseMaestra


class WhatsappEnvio(BaseMaestra):
    """A qué cliente pertenece cada mensaje de WhatsApp que salió por la Cloud API de Meta.

    Existe por el webhook `/api/v1/estado-diario/request-wa`, que es público:
    quien llama es Meta y no trae un JWT, así que no hay de dónde sacar el
    tenant. El recordatorio vive en `estado_diario_agenda.whatsapp_mensaje_id` de
    la base de UN cliente, y sin saber cuál no se puede ni empezar a buscarlo.

    Es una tabla NUEVA (`whatsapp_mensaje`) y no la antigua `whatsapp_envio`: esa
    guardaba SIDs de Twilio en una columna NOT NULL de 64 caracteres, y un id de
    Meta ni siquiera cabe. La antigua queda sin usar.

    Con un solo número de WhatsApp para todos los estudios (la fila global de
    `configuracion_whatsapp`), el callback tampoco ayuda: trae el número del
    SaaS y el teléfono del abogado. Lo único que identifica el mensaje es su id,
    y por eso se anota acá al enviarlo.

    Vive en la base principal justamente porque la pregunta que responde es
    "¿en qué base está esto?": guardarla en la base del cliente sería el mismo
    problema de nuevo.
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
