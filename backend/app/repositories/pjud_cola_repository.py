"""Cola global de sincronizaciones con api-pjud. Ver `PjudColaSync`."""

from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.maestra.pjud_cola_sync import PjudColaSync


def _clave(tipo: str, rol: Optional[str], tribunal: Optional[str]) -> tuple[str, str, str]:
    return tipo, (rol or "").strip().lower(), (tribunal or "").strip().lower()


class PjudColaRepository:
    def __init__(self, db: Session):
        self.db = db

    def encolar(
        self, *, cliente_id: int, origen_id: Optional[int],
        items: Iterable[tuple[str, str, Optional[str]]],
    ) -> int:
        """Agrega `(tipo, rol, tribunal)` a la cola y devuelve cuántas filas nuevas
        quedaron. Una causa que ya está `pendiente` o `en_curso` del mismo cliente no
        se repite, ni tampoco dentro de la misma tanda (el Excel trae filas repetidas)."""
        vivas = {
            _clave(f.tipo, f.rol, f.tribunal)
            for f in self.db.query(PjudColaSync).filter(
                PjudColaSync.cliente_id == cliente_id,
                PjudColaSync.estado.in_((PjudColaSync.PENDIENTE, PjudColaSync.EN_CURSO)),
            )
        }
        nuevas = 0
        for tipo, rol, tribunal in items:
            if not rol or not rol.strip():
                continue
            clave = _clave(tipo, rol, tribunal)
            if clave in vivas:
                continue
            vivas.add(clave)
            self.db.add(PjudColaSync(
                cliente_id=cliente_id, origen_id=origen_id, tipo=tipo,
                rol=rol.strip(), tribunal=(tribunal or "").strip() or None,
            ))
            nuevas += 1
        self.db.commit()
        return nuevas

    def resumen(self) -> dict[str, int]:
        """Cuántas filas hay por estado."""
        filas = self.db.query(PjudColaSync.estado, func.count()).group_by(PjudColaSync.estado).all()
        return {estado: n for estado, n in filas}

    # ── Lado del worker ──────────────────────────────────────────────────

    def tomar_siguiente(self) -> Optional[PjudColaSync]:
        """Toma la próxima fila `pendiente` y la deja `en_curso`, o None si no hay.

        Primero las que nunca se intentaron y después los reintentos (`intentos`
        ascendente, luego antigüedad): un reintento no pasa delante de lo nuevo, así
        una causa que falla no vuelve a golpear a api-pjud de inmediato.

        En Postgres `SKIP LOCKED` evita que dos procesos tomen la misma fila; que
        corra uno solo a la vez lo asegura el candado del job."""
        consulta = (
            self.db.query(PjudColaSync)
            .filter(PjudColaSync.estado == PjudColaSync.PENDIENTE)
            .order_by(PjudColaSync.intentos, PjudColaSync.id)
        )
        if self.db.get_bind().dialect.name == "postgresql":
            consulta = consulta.with_for_update(skip_locked=True)
        fila = consulta.first()
        if fila is None:
            self.db.rollback()
            return None
        fila.estado = PjudColaSync.EN_CURSO
        fila.intentos += 1
        fila.iniciado_en = datetime.now(timezone.utc)
        fila.terminado_en = None
        fila.mensaje_error = None
        fila.job_id = None
        self.db.commit()
        return fila

    def anotar_job(self, fila: PjudColaSync, job_id: str) -> None:
        fila.job_id = job_id
        self.db.commit()

    def terminar(
        self, fila: PjudColaSync, estado: str, mensaje: Optional[str] = None
    ) -> None:
        """Cierra la fila en `listo`, `error` u `omitida`, con el motivo si lo hay."""
        fila.estado = estado
        fila.mensaje_error = (mensaje or "").strip()[:2000] or None
        fila.terminado_en = datetime.now(timezone.utc)
        self.db.commit()

    def reintentar(self, fila: PjudColaSync, mensaje: str) -> None:
        """Devuelve la fila a `pendiente` para otro intento (conserva el motivo)."""
        fila.estado = PjudColaSync.PENDIENTE
        fila.mensaje_error = (mensaje or "").strip()[:2000] or None
        self.db.commit()

    def recuperar_colgadas(self, *, mas_viejas_que: timedelta, max_intentos: int) -> int:
        """Filas `en_curso` que quedaron así porque el proceso murió a la mitad.
        Vuelven a `pendiente`; si ya agotaron los intentos pasan a `error`."""
        limite = datetime.now(timezone.utc) - mas_viejas_que
        colgadas = (
            self.db.query(PjudColaSync)
            .filter(PjudColaSync.estado == PjudColaSync.EN_CURSO, PjudColaSync.iniciado_en < limite)
            .all()
        )
        for fila in colgadas:
            if fila.intentos >= max_intentos:
                fila.estado = PjudColaSync.ERROR
                fila.terminado_en = datetime.now(timezone.utc)
                fila.mensaje_error = "El proceso se interrumpió y se agotaron los intentos"
            else:
                fila.estado = PjudColaSync.PENDIENTE
                fila.mensaje_error = "El proceso se interrumpió; se reintenta"
        self.db.commit()
        return len(colgadas)
