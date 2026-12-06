"""Cola global de sincronizaciones con api-pjud. Ver `PjudColaSync`."""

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
