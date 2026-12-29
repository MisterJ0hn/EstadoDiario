"""Registro de mensajes de WhatsApp, en la base principal.

Las lecturas reciben un `FiltroWhatsapp`, el mismo para la lista de
conversaciones, los mensajes y el gráfico: si cada una filtrara por su cuenta, los
totales no calzarían con lo que se ve en el chat.
"""

from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from app.core.config import settings, zona_horaria
from app.models.maestra.whatsapp_log import WhatsappLog


@dataclass(frozen=True)
class FiltroWhatsapp:
    desde: Optional[date] = None
    hasta: Optional[date] = None
    # Dígitos (con o sin +56 y espacios) o, si no trae ninguno, nombre del contacto.
    numero: Optional[str] = None
    rol: Optional[str] = None
    # Texto o código del error.
    motivo: Optional[str] = None
    tipo: Optional[str] = None
    proveedor: Optional[str] = None
    # En la API de los estudios lo fija el token, nunca la petición.
    cliente_id: Optional[int] = None

    def del_cliente(self, cliente_id: int) -> "FiltroWhatsapp":
        return replace(self, cliente_id=cliente_id)


def inicio_del_dia(dia: date) -> datetime:
    """La medianoche de ese día en Chile, expresada en UTC."""
    return datetime.combine(dia, time.min, tzinfo=zona_horaria()).astimezone(timezone.utc)


def _contiene(columna, texto: str):
    # autoescape: un `%` escrito por la persona es un `%`, no un comodín.
    return func.lower(columna).contains(texto.strip().lower(), autoescape=True)


