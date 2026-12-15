"""Worker de la cola PJUD: una fila a la vez, esperando el callback de api-pjud.

Sin api-pjud ni base de cliente: `_enviar` y `_reconciliar` se reemplazan, lo que se
prueba es el bucle, los estados y la espera.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.maestra.cliente import Cliente
from app.models.maestra.pjud_cola_sync import PjudColaSync
from app.models.maestra.pjud_sincronizacion import PjudSincronizacion
from app.repositories.pjud_cola_repository import PjudColaRepository
from app.repositories.pjud_sincronizacion_repository import PjudSincronizacionRepository
from app.services import pjud_cola_worker
from app.services.pjud_cola_worker import MAX_INTENTOS, PjudColaWorker


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    PjudColaSync.__table__.foreign_keys.clear()
    PjudColaSync.metadata.create_all(
        bind=engine, tables=[PjudColaSync.__table__, PjudSincronizacion.__table__]
    )
    sesion = sessionmaker(bind=engine)()
    yield sesion
    sesion.close()


class _Reloj:
    """Reloj y pausa falsos: `pausa` adelanta el reloj, así la espera es instantánea."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def pausa(self, segundos):
        self.t += segundos


def _cliente(habilitado=True, listo=True):
    return SimpleNamespace(
        guid="g1", cliente_id=1, pjud_habilitado=habilitado,
        estado_aprovisionamiento=Cliente.APROV_LISTO if listo else "error",
    )


def _respuesta(estado="sincronizando", job_id="job-1", ya_en_curso=False, mensaje=None):
    return SimpleNamespace(estado=estado, job_id=job_id, ya_en_curso=ya_en_curso, mensaje=mensaje)


def _worker(db, monkeypatch, *, cliente=None, enviar=None, reconciliar=None, reloj=None):
    reloj = reloj or _Reloj()
    w = PjudColaWorker(db, pausa=reloj.pausa, reloj=reloj)
    monkeypatch.setattr(db, "get", lambda modelo, _id: cliente if cliente is not None else _cliente())
    if enviar is not None:
        monkeypatch.setattr(w, "_enviar", enviar)
    if reconciliar is not None:
        monkeypatch.setattr(w, "_reconciliar", reconciliar)
    return w


def _encolar(db, *roles, tipo="causa"):
    PjudColaRepository(db).encolar(
        cliente_id=1, origen_id=1, items=[(tipo, rol, "1° Juzgado") for rol in roles]
    )


def _job(db, job_id, estado):
    repo = PjudSincronizacionRepository(db)
    repo.registrar(job_id=job_id, cliente_id=1, causa_id=10, materia="Civil", rol="C-1-2026", tribunal="T")
    if estado != "sincronizando":
        repo.cerrar(job_id, exito=estado == "listo", mensaje_error=None if estado == "listo" else "falló")


def _fila(db, id=1):
    db.expire_all()
    return db.query(PjudColaSync).filter(PjudColaSync.id == id).one()


def test_cola_vacia_no_hace_nada(db, monkeypatch):
    assert _worker(db, monkeypatch).procesar_siguiente() is None


def test_job_que_termina_bien_deja_la_fila_lista(db, monkeypatch):
    _encolar(db, "C-1-2026")
    _job(db, "job-1", "listo")
    w = _worker(db, monkeypatch, enviar=lambda f, c: _respuesta())
    fila = w.procesar_siguiente()
    assert fila.estado == PjudColaSync.LISTO
    assert fila.job_id == "job-1"
    assert fila.intentos == 1
    assert fila.terminado_en is not None


