"""Filtro opcional por lista de causas (`roles`) para los listados de lectura.

Lo usa un sistema externo que ya sabe qué causas le interesan (su propia
cartera) y quiere que la paginación y los totales salgan ya acotados a ellas,
en vez de traer todo y filtrar de su lado.

Cada entrada es `rol` o `rol|tribunal`. El rol solo NO identifica una causa:
`C-100-2020` existe en muchos tribunales. Con `|tribunal` la entrada calza solo
en ese tribunal; sin él, en cualquiera (compatibilidad y casos en que el
sistema externo no conoce el tribunal).

Es OPCIONAL: sin el parámetro, o vacío, el listado se comporta como siempre.
Que venga vacío NO significa "ninguna causa", significa "sin filtro".

Rol y tribunal se comparan completos, sin distinguir mayúsculas ni espacios de
borde. No es `ilike`: un rol es un identificador, y `C-12-2020` no debe traer
`C-123-2020`; y "1° Juzgado Civil de Santiago" no debe traer "... Santiago Norte".
Por lo mismo el nombre del tribunal tiene que escribirse igual que en los
archivos cargados (ver `tribunal` en las respuestas).
"""

import re

from fastapi import HTTPException, status
from sqlalchemy import and_, func, or_

# Tope de roles por request. Viajan en la URL (GET) y el límite práctico de
# cabeceras del proxy es de algunos KB; con roles de ~15 caracteres esto entra.
MAX_ROLES = 300

# Tope para los endpoints POST `/buscar`: ahí los roles viajan en el body y no
# hay límite de URL, así que una cartera completa (miles de causas) cabe.
MAX_ROLES_POST = 10000

# (rol, tribunal o None). Tribunal None = cualquier tribunal.
RolFiltro = tuple[str, str | None]


DESC_ROLES = (
    "Opcional. Causas a devolver, separadas por coma; cada una `rol` o "
    "`rol|tribunal` (ej. `C-1234-2020|1° Juzgado Civil de Santiago,C-55-2021`). "
    "Con tribunal, calza solo en ese tribunal (exacto). Sin el parámetro, no se "
    f"filtra. Máximo {MAX_ROLES}."
)


def parse_roles(
    valor: str | list[str] | None, max_roles: int = MAX_ROLES
) -> list[RolFiltro] | None:
    """`"C-1-2020|Trib A, C-2-2021"` → `[("C-1-2020", "Trib A"), ("C-2-2021", None)]`.

    Acepta también una lista de entradas (`["C-1-2020|Trib A", "C-2-2021"]`), que
    es como llegan en el body de los POST `/buscar`."""
    if not valor:
        return None
    if isinstance(valor, list):
        valor = ",".join(valor)
    roles: list[RolFiltro] = []
    vistos: set[RolFiltro] = set()
    for bruto in valor.split(","):
        rol, _, tribunal = bruto.partition("|")
        rol, tribunal = rol.strip(), tribunal.strip() or None
        if not rol:
            continue
        clave = (rol.upper(), tribunal.upper() if tribunal else None)
        if clave in vistos:
            continue
        vistos.add(clave)
        roles.append((rol, tribunal))
    if not roles:
        return None
    if len(roles) > max_roles:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Máximo {max_roles} roles por consulta",
        )
    return roles


def _norm(columna):
    return func.upper(func.trim(columna))


# `º` (ordinal, U+00BA) y `ª` (U+00AA) se escriben donde el PJUD pone `°` (grado,
# U+00B0): "30º Juzgado Civil" y "30° Juzgado Civil" son el mismo tribunal pero no el
# mismo texto, y según de dónde venga (Excel, teclado, URL) aparece una u otra.
def norm_tribunal_sql(columna):
    return func.upper(func.trim(func.replace(func.replace(columna, "º", "°"), "ª", "°")))


def norm_tribunal(valor: str) -> str:
    """Lo mismo que `norm_tribunal_sql`, del lado del valor que se busca."""
    return valor.replace("º", "°").replace("ª", "°").strip().upper()


