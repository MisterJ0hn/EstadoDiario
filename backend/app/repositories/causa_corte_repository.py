"""Consultas de las causas de corte del reporte de CAUSAS.

Son tres repositorios de corte y no uno: `estado_diario_corte`,
`movimiento_corte` y éste. Los tres reportes traen hojas llamadas igual con
columnas distintas, y unificarlos haría imposible saber de qué reporte vino
cada fila.

Sin filtro de visibilidad: dentro de un estudio todos ven todo.
"""

import math
import re
from typing import Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from app.core.estados_causa import condicion_vigencia
from app.core.filtro_roles import (
    RolCorteFiltro, RolFiltro, condicion_roles, condicion_roles_corte, norm_corte_sql,
)
from app.models.causa_corte import CausaCorte
from app.models.estado_diario_origen import EstadoDiarioOrigen
from app.repositories.causa_repository import origenes_cartera_ids, solo_ultima_version


def _claves_corte(modelo):
    return (
        modelo.tipo,
        func.coalesce(func.lower(func.trim(modelo.tipo_libro)), ""),
        func.coalesce(func.lower(func.trim(modelo.rol)), ""),
        func.coalesce(func.trim(modelo.era), ""),
        func.coalesce(norm_corte_sql(modelo.corte), ""),
    )


# `Civil-2786-2026` (o `2786-2026`, sin libro): lo que trae `numero_ingreso`. El
# libro puede llevar tildes o espacios ("Protección").
_NUMERO_INGRESO = re.compile(r"^\s*(?:([^\W\d_][^\d-]*?)\s*-\s*)?0*(\d+)\s*-\s*(\d{4})\s*$")