def test_espera_el_callback_antes_de_pasar_a_la_siguiente(db, monkeypatch):
    _encolar(db, "C-1-2026", "C-2-2026")
    _job(db, "job-1", "sincronizando")
    reloj = _Reloj()
    pausas = []

    def pausa(s):
        pausas.append(s)
        reloj.pausa(s)
        if len(pausas) == 3:  # el callback llega mientras espera
            PjudSincronizacionRepository(db).cerrar("job-1", exito=True)

    enviados = []

    def enviar(fila, cliente):
        enviados.append(fila.rol)
        return _respuesta()

    w = PjudColaWorker(db, pausa=pausa, reloj=reloj)
    monkeypatch.setattr(db, "get", lambda m, i: _cliente())
    monkeypatch.setattr(w, "_enviar", enviar)
    monkeypatch.setattr(w, "_reconciliar", lambda f, c: None)

    w.procesar_siguiente()
    assert enviados == ["C-1-2026"]  # la segunda no se pidió hasta terminar la primera
    assert len(pausas) == 3
    assert _fila(db, 1).estado == PjudColaSync.LISTO
    assert _fila(db, 2).estado == PjudColaSync.PENDIENTE


def test_si_el_callback_no_llega_pregunta_a_api_pjud_y_cierra_el_job(db, monkeypatch):
    _encolar(db, "C-1-2026")
    _job(db, "job-1", "sincronizando")
    preguntas = []

    def reconciliar(fila, cliente):
        preguntas.append(1)
        return "listo"

    w = _worker(db, monkeypatch, enviar=lambda f, c: _respuesta(), reconciliar=reconciliar)
    fila = w.procesar_siguiente()
    assert fila.estado == PjudColaSync.LISTO
    assert len(preguntas) == 1
    assert PjudSincronizacionRepository(db).por_job_id("job-1").estado == "listo"


def test_job_vencido_cuenta_como_error_y_se_reintenta(db, monkeypatch):
    _encolar(db, "C-1-2026")
    _job(db, "job-1", "sincronizando")
    job = PjudSincronizacionRepository(db).por_job_id("job-1")
    job.creado_en = datetime.now(timezone.utc) - timedelta(hours=1)
    db.commit()
    w = _worker(db, monkeypatch, enviar=lambda f, c: _respuesta(), reconciliar=lambda f, c: None)
    fila = w.procesar_siguiente()
    assert fila.estado == PjudColaSync.PENDIENTE  # queda para otro intento
    assert "no avisó" in fila.mensaje_error


def test_job_con_error_agota_los_intentos(db, monkeypatch):
    _encolar(db, "C-1-2026")
    _job(db, "job-1", "error")
    w = _worker(db, monkeypatch, enviar=lambda f, c: _respuesta())
    for _ in range(MAX_INTENTOS):
        w.procesar_siguiente()
    fila = _fila(db)
    assert fila.estado == PjudColaSync.ERROR
    assert fila.intentos == MAX_INTENTOS
    assert fila.mensaje_error == "falló"
    assert w.procesar_siguiente() is None


def test_un_reintento_no_pasa_delante_de_lo_nuevo(db, monkeypatch):
    _encolar(db, "C-1-2026", "C-2-2026")
    _job(db, "job-1", "error")
    visto = []

    def enviar(fila, cliente):
        visto.append(fila.rol)
        return _respuesta()

    w = _worker(db, monkeypatch, enviar=enviar)
    w.procesar_siguiente()  # C-1 falla y vuelve a pendiente
    w.procesar_siguiente()  # ahora le toca a C-2, no al reintento de C-1
    assert visto == ["C-1-2026", "C-2-2026"]


@pytest.mark.parametrize("respuesta", [
    _respuesta(ya_en_curso=True),
    _respuesta(estado="listo", job_id=None, mensaje="al día"),
    _respuesta(estado="sin_credenciales", job_id=None, mensaje="sin clave"),
])
def test_sin_job_nuevo_la_fila_se_omite(db, monkeypatch, respuesta):
    _encolar(db, "C-1-2026")
    fila = _worker(db, monkeypatch, enviar=lambda f, c: respuesta).procesar_siguiente()
    assert fila.estado == PjudColaSync.OMITIDA
    assert fila.job_id is None


def test_causa_que_ya_no_esta_en_la_cartera_se_omite(db, monkeypatch):
    _encolar(db, "C-1-2026")
    fila = _worker(db, monkeypatch, enviar=lambda f, c: None).procesar_siguiente()
    assert fila.estado == PjudColaSync.OMITIDA
    assert "cartera" in fila.mensaje_error