# El nombre de una corte se compara sin tildes ni mayúsculas, y SIN depender del
# idioma de la base: con `lc_ctype = C` (como en producción) `upper()`/`lower()` de
# Postgres no tocan las letras con tilde, así que "C.A. de Valparaíso" nunca calzaba
# con el "C.A. DE VALPARAÍSO" que arma Python. Se reemplazan las tildes con `replace`
# (existe en Postgres y en SQLite) y recién ahí se pasa a minúsculas.
_TILDES = dict(zip("ÁÉÍÓÚÜÑáéíóúüñ", "AEIOUUNaeiouun"))


def norm_corte_sql(columna):
    """Columna de corte sin tildes, en minúsculas y sin espacios de borde."""
    expr = func.trim(columna)
    for con, sin in _TILDES.items():
        expr = func.replace(expr, con, sin)
    return func.lower(expr)


def norm_corte(valor: str) -> str:
    """Lo mismo que `norm_corte_sql`, del lado del valor que se busca."""
    return valor.strip().translate(str.maketrans(_TILDES)).lower()


def condicion_roles(col_rol, col_tribunal, roles: list[RolFiltro] | None):
    """Condición SQL de `roles` (OR entre entradas), o None si no hay filtro.
    Va aparte de `filtrar_por_roles` para poder combinarla con otras condiciones
    con OR."""
    if not roles:
        return None
    sin_tribunal = sorted({r.upper() for r, t in roles if t is None})
    con_tribunal = sorted(
        {(r.upper(), norm_tribunal(t)) for r, t in roles if t is not None}
    )
    condiciones = []
    if sin_tribunal:
        condiciones.append(_norm(col_rol).in_(sin_tribunal))
    if len(con_tribunal) <= _UMBRAL_CLAVES:
        for rol, tribunal in con_tribunal:
            condiciones.append(
                and_(_norm(col_rol) == rol, norm_tribunal_sql(col_tribunal) == tribunal)
            )
    elif con_tribunal:
        # Con una cartera grande (miles de pares) un OR de igualdades vuelve a
        # evaluar las funciones de normalización una vez por término y por fila,
        # y la consulta pasa de los 30 s. Con una clave `rol|tribunal` se
        # normaliza una sola vez por fila y se compara contra la lista. El rol no
        # puede traer `|` (es el separador de la entrada), así que la clave no es
        # ambigua.
        clave = _norm(col_rol) + "|" + norm_tribunal_sql(col_tribunal)
        condiciones.append(clave.in_([f"{r}|{t}" for r, t in con_tribunal]))
    return or_(*condiciones)


# Hasta este número de pares `rol|tribunal` el OR simple es igual de rápido.
_UMBRAL_CLAVES = 20


def filtrar_por_roles(query, col_rol, col_tribunal, roles: list[RolFiltro] | None):
    """Acota `query` a las causas de `roles`. `None` = sin filtro."""
    condicion = condicion_roles(col_rol, col_tribunal, roles)
    return query if condicion is None else query.filter(condicion)


# ── Causas de corte ───────────────────────────────────────
# Una causa de corte no tiene tribunal: se identifica por rol, era y corte.
# Cada entrada es `rol-era` o `rol-era|corte` (ej. `1620-2026|C.A. de Santiago`).
# La corte es opcional: sin ella la entrada calza en cualquier corte. Un libro
# antepuesto (`Civil-1620-2026`) se acepta pero se ignora.

# (libro, rol, era, corte o None); el libro ya no se filtra, siempre es None)
RolCorteFiltro = tuple[str | None, str, str, str | None]

DESC_ROLES_CORTE = (
    "Opcional. Causas a devolver, separadas por coma; cada una `rol-era` o "
    "`rol-era|corte` (ej. `1620-2026|C.A. de Santiago,55-2025`). "
    "Filtra por rol, era y corte (exactos, sin distinguir "
    "mayúsculas). Sin el parámetro, no se filtra. "
    f"Máximo {MAX_ROLES}."
)

_ENTRADA_CORTE = re.compile(r"^(?:.+?\s*-\s*)?(?P<rol>\d+)\s*-\s*(?P<era>\d{4})$")


