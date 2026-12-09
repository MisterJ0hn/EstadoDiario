"""Si la causa ya no aparece con la credencial del abogado dueño, se reintenta con la
de otro abogado del estudio y, si funciona, ese abogado queda como el asignado.

Solo credenciales ficticias.
"""

import types
from contextlib import contextmanager
from datetime import date, datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.endpoints import causas
from app.core.credenciales_pjud import credenciales_alternativas, credenciales_del_dueno
from app.core.database import BaseTenant
from app.models.causa import ORIGEN_DATO_CAUSAS, Causa
from app.models.estado_diario_origen import EstadoDiarioOrigen
from app.models.maestra.cliente import Cliente
from app.models.maestra.pjud_sincronizacion import PjudSincronizacion
from app.models.usuario import Usuario
from app.models.usuario_rut import UsuarioRut
from app.schemas.pjud import PjudSincronizarResponse
from app.services.pjud_service import es_causa_no_encontrada

RUT_A = "16952077-1"
RUT_B = "12345678-5"
RUT_C = "9876543-3"


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    BaseTenant.metadata.create_all(
        engine,
        tables=[
            EstadoDiarioOrigen.__table__, Causa.__table__,
            Usuario.__table__, UsuarioRut.__table__,
        ],
    )
    sesion = sessionmaker(bind=engine)()
    try:
        yield sesion
    finally:
        sesion.close()


@pytest.fixture
def maestra():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    PjudSincronizacion.metadata.create_all(bind=engine, tables=[PjudSincronizacion.__table__])
    sesion = sessionmaker(bind=engine)()
    try:
        yield sesion
    finally:
        sesion.close()


def _abogado(db, nombre, rut, *, con_clave=True, activo=True):
    u = Usuario(password_hash="x", nombre=nombre, activo=activo, es_integracion=False)
    u.usuario = f"{nombre.lower()}@estudio.cl"
    if con_clave:
        u.pjud_rut = f"clave-{nombre}"
        u.pjud_clave = f"pw-{nombre}"
        u.pjud_metodo_login = 1
    db.add(u)
    db.flush()
    r = UsuarioRut(usuario_id=u.id)
    r.rut = rut
    db.add(r)
    db.flush()
    return u


def _causa(db, rut_archivo=RUT_A, rut_asignado=None) -> Causa:
    origen = EstadoDiarioOrigen(
        tipo=EstadoDiarioOrigen.TIPO_CAUSAS, rut=rut_archivo, fecha=date(2026, 10, 1),
        fecha_carga=datetime.now(timezone.utc),
    )
    db.add(origen)
    db.flush()
    causa = Causa(
        estado_diario_origen_id=origen.id, materia="Civil", rol="C-1-2026",
        tribunal="1° Juzgado Civil", origen_dato=ORIGEN_DATO_CAUSAS, rut_asignado=rut_asignado,
    )
    db.add(causa)
    db.commit()
    return causa


# ── Detección ─────────────────────────────────────────────


def test_reconoce_el_error_de_causa_no_encontrada():
    assert es_causa_no_encontrada("Causa C-515-2026 no encontrada en PJUD")
    assert not es_causa_no_encontrada("Clave incorrecta")
    assert not es_causa_no_encontrada(None)


# ── Candidatos ────────────────────────────────────────────


def test_candidatos_excluyen_al_dueno_y_a_quien_no_tiene_clave(db):
    _abogado(db, "Ana", RUT_A)
    b = _abogado(db, "Beto", RUT_B)
    _abogado(db, "Carla", RUT_C, con_clave=False)
    candidatos = credenciales_alternativas(db, _causa(db))
    assert [c["usuario_id"] for c in candidatos] == [b.id]
    assert candidatos[0]["credenciales"]["rut"] == "clave-Beto"
    assert candidatos[0]["rut_asignable"] == "123456785"


