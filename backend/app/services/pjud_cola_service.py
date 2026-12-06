"""Encolado de las causas de un Estado Diario recién importado para sincronizarlas
con api-pjud, de a una (ver `PjudColaSync`).

No sincroniza nada: solo deja la tarea anotada. Nunca revienta hacia afuera: que la
cola falle no puede deshacer ni ensuciar una importación que ya salió bien.
"""

import logging
from typing import Optional

from sqlalchemy.orm import Session

from app.models.estado_diario import EstadoDiario
from app.models.estado_diario_corte import EstadoDiarioCorte
from app.models.maestra.cliente import Cliente
from app.models.maestra.pjud_cola_sync import PjudColaSync
from app.repositories.pjud_cola_repository import PjudColaRepository

logger = logging.getLogger(__name__)


def encolar_estado_diario(
    db: Session, db_maestra: Session, cliente_id: Optional[int], origen_id: Optional[int]
) -> int:
    """Encola las causas del origen `origen_id` (base del cliente `db`) si el cliente
    tiene `pjud_habilitado`. Devuelve cuántas quedaron en cola (0 si no corresponde)."""
    if cliente_id is None or origen_id is None:
        return 0
    try:
        cliente = db_maestra.get(Cliente, cliente_id)
        if cliente is None or not cliente.pjud_habilitado:
            return 0

        items: list[tuple[str, str, Optional[str]]] = [
            (PjudColaSync.TIPO_CAUSA, rol, tribunal)
            for rol, tribunal in db.query(EstadoDiario.rol, EstadoDiario.tribunal).filter(
                EstadoDiario.estado_diario_origen_id == origen_id
            )
        ]
        # En corte el rol viene pegado ("Civil-2786-2026") y la corte hace de tribunal.
        # Solo Apelaciones: es lo único de corte que api-pjud expone.
        items += [
            (PjudColaSync.TIPO_CORTE, numero, corte)
            for numero, corte in db.query(
                EstadoDiarioCorte.numero_ingreso, EstadoDiarioCorte.corte
            ).filter(
                EstadoDiarioCorte.estado_diario_origen_id == origen_id,
                EstadoDiarioCorte.tipo == EstadoDiarioCorte.TIPO_APELACIONES,
            )
        ]
        nuevas = PjudColaRepository(db_maestra).encolar(
            cliente_id=cliente_id, origen_id=origen_id, items=items
        )
        logger.info(
            "Cola PJUD: %d causas encoladas del origen %s (cliente %s)", nuevas, origen_id, cliente_id
        )
        return nuevas
    except Exception:
        logger.exception("No se pudo encolar el origen %s en la cola PJUD", origen_id)
        db_maestra.rollback()
        return 0
