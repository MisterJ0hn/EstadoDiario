from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import String, DateTime, Boolean, Text, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import BaseTenant


class EstadoDiarioAgenda(BaseTenant):
    __tablename__ = "estado_diario_agenda"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    estado_diario_id: Mapped[int] = mapped_column(
        ForeignKey("estado_diario.id"), nullable=False, index=True
    )
    usuario_registro_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("usuario.id"), index=True
    )
    # Usuario propio del cliente de una integración (ver EstadoDiario.usuario_pendiente_externo).
    # En ese caso `usuario_registro_id` es la cuenta de integración.
    usuario_registro_externo: Mapped[Optional[str]] = mapped_column(String(100))
    detalle: Mapped[str] = mapped_column(Text, nullable=False)
    # Fecha del recordatorio: es la fecha del evento de todo el día en
    # Google Calendar. No confundir con fecha_hora_whatsapp, que es la
    # fecha/hora exacta de envío del WhatsApp (son propósitos distintos).
    fecha_hora: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fecha_hora_registro: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    # Nivel de urgencia del recordatorio (bajo/medio/alto), igual criterio que
    # EstadoDiario.nivel_pendiente. Define el color en Calendar y en la UI.
    nivel: Mapped[str] = mapped_column(String(20), default="medio")

    # ── Finalización ──
    finalizado: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    fecha_finalizacion: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    usuario_finaliza_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("usuario.id"), index=True
    )

    # ── WhatsApp (Meta) ──
    notificar_whatsapp: Mapped[bool] = mapped_column(Boolean, default=False)
    whatsapp_telefono: Mapped[Optional[str]] = mapped_column(String(30))
    fecha_hora_whatsapp: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    # enviado/fecha_envio/mensaje_error ya cubren el estado del envío; no se
    # duplican con campos "whatsapp_*" (salvo el id del mensaje, abajo).
    enviado: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    fecha_envio: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    mensaje_error: Mapped[Optional[str]] = mapped_column(Text)
    # LEGADO: SID de Twilio. Ya no se escribe ni se lee; se deja la columna porque
    # quitarla no aporta nada y los mensajes viejos conservan su rastro.
    twilio_sid: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    # Id del mensaje en Meta ("wamid..."): el webhook lo recibe como `context.id` de
    # la respuesta del botón y por él ubica el recordatorio (si no está anotado en
    # `whatsapp_mensaje`, se busca en la base de cada cliente: ver
    # `whatsapp_webhook_service`). 255 porque Meta no fija un largo máximo.
    whatsapp_mensaje_id: Mapped[Optional[str]] = mapped_column(String(255), index=True)

    # ── Google Calendar ──
    google_event_id: Mapped[Optional[str]] = mapped_column(String(255))
    google_calendar_id: Mapped[Optional[str]] = mapped_column(String(255))
    google_sync_error: Mapped[Optional[str]] = mapped_column(Text)

    # Relationships
    estado_diario = relationship("EstadoDiario", back_populates="agendas")
    usuario_registro = relationship("Usuario", foreign_keys=[usuario_registro_id])
    usuario_finaliza = relationship("Usuario", foreign_keys=[usuario_finaliza_id])