class CausaCorteRepository:
    def __init__(self, db: Session):
        self.db = db

    def find_apelaciones_por_ingreso(
        self, numero_ingreso: str, corte: Optional[str], tipo_libro: Optional[str] = None
    ) -> Optional[CausaCorte]:
        """La causa de Corte de Apelaciones de la cartera VIGENTE que calza con el
        `numero_ingreso` del estado diario (`Civil-2786-2026`) y su corte. `None` si
        el número no se entiende, no hay cartera o no calza ninguna. `tipo_libro` es
        el de la fila, para cuando el número viene sin libro (`2786-2026`).

        Lo usan la cola PJUD, que no guarda ids porque la cartera se reemplaza con
        cada archivo, y el botón "Detalle PJUD" del estado diario de Corte. Si calza
        una causa retirada de la cartera y otra activa, gana la activa."""
        m = _NUMERO_INGRESO.match(numero_ingreso or "")
        origenes = origenes_cartera_ids(self.db)
        if not m or not origenes:
            return None
        libro, rol, era = m.groups()
        libro = libro or (tipo_libro or "").strip() or None
        condicion = condicion_roles_corte(CausaCorte, [(libro, rol, era, (corte or "").strip() or None)])
        return (
            self.db.query(CausaCorte)
            .filter(
                CausaCorte.tipo == CausaCorte.TIPO_APELACIONES,
                CausaCorte.estado_diario_origen_id.in_(origenes),
                condicion,
            )
            .order_by(
                CausaCorte.retirada_en.isnot(None),
                CausaCorte.estado_diario_origen_id.desc(),
                CausaCorte.id,
            )
            .first()
        )

    def _origen_de_la_cartera(
        self, fecha_desde: Optional[str], fecha_hasta: Optional[str]
    ) -> Optional[list[int]]:
        """A qué archivos acotar cuando no se pidió un rango de fechas.

        La cartera es el último archivo de cada RUT (ver `origenes_cartera_ids`).

        Igual que en el listado por materia: el reporte de Causas trae la
        cartera completa cada vez, así que sin acotar, un estudio que cargó el
        Excel tres veces ve sus causas de corte tres veces.

        Con un rango de fechas explícito no se acota nada: ahí la persona está
        justamente comparando reportes de distintos días, y quedarse con el
        último dejaría el filtro sin efecto.

        `[-1]` cuando no hay ningún archivo cargado: mejor cero filas que la
        tabla entera.
        """
        if fecha_desde or fecha_hasta:
            return None
        return origenes_cartera_ids(self.db) or [-1]

    @classmethod
    def _aplicar_filtros(
        cls,
        query,
        tipo: Optional[str],
        busqueda: Optional[str],
        corte: Optional[str],
        fecha_desde: Optional[str],
        fecha_hasta: Optional[str],
        origen_id: Optional[int | list[int]] = None,
        vigencia: Optional[str] = None,
        roles: Optional[list[RolCorteFiltro]] = None,
        roles_origen: Optional[list[RolFiltro]] = None,
    ):
        query = query.filter(CausaCorte.retirada_en.is_(None))
        if origen_id is not None:
            origenes = origen_id if isinstance(origen_id, list) else [origen_id]
            query = query.filter(CausaCorte.estado_diario_origen_id.in_(origenes))
            # La misma causa de corte en el archivo de dos abogados cuenta una vez.
            query = solo_ultima_version(query, CausaCorte, origenes, _claves_corte)
        if tipo:
            query = query.filter(CausaCorte.tipo == tipo)
        if corte:
            # Parcial: el nombre viene con variantes ("C.A. de Santiago").
            query = query.filter(CausaCorte.corte.ilike(f"%{corte}%"))
        if busqueda:
            patron = f"%{busqueda}%"
            query = query.filter(
                or_(CausaCorte.caratulado.ilike(patron), CausaCorte.rol.ilike(patron))
            )
        # El rango va sobre la fecha del ARCHIVO, igual que en el resto del
        # sistema: el usuario piensa en qué reporte mira, no en cuándo ingresó
        # la causa a la corte.
        if fecha_desde:
            query = query.filter(EstadoDiarioOrigen.fecha >= fecha_desde)
        if fecha_hasta:
            query = query.filter(EstadoDiarioOrigen.fecha <= fecha_hasta)
        # En corte la columna de estado se llama `estado_procesal`, pero la
        # regla de qué cuenta como terminada es la misma.
        condicion = condicion_vigencia(CausaCorte.estado_procesal, vigencia)
        if condicion is not None:
            query = query.filter(condicion)
        # `roles` (la apelación) y `roles_origen` (su causa de primera instancia)
        # se SUMAN: sale la fila que calce con cualquiera de los dos.
        por_roles = [
            c for c in (
                condicion_roles_corte(CausaCorte, roles),
                condicion_roles(CausaCorte.origen_rol, CausaCorte.origen_tribunal, roles_origen),
            ) if c is not None
        ]
        if por_roles:
            query = query.filter(or_(*por_roles))
        return query

    def find_filtered(
        self,
        tipo: Optional[str] = None,
        busqueda: Optional[str] = None,
        corte: Optional[str] = None,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
        vigencia: Optional[str] = None,
        roles: Optional[list[RolCorteFiltro]] = None,
        roles_origen: Optional[list[RolFiltro]] = None,
        page: Optional[int] = None,
        limit: Optional[int] = None,
    ):
        origen_id = self._origen_de_la_cartera(fecha_desde, fecha_hasta)
        base = self._aplicar_filtros(
            self.db.query(CausaCorte).join(
                EstadoDiarioOrigen,
                CausaCorte.estado_diario_origen_id == EstadoDiarioOrigen.id,
            ),
            tipo, busqueda, corte, fecha_desde, fecha_hasta, origen_id, vigencia, roles, roles_origen,
        )
        total = (
            self._aplicar_filtros(
                self.db.query(func.count(CausaCorte.id)).join(
                    EstadoDiarioOrigen,
                    CausaCorte.estado_diario_origen_id == EstadoDiarioOrigen.id,
                ),
                tipo, busqueda, corte, fecha_desde, fecha_hasta, origen_id, vigencia, roles, roles_origen,
            ).scalar()
            or 0
        )

        query = base.options(joinedload(CausaCorte.estado_diario_origen)).order_by(
            CausaCorte.fecha_ubicacion.desc().nullslast(),
            CausaCorte.fecha_ingreso.desc().nullslast(),
            CausaCorte.id.desc(),
        )

        total_pages = 1
        pagina_actual = 1
        if limit and limit > 0:
            total_pages = max(1, math.ceil(total / limit))
            pagina_actual = max(1, min(page or 1, total_pages))
            query = query.offset((pagina_actual - 1) * limit).limit(limit)

        return query.all(), total, pagina_actual, total_pages

    def contar_por_tipo_filtrado(
        self,
        busqueda: Optional[str] = None,
        corte: Optional[str] = None,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
        vigencia: Optional[str] = None,
        roles: Optional[list[RolCorteFiltro]] = None,
        roles_origen: Optional[list[RolFiltro]] = None,
    ) -> dict[str, int]:
        """{tipo: cuántas} bajo los mismos filtros que el listado, salvo `tipo`.

        Alimenta los contadores de las pestañas: cada una cuenta lo que
        mostraría al seleccionarla, no el total de la tabla.
        """
        origen_id = self._origen_de_la_cartera(fecha_desde, fecha_hasta)
        query = self._aplicar_filtros(
            self.db.query(CausaCorte.tipo, func.count(CausaCorte.id)).join(
                EstadoDiarioOrigen,
                CausaCorte.estado_diario_origen_id == EstadoDiarioOrigen.id,
            ),
            None, busqueda, corte, fecha_desde, fecha_hasta, origen_id, vigencia, roles, roles_origen,
        )
        return {tipo: int(total or 0) for tipo, total in query.group_by(CausaCorte.tipo).all()}

    def listar_cortes(self) -> list[str]:
        """Nombres de corte presentes, para el combo del filtro."""
        query = self.db.query(CausaCorte.corte).filter(CausaCorte.corte.isnot(None))
        return sorted({fila[0].strip() for fila in query.distinct().all() if fila[0]})

    def contar_por_tipo(self) -> dict[str, int]:
        """{tipo: cuántas} en la cartera actual, para la facturación.

        Las causas de corte **no se filtran por estado**: se facturan todas las
        que estén en el archivo. Es una diferencia real con las de materia y no
        un olvido — 'Fallada' en una corte significa que se falló el recurso,
        no que la causa dejó de estar en la cartera del estudio.
        """
        origenes = self._origen_de_la_cartera(None, None)
        consulta = self.db.query(CausaCorte.tipo, func.count(CausaCorte.id)).filter(
            CausaCorte.estado_diario_origen_id.in_(origenes),
            CausaCorte.retirada_en.is_(None),
        )
        filas = (
            solo_ultima_version(consulta, CausaCorte, origenes, _claves_corte)
            .group_by(CausaCorte.tipo)
            .all()
        )
        return {tipo: int(total or 0) for tipo, total in filas}
