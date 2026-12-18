"""Filtro opcional `roles` de los listados (estado diario, movimientos, audiencias).

Base SQLite en memoria: se prueba la regla (exacto, sin distinguir mayúsculas,
opcional), no SQL de PostgreSQL.
"""

from datetime import date

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import BaseTenant
from app.core.filtro_roles import MAX_ROLES, MAX_ROLES_POST, parse_roles
from app.models.audiencia import Audiencia
from app.models.estado_diario_origen import EstadoDiarioOrigen
from app.repositories.audiencia_repository import AudienciaRepository


def test_sin_parametro_o_vacio_no_hay_filtro():
    assert parse_roles(None) is None
    assert parse_roles("") is None
    assert parse_roles(" , ,") is None


def test_separa_limpia_y_deduplica_sin_distinguir_mayusculas():
    assert parse_roles(" C-1-2020 , c-1-2020,C-2-2021 ") == [("C-1-2020", None), ("C-2-2021", None)]


def test_separa_rol_y_tribunal():
    assert parse_roles("C-1-2020|1° Juzgado Civil, C-1-2020|2° Juzgado Civil, C-1-2020|1° JUZGADO CIVIL") == [
        ("C-1-2020", "1° Juzgado Civil"),
        ("C-1-2020", "2° Juzgado Civil"),
    ]


def test_mas_del_maximo_se_rechaza():
    with pytest.raises(HTTPException) as e:
        parse_roles(",".join(f"C-{i}-2020" for i in range(MAX_ROLES + 1)))
    assert e.value.status_code == 422


@pytest.fixture
def repo():
    engine = create_engine("sqlite://")
    BaseTenant.metadata.create_all(engine, tables=[EstadoDiarioOrigen.__table__, Audiencia.__table__])
    db = sessionmaker(bind=engine)()
    filas = [
        ("C-12-2020", "1° Juzgado Civil de Santiago"),
        ("C-123-2020", "1° Juzgado Civil de Santiago"),
        (" c-55-2021 ", "2° Juzgado Civil de Santiago"),
        ("C-55-2021", "1° Juzgado Civil de Puente Alto"),
        (None, None),
    ]
    for i, (rol, tribunal) in enumerate(filas):
        db.add(Audiencia(
            usuario_id=1, fecha_audiencia=date(2026, 10, 1), clave_natural=f"k{i}",
            rol=rol, tribunal=tribunal,
        ))
    db.flush()
    try:
        yield AudienciaRepository(db)
    finally:
        db.close()


def _roles_de(repo, roles):
    items, total, _, _ = repo.find_filtered(roles=roles)
    assert total == len(items)
    return sorted((a.rol or "").strip().upper() for a in items)


def test_sin_filtro_devuelve_todo(repo):
    assert len(_roles_de(repo, None)) == 5


def test_calce_exacto_no_por_prefijo(repo):
    assert _roles_de(repo, [("C-12-2020", None)]) == ["C-12-2020"]


def test_ignora_mayusculas_y_espacios_de_borde(repo):
    assert _roles_de(repo, [("c-55-2021", "2° JUZGADO CIVIL DE SANTIAGO")]) == ["C-55-2021"]


@pytest.mark.parametrize("tribunal", [
    "2º Juzgado Civil de Santiago",  # ordinal (U+00BA), como llega por URL o teclado
    "2ª Juzgado Civil de Santiago",
    "2° Juzgado Civil de Santiago",  # grado (U+00B0), como lo escribe el PJUD
])
def test_ordinal_y_grado_son_el_mismo_tribunal(repo, tribunal):
    assert _roles_de(repo, [("C-55-2021", tribunal)]) == ["C-55-2021"]


def test_mismo_rol_en_otro_tribunal_se_distingue(repo):
    items, total, _, _ = repo.find_filtered(roles=[("C-55-2021", "1° Juzgado Civil de Puente Alto")])
    assert total == 1 and items[0].tribunal == "1° Juzgado Civil de Puente Alto"


def test_sin_tribunal_calza_en_cualquiera(repo):
    assert len(_roles_de(repo, [("C-55-2021", None)])) == 2


def test_tribunal_no_calza_por_contencion(repo):
    assert _roles_de(repo, [("C-12-2020", "Juzgado Civil")]) == []


def test_mezcla_de_entradas_con_y_sin_tribunal(repo):
    roles = [("C-12-2020", None), ("C-55-2021", "2° Juzgado Civil de Santiago")]
    assert len(_roles_de(repo, roles)) == 2


def test_total_y_conteo_por_materia_respetan_el_filtro(repo):
    assert repo.count_filtered(roles=[("C-12-2020", None), ("C-123-2020", None)]) == 2
    assert sum(c for _, c in repo.contar_por_materia(roles=[("C-12-2020", None)])) == 1


