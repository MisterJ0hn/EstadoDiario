"""Procesa la cola global de sincronización con api-pjud, de a una causa.

Uso:
    python -m app.jobs.procesar_cola_pjud                      # hasta vaciar la cola
    python -m app.jobs.procesar_cola_pjud --max-segundos 900   # corta entre causa y causa
    python -m app.jobs.procesar_cola_pjud --una                # solo la próxima
    python -m app.jobs.procesar_cola_pjud --resumen            # solo cuenta filas por estado

La cola se llena sola al llegar un Estado Diario (ver `encolar_estado_diario`).

**Una sola instancia a la vez**: api-pjud no soporta muchos jobs en paralelo. El job
toma un candado de Postgres y, si otra pasada ya lo tiene, termina sin hacer nada;
por eso se puede lanzar desde un cron frecuente aunque la pasada anterior siga
corriendo. Cada fila se espera hasta que api-pjud avisa que terminó, así que una
pasada puede durar horas con una cola grande.

Entrada sugerida en el crontab del host:

    */5 * * * * docker exec ed_backend python -m app.jobs.procesar_cola_pjud >> /var/log/estado_diario_cola_pjud.log 2>&1
"""

import argparse
import logging
import sys

from sqlalchemy import text

from app.core.database import SesionMaestra, engine_maestro
from app.core.logging_config import setup_logging
from app.repositories.pjud_cola_repository import PjudColaRepository
from app.services.pjud_cola_worker import PjudColaWorker

logger = logging.getLogger(__name__)

# Clave del candado de Postgres que impide dos pasadas a la vez.
CLAVE_CANDADO = 7_340_211


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Procesa la cola de sincronización PJUD")
    parser.add_argument(
        "--max-segundos", type=float, default=None,
        help="Deja de tomar filas nuevas pasado este tiempo (no corta la fila en curso).",
    )
    parser.add_argument("--una", action="store_true", help="Procesa solo la próxima fila.")
    parser.add_argument("--resumen", action="store_true", help="Solo muestra cuántas filas hay por estado.")
    args = parser.parse_args(argv)

    setup_logging()

    if args.resumen:
        db = SesionMaestra()
        try:
            print(PjudColaRepository(db).resumen())
        finally:
            db.close()
        return 0

    # El candado es de sesión: vive en esta conexión hasta que se cierre.
    with engine_maestro.connect() as conexion:
        if conexion.dialect.name == "postgresql":
            tomado = conexion.execute(
                text("SELECT pg_try_advisory_lock(:k)"), {"k": CLAVE_CANDADO}
            ).scalar()
            if not tomado:
                logger.info("Cola PJUD: ya hay otra pasada en curso, no se hace nada")
                return 0
        db = SesionMaestra()
        try:
            worker = PjudColaWorker(db)
            if args.una:
                fila = worker.procesar_siguiente()
                logger.info("Cola PJUD: %s", "vacía" if fila is None else f"fila {fila.id} → {fila.estado}")
            else:
                n = worker.procesar_todo(max_segundos=args.max_segundos)
                logger.info("Cola PJUD: %d filas procesadas", n)
        finally:
            db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