def test_candidatos_omiten_a_los_ya_probados_e_inactivos(db):
    _abogado(db, "Ana", RUT_A)
    _abogado(db, "Beto", RUT_B)
    _abogado(db, "Carla", RUT_C, activo=False)
    causa = _causa(db)
    assert credenciales_alternativas(db, causa, {RUT_B}) == []


def test_sin_dueno_todos_los_abogados_con_clave_son_candidatos(db):
    a = _abogado(db, "Ana", RUT_A)
    b = _abogado(db, "Beto", RUT_B)
    causa = _causa(db, rut_archivo=None)
    assert [c["usuario_id"] for c in credenciales_alternativas(db, causa)] == [a.id, b.id]


# ── Reintento y reasignación ──────────────────────────────


class _Maestra:
    """La base principal real, salvo `Cliente` (no se crea su tabla en el test)."""

    def __init__(self, real, cliente):
        self._real, self._cliente = real, cliente

    def get(self, modelo, pk):
        return self._cliente if modelo is Cliente else self._real.get(modelo, pk)

    def __getattr__(self, nombre):
        return getattr(self._real, nombre)


@pytest.fixture
def escenario(db, maestra, monkeypatch):
    cliente = types.SimpleNamespace(guid="g1", cliente_id=7, pjud_habilitado=True)

    @contextmanager
    def _sesion(guid):
        yield db

    monkeypatch.setattr(causas, "sesion_tenant", _sesion)
    llamadas = []

    def _encolar(db_maestra, tenant, *, causa_id, materia, consultar, **kw):
        llamadas.append({"tenant": tenant, "causa_id": causa_id})
        # Registra el job como lo haría `_detalle_pjud`.
        fila = PjudSincronizacion(
            job_id=f"job-{len(llamadas)}", cliente_id=tenant.cliente_id, causa_id=causa_id,
            materia=materia, rol="C-1-2026", tribunal="1° Juzgado Civil", estado="sincronizando",
        )
        db_maestra.add(fila)
        db_maestra.commit()
        return PjudSincronizarResponse(
            causa_id=causa_id, materia=materia, estado="sincronizando", job_id=fila.job_id,
            consultar_estado="e", consultar_detalle="d",
        )

    monkeypatch.setattr(causas, "_encolar_sincronizacion", _encolar)
    return types.SimpleNamespace(
        db=db, maestra=_Maestra(maestra, cliente), real=maestra, llamadas=llamadas
    )


def _job_fallido(escenario, causa, **extra):
    fila = PjudSincronizacion(
        job_id="job-0", cliente_id=7, causa_id=causa.id, materia="Civil", rol="C-1-2026",
        tribunal="1° Juzgado Civil", estado="error",
        mensaje_error="Causa C-1-2026 no encontrada en PJUD", **extra,
    )
    escenario.real.add(fila)
    escenario.real.commit()
    return fila


def test_reintenta_con_el_otro_abogado_y_lo_deja_anotado(escenario):
    _abogado(escenario.db, "Ana", RUT_A)
    b = _abogado(escenario.db, "Beto", RUT_B)
    causa = _causa(escenario.db)
    fila = _job_fallido(escenario, causa)

    assert causas._reintentar_con_otro_abogado(escenario.maestra, fila) is True

    assert escenario.llamadas[0]["tenant"].usuario_id == b.id
    nuevo = escenario.real.query(PjudSincronizacion).filter_by(job_id="job-1").one()
    assert nuevo.rut_alternativo == "123456785"
    assert nuevo.intentos_ruts == "123456785"
    # Todavía no se reasigna: falta que el job termine bien.
    escenario.db.refresh(causa)
    assert causa.rut_asignado is None


