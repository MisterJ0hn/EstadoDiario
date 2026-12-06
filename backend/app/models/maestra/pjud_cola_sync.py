from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import BaseMaestra


class PjudColaSync(BaseMaestra):
    """Cola de causas por sincronizar con api-pjud, **una sola para todo el sistema**.

    Al importar un Estado Diario se encola una fila por cada causa del archivo; un
    worker (`app.jobs.procesar_cola_pjud`) las toma de a UNA, espera el resultado y
    recién entonces pasa a la siguiente. api-pjud no soporta muchos jobs a la vez,
    por eso la cola es global y no por cliente.

    **No guarda `causa_id`**: la cartera se reemplaza con cada archivo y su id
    cambia. Guarda rol y tribunal (en cortes, número de ingreso y corte) y el worker
    resuelve la causa vigente justo antes de ejecutar.

    Vive en la base principal para que el worker recorra los clientes de una pasada.
    """

    __tablename__ = "pjud_cola_sync"

    TIPO_CAUSA = "causa"
    TIPO_CORTE = "corte"

    PENDIENTE = "pendiente"
    EN_CURSO = "en_curso"
    LISTO = "listo"
    ERROR = "error"
    # No se sincronizó y no es un fallo: la causa no está en la cartera, no es de
    # una materia sincronizable, o api-pjud pidió esperar (límite entre syncs).
    OMITIDA = "omitida"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    cliente_id: Mapped[int] = mapped_column(
        ForeignKey("cliente.cliente_id"), nullable=False, index=True
    )
    # Origen (archivo importado) de la base del cliente. No es FK: otra base.
    origen_id: Mapped[Optional[int]] = mapped_column(Integer)

    tipo: Mapped[str] = mapped_column(String(10), nullable=False, default=TIPO_CAUSA)
    rol: Mapped[str] = mapped_column(String(100), nullable=False)
    tribunal: Mapped[Optional[str]] = mapped_column(String(255))

    estado: Mapped[str] = mapped_column(String(15), nullable=False, default=PENDIENTE, index=True)
    job_id: Mapped[Optional[str]] = mapped_column(String(100))
    intentos: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    mensaje_error: Mapped[Optional[str]] = mapped_column(Text)

    creado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    iniciado_en: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    terminado_en: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