@pytest.mark.parametrize("cliente", [_cliente(habilitado=False), _cliente(listo=False)])
def test_cliente_apagado_omite_sin_llamar_a_api_pjud(db, monkeypatch, cliente):
    _encolar(db, "C-1-2026")

    def enviar(f, c):
        raise AssertionError("no debía llamar a api-pjud")

    fila = _worker(db, monkeypatch, cliente=cliente, enviar=enviar).procesar_siguiente()
    assert fila.estado == PjudColaSync.OMITIDA


def test_materia_no_sincronizable_se_omite_y_error_de_api_se_reintenta(db, monkeypatch):
    _encolar(db, "C-1-2026", "C-2-2026")

    def enviar(fila, cliente):
        if fila.rol == "C-1-2026":
            raise HTTPException(status_code=422, detail="La causa no es de una materia sincronizable")
        raise HTTPException(status_code=502, detail="api-pjud caído")

    w = _worker(db, monkeypatch, enviar=enviar)
    assert w.procesar_siguiente().estado == PjudColaSync.OMITIDA
    segunda = w.procesar_siguiente()
    assert segunda.estado == PjudColaSync.PENDIENTE
    assert segunda.mensaje_error == "api-pjud caído"


def test_una_excepcion_inesperada_no_tumba_el_bucle(db, monkeypatch):
    _encolar(db, "C-1-2026")

    def enviar(fila, cliente):
        raise RuntimeError("boom")

    fila = _worker(db, monkeypatch, enviar=enviar).procesar_siguiente()
    assert fila.estado == PjudColaSync.PENDIENTE
    assert "boom" in fila.mensaje_error


def test_procesar_todo_vacia_la_cola_y_respeta_el_limite_de_tiempo(db, monkeypatch):
    _encolar(db, "C-1-2026", "C-2-2026", "C-3-2026")
    reloj = _Reloj()

    def enviar(fila, cliente):
        reloj.t += 100  # cada fila "tarda" 100 s
        return _respuesta(estado="listo", job_id=None)

    w = _worker(db, monkeypatch, enviar=enviar, reloj=reloj)
    assert w.procesar_todo(max_segundos=150) == 2  # no arranca una tercera
    assert PjudColaRepository(db).resumen() == {"omitida": 2, "pendiente": 1}
    assert w.procesar_todo() == 1
    assert w.procesar_todo() == 0


def test_recupera_filas_en_curso_de_un_proceso_que_murio(db, monkeypatch):
    _encolar(db, "C-1-2026", "C-2-2026")
    viejas = datetime.now(timezone.utc) - pjud_cola_worker.COLGADA_DESPUES_DE - timedelta(minutes=1)
    db.query(PjudColaSync).filter(PjudColaSync.id == 1).update(
        {"estado": PjudColaSync.EN_CURSO, "iniciado_en": viejas, "intentos": 1}
    )
    db.query(PjudColaSync).filter(PjudColaSync.id == 2).update(
        {"estado": PjudColaSync.EN_CURSO, "iniciado_en": viejas, "intentos": MAX_INTENTOS}
    )
    db.commit()
    n = PjudColaRepository(db).recuperar_colgadas(
        mas_viejas_que=pjud_cola_worker.COLGADA_DESPUES_DE, max_intentos=MAX_INTENTOS
    )
    assert n == 2
    assert _fila(db, 1).estado == PjudColaSync.PENDIENTE
    assert _fila(db, 2).estado == PjudColaSync.ERROR


def test_no_toca_una_fila_en_curso_reciente(db):
    _encolar(db, "C-1-2026")
    PjudColaRepository(db).tomar_siguiente()
    n = PjudColaRepository(db).recuperar_colgadas(
        mas_viejas_que=pjud_cola_worker.COLGADA_DESPUES_DE, max_intentos=MAX_INTENTOS
    )
    assert n == 0
    assert _fila(db).estado == PjudColaSync.EN_CURSO