def test_exito_con_el_otro_abogado_lo_asigna_a_la_causa(escenario):
    _abogado(escenario.db, "Ana", RUT_A)
    b = _abogado(escenario.db, "Beto", RUT_B)
    causa = _causa(escenario.db)
    fila = _job_fallido(escenario, causa)
    causas._reintentar_con_otro_abogado(escenario.maestra, fila)
    nuevo = escenario.real.query(PjudSincronizacion).filter_by(job_id="job-1").one()

    causas._asignar_abogado_que_funciono(escenario.maestra, nuevo)

    escenario.db.refresh(causa)
    assert causa.rut_asignado == "123456785"
    assert nuevo.rut_alternativo is None
    # Y desde ahora la causa se sincroniza con las credenciales de Beto.
    assert credenciales_del_dueno(escenario.db, causa)["rut"] == "clave-Beto"
    assert b.id


def test_sin_otros_abogados_no_reintenta(escenario):
    _abogado(escenario.db, "Ana", RUT_A)
    causa = _causa(escenario.db)
    assert causas._reintentar_con_otro_abogado(escenario.maestra, _job_fallido(escenario, causa)) is False
    assert escenario.llamadas == []


def test_no_repite_un_abogado_ya_probado(escenario):
    _abogado(escenario.db, "Ana", RUT_A)
    _abogado(escenario.db, "Beto", RUT_B)
    causa = _causa(escenario.db)
    fila = _job_fallido(escenario, causa, intentos_ruts="123456785", rut_alternativo="123456785")
    assert causas._reintentar_con_otro_abogado(escenario.maestra, fila) is False


def test_respeta_el_tope_de_intentos(escenario, monkeypatch):
    monkeypatch.setattr(causas, "MAX_REINTENTOS_OTRO_ABOGADO", 1)
    _abogado(escenario.db, "Ana", RUT_A)
    _abogado(escenario.db, "Beto", RUT_B)
    _abogado(escenario.db, "Carla", RUT_C)
    causa = _causa(escenario.db)
    fila = _job_fallido(escenario, causa, intentos_ruts="123456785")
    assert causas._reintentar_con_otro_abogado(escenario.maestra, fila) is False


def test_apelaciones_no_se_reintenta(escenario):
    _abogado(escenario.db, "Ana", RUT_A)
    _abogado(escenario.db, "Beto", RUT_B)
    causa = _causa(escenario.db)
    fila = _job_fallido(escenario, causa)
    fila.materia = "Apelaciones"
    assert causas._reintentar_con_otro_abogado(escenario.maestra, fila) is False


def test_callback_con_otro_error_no_reintenta(escenario):
    _abogado(escenario.db, "Ana", RUT_A)
    _abogado(escenario.db, "Beto", RUT_B)
    causa = _causa(escenario.db)
    escenario.real.add(PjudSincronizacion(
        job_id="job-0", cliente_id=7, causa_id=causa.id, materia="Civil", rol="C-1-2026",
        tribunal="1° Juzgado Civil", estado="sincronizando",
    ))
    escenario.real.commit()

    causas.pjud_callback(
        causas.PjudCallbackRequest(job_id="job-0", exito=False, mensaje_error="Clave incorrecta"),
        db_maestra=escenario.maestra,
    )
    assert escenario.llamadas == []


def test_callback_no_encontrada_encola_y_aviso_repetido_no_duplica(escenario):
    _abogado(escenario.db, "Ana", RUT_A)
    _abogado(escenario.db, "Beto", RUT_B)
    causa = _causa(escenario.db)
    escenario.real.add(PjudSincronizacion(
        job_id="job-0", cliente_id=7, causa_id=causa.id, materia="Civil", rol="C-1-2026",
        tribunal="1° Juzgado Civil", estado="sincronizando",
    ))
    escenario.real.commit()
    aviso = causas.PjudCallbackRequest(
        job_id="job-0", exito=False, mensaje_error="Causa C-1-2026 no encontrada en PJUD"
    )

    causas.pjud_callback(aviso, db_maestra=escenario.maestra)
    causas.pjud_callback(aviso, db_maestra=escenario.maestra)

    assert len(escenario.llamadas) == 1