DESC_ROLES_ORIGEN = (
    "Opcional. Causas de primera instancia (origen) de las apelaciones, `rol` o "
    "`rol|tribunal` separadas por coma. Se suma a `roles` con OR: sale la apelación "
    "que calce con cualquiera de los dos. Solo conocen su origen las apelaciones "
    "cuyo detalle PJUD ya se consultó."
)


def parse_roles_corte(
    valor: str | list[str] | None, max_roles: int = MAX_ROLES
) -> list[RolCorteFiltro] | None:
    """`"1-2020|C.A. de Temuco"` → `[(None, "1", "2020", "C.A. de Temuco")]`.
    Acepta también una lista de entradas (body de los POST `/buscar`)."""
    if not valor:
        return None
    if isinstance(valor, list):
        valor = ",".join(valor)
    filtros: list[RolCorteFiltro] = []
    vistos: set[RolCorteFiltro] = set()
    for bruto in valor.split(","):
        if not bruto.strip():
            continue
        causa, _, corte = bruto.partition("|")
        m = _ENTRADA_CORTE.match(causa.strip())
        if not m:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Causa de corte inválida: «{bruto.strip()}». Use rol-era, "
                       "p. ej. 1620-2026 (opcional |corte).",
            )
        filtro = (None, str(int(m.group("rol"))), m.group("era"), corte.strip() or None)
        clave = tuple(x.upper() if x else x for x in filtro)
        if clave in vistos:
            continue
        vistos.add(clave)
        filtros.append(filtro)
    if not filtros:
        return None
    if len(filtros) > max_roles:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Máximo {max_roles} roles por consulta",
        )
    return filtros


def condicion_roles_corte(modelo, roles: list[RolCorteFiltro] | None):
    """Condición SQL de `roles` sobre `CausaCorte`, o None si no hay filtro.

    El rol guardado puede ser solo el número (`1620`) o traer el libro
    (`Civil-1620`), según el Excel del que salió: calzan las dos formas.
    """
    if not roles:
        return None
    rol_col = _norm(modelo.rol)
    condiciones = []
    for libro, rol, era, corte in roles:
        partes = [
            or_(rol_col == rol, rol_col.like(f"%-{rol}"), rol_col.like(f"%- {rol}")),
            func.trim(modelo.era) == era,
        ]
        if libro:
            # Sin tildes, como la corte: el libro puede ser "Protección".
            partes.append(norm_corte_sql(modelo.tipo_libro) == norm_corte(libro))
        if corte:
            partes.append(norm_corte_sql(modelo.corte) == norm_corte(corte))
        condiciones.append(and_(*partes))
    return or_(*condiciones)


def filtrar_por_roles_corte(query, modelo, roles: list[RolCorteFiltro] | None):
    """Acota `query` (sobre `CausaCorte`) a las causas de `roles`. `None` = sin filtro."""
    condicion = condicion_roles_corte(modelo, roles)
    return query if condicion is None else query.filter(condicion)


def parse_roles_origen(
    valor: str | list[str] | None, max_roles: int = MAX_ROLES
) -> list[RolFiltro] | None:
    """`roles_origen`: igual que `roles` de Mis Causas (`rol` o `rol|tribunal`),
    pero el rol se guarda sin espacios en `causa_corte.origen_rol`
    (`C - 711 - 2026` → `C-711-2026`)."""
    roles = parse_roles(valor, max_roles)
    if not roles:
        return None
    return [("".join(r.split()), t) for r, t in roles]


def condicion_roles_numero_ingreso(modelo, roles: list[RolCorteFiltro] | None):
    """Igual que `condicion_roles_corte`, para las tablas que guardan el rol
    pegado en `numero_ingreso` (`Civil-1620-2026`), como `estado_diario_corte`.
    None si no hay filtro."""
    if not roles:
        return None
    ingreso = func.replace(func.upper(func.trim(modelo.numero_ingreso)), " ", "")
    condiciones = []
    for libro, rol, era, corte in roles:
        if libro:
            partes = [ingreso == f"{''.join(libro.upper().split())}-{rol}-{era}"]
        else:
            partes = [ingreso.like(f"%-{rol}-{era}")]
        if corte:
            partes.append(norm_corte_sql(modelo.corte) == norm_corte(corte))
        condiciones.append(and_(*partes))
    return or_(*condiciones)