class WhatsappLogRepository:
    def __init__(self, db: Session):
        self.db = db

    def _filtrar(self, q, f: FiltroWhatsapp):
        if f.cliente_id is not None:
            q = q.filter(WhatsappLog.cliente_id == f.cliente_id)
        if f.desde:
            q = q.filter(WhatsappLog.fecha_hora >= inicio_del_dia(f.desde))
        if f.hasta:
            q = q.filter(WhatsappLog.fecha_hora < inicio_del_dia(f.hasta + timedelta(days=1)))
        if f.numero and f.numero.strip():
            digitos = "".join(c for c in f.numero if c.isdigit())
            q = q.filter(
                WhatsappLog.numero.contains(digitos, autoescape=True) if digitos
                else _contiene(WhatsappLog.contacto, f.numero)
            )
        if f.rol and f.rol.strip():
            q = q.filter(_contiene(WhatsappLog.rol, f.rol))
        if f.motivo and f.motivo.strip():
            q = q.filter(or_(
                _contiene(WhatsappLog.error_motivo, f.motivo),
                _contiene(WhatsappLog.error_codigo, f.motivo),
            ))
        if f.tipo:
            q = q.filter(WhatsappLog.tipo == f.tipo)
        if f.proveedor:
            q = q.filter(WhatsappLog.proveedor == f.proveedor)
        return q

    # ── Lectura ───────────────────────────────────────────────────────────

    def conversaciones(self, f: FiltroWhatsapp, *, page: int = 1, per_page: int = 50):
        """Una fila por estudio y número, de la más reciente a la más antigua.

        Devuelve `([(agregado, último mensaje), ...], total)`."""
        ultima = func.max(WhatsappLog.fecha_hora).label("ultima")
        ultimo_id = func.max(WhatsappLog.id).label("ultimo_id")
        q = self._filtrar(
            self.db.query(
                WhatsappLog.cliente_id,
                WhatsappLog.numero,
                func.max(WhatsappLog.contacto).label("contacto"),
                ultima,
                ultimo_id,
                func.count().label("total"),
                func.sum(
                    case((WhatsappLog.tipo == WhatsappLog.TIPO_ERRONEO, 1), else_=0)
                ).label("errores"),
            ),
            f,
        ).group_by(WhatsappLog.cliente_id, WhatsappLog.numero)

        total = q.count()
        grupos = (
            q.order_by(ultima.desc(), ultimo_id.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
            .all()
        )
        ids = [g.ultimo_id for g in grupos]
        ultimos = {
            m.id: m for m in self.db.query(WhatsappLog).filter(WhatsappLog.id.in_(ids))
        } if ids else {}
        # Una purga entre las dos consultas puede haberse llevado el último.
        return [(g, ultimos[g.ultimo_id]) for g in grupos if g.ultimo_id in ultimos], total

    def mensajes(
        self, f: FiltroWhatsapp, *, cliente_id: Optional[int], numero: str,
        antes: Optional[int] = None, limite: int = 50,
    ) -> tuple[list[WhatsappLog], bool]:
        """Los mensajes de UNA conversación, del más nuevo al más viejo.

        `cliente_id` es parte de la conversación y no un filtro: nulo significa
        "los que no son de ningún estudio", no "los de todos"."""
        q = self._filtrar(self.db.query(WhatsappLog), f).filter(
            WhatsappLog.numero == numero,
            WhatsappLog.cliente_id.is_(None) if cliente_id is None
            else WhatsappLog.cliente_id == cliente_id,
        )
        if antes is not None:
            q = q.filter(WhatsappLog.id < antes)
        filas = q.order_by(WhatsappLog.id.desc()).limit(limite + 1).all()
        return filas[:limite], len(filas) > limite

    def citados(self, cliente_id: Optional[int], ids: set[str]) -> dict[str, WhatsappLog]:
        """Los mensajes a los que se contesta, solo si son del mismo estudio."""
        if cliente_id is None or not ids:
            return {}
        filas = self.db.query(WhatsappLog).filter(
            WhatsappLog.cliente_id == cliente_id, WhatsappLog.mensaje_id.in_(ids)
        )
        return {m.mensaje_id: m for m in filas}

    def conteo_diario(self, f: FiltroWhatsapp) -> list[tuple[date, str, int]]:
        """`(día en Chile, tipo, cuántos)`. Los días sin mensajes no vienen."""
        dia = func.date(func.timezone(settings.TIMEZONE, WhatsappLog.fecha_hora))
        filas = (
            self._filtrar(self.db.query(dia, WhatsappLog.tipo, func.count()), f)
            .group_by(dia, WhatsappLog.tipo)
            .all()
        )
        return [
            (d if isinstance(d, date) else date.fromisoformat(str(d)[:10]), tipo, n)
            for d, tipo, n in filas
        ]

    # ── Escritura (la usa `whatsapp_log_service`) ─────────────────────────

    def por_mensaje_id(self, mensaje_id: str) -> Optional[WhatsappLog]:
        return (
            self.db.query(WhatsappLog).filter(WhatsappLog.mensaje_id == mensaje_id).first()
        )

    def error_de_hoy(
        self, *, cliente_id: Optional[int], agenda_id: int, codigo: str
    ) -> Optional[WhatsappLog]:
        """El mismo recordatorio ya falló hoy por lo mismo: se le suma un intento."""
        return (
            self.db.query(WhatsappLog)
            .filter(
                WhatsappLog.cliente_id == cliente_id,
                WhatsappLog.agenda_id == agenda_id,
                WhatsappLog.tipo == WhatsappLog.TIPO_ERRONEO,
                # Con id = lo aceptaron y falló después: es otro mensaje.
                WhatsappLog.mensaje_id.is_(None),
                WhatsappLog.error_codigo == codigo,
                WhatsappLog.fecha_hora >= inicio_del_dia(datetime.now(zona_horaria()).date()),
            )
            .order_by(WhatsappLog.id.desc())
            .first()
        )

    def clientes_que_escribieron(self, numero: str, desde: datetime) -> list[int]:
        """Qué estudios le enviaron algo a ese número desde `desde`."""
        filas = (
            self.db.query(WhatsappLog.cliente_id)
            .filter(
                WhatsappLog.numero == numero,
                WhatsappLog.mensaje_id.isnot(None),
                WhatsappLog.tipo != WhatsappLog.TIPO_RECIBIDO,
                WhatsappLog.cliente_id.isnot(None),
                WhatsappLog.fecha_hora >= desde,
            )
            .distinct()
            .limit(2)
            .all()
        )
        return [c for (c,) in filas]

    def contacto_de(self, cliente_id: int, numero: str) -> Optional[str]:
        """El nombre con que el estudio le escribió por última vez a ese número."""
        fila = (
            self.db.query(WhatsappLog.contacto)
            .filter(
                WhatsappLog.cliente_id == cliente_id,
                WhatsappLog.numero == numero,
                WhatsappLog.contacto.isnot(None),
            )
            .order_by(WhatsappLog.id.desc())
            .first()
        )
        return fila[0] if fila else None

    def purgar(self, dias_retencion: int, cliente_id: Optional[int]) -> int:
        """Borra lo más viejo que `dias_retencion` días de ese estudio (o, con
        nulo, de los mensajes sin estudio). Devuelve cuántas filas."""
        if dias_retencion <= 0:
            return 0
        corte = datetime.now(timezone.utc) - timedelta(days=dias_retencion)
        borradas = (
            self.db.query(WhatsappLog)
            .filter(
                WhatsappLog.fecha_hora < corte,
                WhatsappLog.cliente_id.is_(None) if cliente_id is None
                else WhatsappLog.cliente_id == cliente_id,
            )
            .delete(synchronize_session=False)
        )
        self.db.commit()
        return borradas
