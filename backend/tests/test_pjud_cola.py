"""Cola global de sincronización con api-pjud: encolado al importar un Estado Diario."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.maestra.pjud_cola_sync import PjudColaSync
from app.repositories.pjud_cola_repository import PjudColaRepository


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    # Sin la FK a `cliente`: la tabla maestra de clientes no importa para la cola.
    tabla = PjudColaSync.__table__
    tabla.foreign_keys.clear()
    tabla.metadata.create_all(bind=engine, tables=[tabla])
    sesion = sessionmaker(bind=engine)()
    yield sesion
    sesion.close()


def test_encola_una_fila_por_causa(db):
    repo = PjudColaRepository(db)
    n = repo.encolar(cliente_id=1, origen_id=7, items=[
        ("causa", "C-1-2026", "1° Juzgado"), ("causa", "C-2-2026", "2° Juzgado"),
    ])
    assert n == 2
    assert repo.resumen() == {"pendiente": 2}


def test_no_repite_las_filas_iguales_del_excel(db):
    repo = PjudColaRepository(db)
    n = repo.encolar(cliente_id=1, origen_id=7, items=[
        ("causa", "C-1-2026", "1° Juzgado"), ("causa", " c-1-2026 ", "1° JUZGADO"),
    ])
    assert n == 1


def test_no_repite_lo_que_ya_esta_pendiente_ni_pisa_otro_cliente(db):
    repo = PjudColaRepository(db)
    repo.encolar(cliente_id=1, origen_id=7, items=[("causa", "C-1-2026", "1° Juzgado")])
    assert repo.encolar(cliente_id=1, origen_id=8, items=[("causa", "C-1-2026", "1° Juzgado")]) == 0
    assert repo.encolar(cliente_id=2, origen_id=9, items=[("causa", "C-1-2026", "1° Juzgado")]) == 1


def test_una_causa_ya_terminada_se_puede_volver_a_encolar(db):
    repo = PjudColaRepository(db)
    repo.encolar(cliente_id=1, origen_id=7, items=[("causa", "C-1-2026", "T")])
    db.query(PjudColaSync).update({"estado": PjudColaSync.LISTO})
    db.commit()
    assert repo.encolar(cliente_id=1, origen_id=8, items=[("causa", "C-1-2026", "T")]) == 1


def test_ignora_filas_sin_rol(db):
    assert PjudColaRepository(db).encolar(
        cliente_id=1, origen_id=7, items=[("causa", "", "T"), ("causa", None, "T")]
    ) == 0