# ── Causas de corte: el nombre de la corte con tildes ─────
# SQLite (como Postgres con lc_ctype=C) solo cambia mayúsculas de letras ASCII: es el
# caso que fallaba en producción con "C.A. de Valparaíso".
@pytest.fixture
def cortes():
    from app.models.causa_corte import CausaCorte
    from app.models.estado_diario_origen import EstadoDiarioOrigen

    engine = create_engine("sqlite://")
    BaseTenant.metadata.create_all(
        engine, tables=[EstadoDiarioOrigen.__table__, CausaCorte.__table__]
    )
    sesion = sessionmaker(bind=engine)()
    origen = EstadoDiarioOrigen(tipo="causas")
    sesion.add(origen)
    sesion.flush()
    for rol, corte in (("1101", "C.A. de Valparaíso"), ("3085", "C.A. de Concepción"),
                       ("1101", "C.A. de Santiago")):
        sesion.add(CausaCorte(estado_diario_origen_id=origen.id, tipo="apelaciones",
                              rol=rol, era="2026", corte=corte))
    sesion.flush()
    yield sesion
    sesion.close()


@pytest.mark.parametrize("pedido", [
    "1101-2026|C.A. de Valparaíso", "1101-2026|c.a. de valparaíso",
    "1101-2026|C.A. DE VALPARAÍSO", "1101-2026|C.A. de Valparaiso",
])
def test_corte_con_tilde_calza_sin_importar_mayusculas_ni_tildes(cortes, pedido):
    from app.core.filtro_roles import filtrar_por_roles_corte, parse_roles_corte
    from app.models.causa_corte import CausaCorte

    filas = filtrar_por_roles_corte(
        cortes.query(CausaCorte), CausaCorte, parse_roles_corte(pedido)
    ).all()
    assert [(f.rol, f.corte) for f in filas] == [("1101", "C.A. de Valparaíso")]


def test_corte_con_o_con_tilde_y_otra_corte_no_se_mezclan(cortes):
    from app.core.filtro_roles import filtrar_por_roles_corte, parse_roles_corte
    from app.models.causa_corte import CausaCorte

    filas = filtrar_por_roles_corte(
        cortes.query(CausaCorte), CausaCorte, parse_roles_corte("3085-2026|C.A. de Concepción")
    ).all()
    assert [f.rol for f in filas] == [("3085")]


def test_post_acepta_lista_y_un_tope_mayor():
    assert parse_roles(["C-1-2020|Trib A", "C-2-2021"]) == [("C-1-2020", "Trib A"), ("C-2-2021", None)]
    muchos = [f"C-{i}-2020" for i in range(MAX_ROLES + 1)]
    assert len(parse_roles(muchos, MAX_ROLES_POST)) == MAX_ROLES + 1
    with pytest.raises(HTTPException):
        parse_roles(muchos)  # por GET el tope sigue siendo MAX_ROLES


def test_roles_de_corte_por_post_aceptan_lista_y_tope_mayor():
    from app.core.filtro_roles import parse_roles_corte, parse_roles_origen
    assert parse_roles_corte(["1620-2026|C.A. de Santiago", "55-2025"]) == [
        (None, "1620", "2026", "C.A. de Santiago"), (None, "55", "2025", None),
    ]
    assert parse_roles_origen(["C - 711 - 2026|Trib A"]) == [("C-711-2026", "Trib A")]
    muchos = [f"{i}-2026" for i in range(1, MAX_ROLES + 2)]
    assert len(parse_roles_corte(muchos, MAX_ROLES_POST)) == MAX_ROLES + 1
    with pytest.raises(HTTPException):
        parse_roles_corte(muchos)


def test_cartera_grande_filtra_igual_que_el_or_clasico():
    """Con miles de pares `rol|tribunal` se usa una clave en vez de un OR enorme
    (que tardaba más de 30 s en producción); el resultado tiene que ser el mismo."""
    from sqlalchemy import Column, Integer, String, create_engine
    from sqlalchemy.orm import Session, declarative_base

    from app.core.filtro_roles import filtrar_por_roles

    Base = declarative_base()

    class C(Base):
        __tablename__ = "c"
        id = Column(Integer, primary_key=True)
        rol = Column(String)
        tribunal = Column(String)

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        s.add_all(
            C(rol=f"C-{i}-2020", tribunal=f"{i % 50 + 1}º Juzgado Civil")
            for i in range(3000)
        )
        s.commit()
        pedidos = [f"c-{i}-2020|{i % 50 + 1}° juzgado civil" for i in range(0, 3000, 2)]
        pedidos.append("C-1-2020|Otro tribunal")  # existe el rol, no en ese tribunal
        pedidos.append("C-3-2020")  # sin tribunal: en cualquiera
        roles = parse_roles(pedidos, MAX_ROLES_POST)
        ids = {c.id - 1 for c in filtrar_por_roles(s.query(C), C.rol, C.tribunal, roles)}
    assert ids == set(range(0, 3000, 2)) | {3}
