from datetime import date
from typing import Optional

from sqlalchemy import Date, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import BaseTenant


class ArchivoCausaDetalle(BaseTenant):
    """Una fila del Excel de Causas, tal como vino, de cada carga.

    **Para qué existe.** `causa` y `causa_corte` guardan solo lo vigente: cada
    carga de un RUT las actualiza en vez de duplicarlas. Esa es la cartera, pero
    no dice qué trajo cada archivo. Esta tabla sí: es el historial para analizar
    qué entró, qué salió y cómo cambió el estado de una causa entre cargas.

    **Es una foto, no la cartera.** Nada del sistema lee de acá para mostrar,
    contar ni facturar. Por eso:

    - guarda la fila del Excel **sin deduplicar** (el reporte del PJUD repite
      causas; acá queda lo que el archivo dijo, repeticiones incluidas);
    - no se enriquece con el cruce de otros reportes ni se retira nada;
    - no apunta a `causa`: una causa se identifica por su llave (`rol` +
      `tribunal`, o `tipo` + `rol` + `era` + `corte` en cortes), la misma con que
      el importador la reconoce entre cargas.

    Las hojas no traen las mismas columnas (ver `Causa`), así que esto es la
    unión de todas y una celda nula significa que esa hoja no la trae.

    Se borra junto con su archivo (`cascade` en `EstadoDiarioOrigen`).
    """

    __tablename__ = "archivo_causa_detalle"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    estado_diario_origen_id: Mapped[int] = mapped_column(
        ForeignKey("estado_diario_origen.id"), nullable=False, index=True
    )

    # De qué hoja salió: el nombre de la materia ("Civil", "Penal"...) o, en las
    # hojas de corte, "apelaciones" / "suprema".
    hoja: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    # Orden dentro de esa hoja entre las filas con datos (1 = la primera), para
    # ubicar una fila puntual al revisar el Excel original.
    fila: Mapped[Optional[int]] = mapped_column(Integer)

    # ── Hojas de materia ──
    tipo_causa: Mapped[Optional[str]] = mapped_column(String(100))
    rol: Mapped[Optional[str]] = mapped_column(String(100), index=True)
    ruc: Mapped[Optional[str]] = mapped_column(String(100))
    tribunal: Mapped[Optional[str]] = mapped_column(String(255))
    estado_causa: Mapped[Optional[str]] = mapped_column(String(255))

    # ── Hojas de corte ──
    era: Mapped[Optional[str]] = mapped_column(String(20))
    tipo_libro: Mapped[Optional[str]] = mapped_column(String(50))
    corte: Mapped[Optional[str]] = mapped_column(String(255))
    ubicacion: Mapped[Optional[str]] = mapped_column(String(255))
    fecha_ubicacion: Mapped[Optional[date]] = mapped_column(Date)
    estado_procesal: Mapped[Optional[str]] = mapped_column(String(255))

    # ── Comunes ──
    fecha_ingreso: Mapped[Optional[date]] = mapped_column(Date)
    caratulado: Mapped[Optional[str]] = mapped_column(String(500))
    institucion: Mapped[Optional[str]] = mapped_column(String(255))

    estado_diario_origen = relationship("EstadoDiarioOrigen", back_populates="detalle_causas")
