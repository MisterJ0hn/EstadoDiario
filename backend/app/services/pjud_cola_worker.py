"""Procesa la cola global de sincronizaciones con api-pjud (ver `PjudColaSync`).

Toma UNA fila, pide el sync, **espera a que termine** y recién entonces pasa a la
siguiente: api-pjud no soporta muchos jobs a la vez, y el aviso de que terminó es el
callback que cierra el job en `pjud_sincronizacion`.

No duplica el flujo de sync: reutiliza `_encolar_sincronizacion` del endpoint de
causas, o sea el mismo camino que "Sincronizar" (reserva del cupo, credenciales del
dueño, log de llamados, descarte de la copia del espejo). Una causa que se sincroniza
desde la cola queda indistinguible de una pedida a mano.

Qué hace con cada fila:
- la causa ya no está en la cartera / no es sincronizable / el cliente se apagó → `omitida`;
- ya hay un sync en curso, api-pjud la tiene al día o pidió esperar (409) → `omitida`;
- el abogado no tiene credenciales del OJV → `omitida`;
- el job termina bien → `listo`; termina mal o nunca avisa → reintento, y `error` al
  agotar `MAX_INTENTOS`.
"""

import logging
import re
import time
from types import SimpleNamespace
from typing import Callable, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.credenciales_pjud import credenciales_del_dueno
from app.core.database import sesion_tenant
from app.core.deps import TenantContexto
from app.models.maestra.cliente import Cliente
from app.models.maestra.pjud_cola_sync import PjudColaSync
from app.repositories.causa_corte_repository import CausaCorteRepository
from app.repositories.causa_repository import CausaRepository
from app.repositories.pjud_cola_repository import PjudColaRepository
from app.repositories.pjud_sincronizacion_repository import (
    ERROR as JOB_ERROR,
    LISTO as JOB_LISTO,
    SINCRONIZANDO,
    VENCIMIENTO,
    PjudSincronizacionRepository,
)
from app.services.causa_api_service import materia_canonica

logger = logging.getLogger(__name__)

# Cuántas veces se intenta una causa antes de dejarla en `error`.
MAX_INTENTOS = 3
# Cada cuánto se mira si el job ya terminó.
INTERVALO_ESPERA = 5.0
# Desde cuándo y cada cuánto, mientras espera, se le pregunta a api-pjud (solo lectura)
# por si el callback no llegó y la causa ya está lista. Mismos valores que usa el
# endpoint de estado.
GRACIA_RECONCILIAR = 60.0
PAUSA_RECONCILIAR = 60.0
# Una fila `en_curso` más vieja que esto es de un proceso que murió: el job más largo
# posible es `VENCIMIENTO` y el resto es margen.
COLGADA_DESPUES_DE = VENCIMIENTO * 2


class _Objetivo:
    """Lo que hace falta para sincronizar una causa de la cola."""

    def __init__(self, *, causa_id, materia, rol, tribunal, consultar, leer):
        self.causa_id = causa_id
        self.materia = materia
        self.rol = rol
        self.tribunal = tribunal
        # `consultar`: sincroniza (forzado). `leer`: solo lectura, no encola nada.
        self.consultar = consultar
        self.leer = leer


class PjudColaWorker:
    def __init__(
        self,
        db_maestra: Session,
        *,
        pausa: Callable[[float], None] = time.sleep,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        self.db = db_maestra
        self.cola = PjudColaRepository(db_maestra)
        self.jobs = PjudSincronizacionRepository(db_maestra)
        self._pausa = pausa
        self._reloj = reloj

    # ── Bucle ────────────────────────────────────────────────────────────

    def procesar_siguiente(self) -> Optional[PjudColaSync]:
        """Procesa una fila y la devuelve ya terminada (o reencolada); None si la
        cola está vacía. Nunca lanza: lo que falle queda en la fila."""
        self.cola.recuperar_colgadas(mas_viejas_que=COLGADA_DESPUES_DE, max_intentos=MAX_INTENTOS)
        fila = self.cola.tomar_siguiente()
        if fila is None:
            return None
        try:
            estado, mensaje = self._procesar(fila)
        except Exception as e:
            logger.exception("Cola PJUD: falló la fila %s", fila.id)
            self.db.rollback()
            estado, mensaje = PjudColaSync.ERROR, f"Error inesperado: {e}"
        self._cerrar(fila, estado, mensaje)
        return fila

    def procesar_todo(self, *, max_segundos: Optional[float] = None) -> int:
        """Procesa hasta vaciar la cola o hasta `max_segundos` (no corta una fila a
        la mitad: el límite se mira entre fila y fila). Devuelve cuántas filas vio."""
        inicio = self._reloj()
        vistas = 0
        while max_segundos is None or self._reloj() - inicio < max_segundos:
            if self.procesar_siguiente() is None:
                break
            vistas += 1
        return vistas

    def _cerrar(self, fila: PjudColaSync, estado: str, mensaje: Optional[str]) -> None:
        if estado == PjudColaSync.ERROR and fila.intentos < MAX_INTENTOS:
            self.cola.reintentar(fila, mensaje or "")
        else:
            self.cola.terminar(fila, estado, mensaje)
        logger.info(
            "Cola PJUD: fila %s (%s %s) → %s%s", fila.id, fila.tipo, fila.rol, fila.estado,
            f" · {mensaje}" if mensaje else "",
        )

    # ── Una fila ─────────────────────────────────────────────────────────

    def _procesar(self, fila: PjudColaSync) -> tuple[str, Optional[str]]:
        cliente = self.db.get(Cliente, fila.cliente_id)
        if (
            cliente is None or not cliente.pjud_habilitado
            or cliente.estado_aprovisionamiento != Cliente.APROV_LISTO
        ):
            return PjudColaSync.OMITIDA, "El cliente no tiene PJUD habilitado"

        try:
            respuesta = self._enviar(fila, cliente)
        except HTTPException as e:
            if e.status_code == 422:
                return PjudColaSync.OMITIDA, str(e.detail)
            return PjudColaSync.ERROR, str(e.detail)
        if respuesta is None:
            return PjudColaSync.OMITIDA, "La causa ya no está en la cartera vigente"

        if respuesta.ya_en_curso:
            return PjudColaSync.OMITIDA, "Ya había un sync en curso de esta causa"
        if respuesta.estado == "sin_credenciales":
            return PjudColaSync.OMITIDA, respuesta.mensaje or "El abogado no tiene credenciales del OJV"
        if respuesta.estado == "error":
            return PjudColaSync.ERROR, respuesta.mensaje or "api-pjud rechazó el sync"
        if respuesta.estado != "sincronizando" or not respuesta.job_id:
            # Sin job nuevo: api-pjud la tiene al día o pidió esperar entre syncs.
            return PjudColaSync.OMITIDA, respuesta.mensaje or "api-pjud no abrió un sync nuevo"

        self.cola.anotar_job(fila, respuesta.job_id)
        return self._esperar(fila, cliente, respuesta.job_id)

    def _enviar(self, fila: PjudColaSync, cliente: Cliente):
        """Pide el sync por el mismo camino que el endpoint. None si la causa ya no
        está en la cartera. Aislado para poder probar el bucle sin api-pjud."""
        # Import tardío: el módulo de endpoints importa medio sistema.
        from app.api.v1.endpoints import causas

        tenant = TenantContexto(guid=cliente.guid, cliente_id=cliente.cliente_id, usuario_id=None)
        with sesion_tenant(cliente.guid) as db:
            objetivo = self._resolver(db, fila)
            if objetivo is None:
                return None
            return causas._encolar_sincronizacion(
                self.db, tenant, db=db, causa_id=objetivo.causa_id, materia=objetivo.materia,
                rol=objetivo.rol, tribunal=objetivo.tribunal, consultar=objetivo.consultar,
            )

    def _reconciliar(self, fila: PjudColaSync, cliente: Cliente) -> Optional[str]:
        """Estado que api-pjud dice tener de la causa (solo lectura), o None."""
        with sesion_tenant(cliente.guid) as db:
            objetivo = self._resolver(db, fila)
            if objetivo is None:
                return None
            from app.services.pjud_service import PjudService

            servicio = PjudService()
            servicio.solo_lectura = True
            return objetivo.leer(servicio).get("estado")

    def _resolver(self, db: Session, fila: PjudColaSync) -> Optional[_Objetivo]:
        """La causa vigente de la cartera que corresponde a la fila, o None."""
        from app.api.v1.endpoints import causas

        if fila.tipo == PjudColaSync.TIPO_CORTE:
            causa = CausaCorteRepository(db).find_apelaciones_por_ingreso(fila.rol, fila.tribunal)
            if causa is None:
                return None
            origen = causa.estado_diario_origen
            credenciales = credenciales_del_dueno(
                db, SimpleNamespace(rut_efectivo=origen.rut if origen else None)
            )
            return _Objetivo(
                causa_id=causa.id, materia="Apelaciones",
                rol=f"{causa.rol}-{causa.era}", tribunal=causa.corte,
                consultar=lambda s: s.obtener_detalle_apelaciones(
                    causa, forzar_sincronizacion=True, credenciales_dueno=credenciales
                ),
                leer=lambda s: s.obtener_detalle_apelaciones(
                    causa, forzar_sincronizacion=False, credenciales_dueno=credenciales
                ),
            )

        causa = CausaRepository(db).find_pjud_por_rol_tribunal(fila.rol, fila.tribunal or "")
        if causa is None:
            return None
        materia = materia_canonica(causa.materia or "")
        if materia not in causas._SINCRONIZAR_POR_MATERIA:
            return None
        metodo = causas._SINCRONIZAR_POR_MATERIA[materia][0]
        credenciales = credenciales_del_dueno(db, causa)
        return _Objetivo(
            causa_id=causa.id, materia=materia, rol=causa.rol, tribunal=causa.tribunal,
            consultar=lambda s: getattr(s, metodo)(
                causa, forzar_sincronizacion=True, credenciales_dueno=credenciales
            ),
            leer=lambda s: getattr(s, metodo)(
                causa, forzar_sincronizacion=False, credenciales_dueno=credenciales
            ),
        )

    # ── Espera del callback ──────────────────────────────────────────────

    def _esperar(
        self, fila: PjudColaSync, cliente: Cliente, job_id: str
    ) -> tuple[str, Optional[str]]:
        """Espera a que el job `job_id` deje de estar `sincronizando`.

        El callback de api-pjud es lo normal. Si no llega, pasada la gracia se le
        pregunta a api-pjud (solo lectura) y si ya la tiene lista se cierra el job,
        igual que hace el endpoint de estado. Un job vencido (`VENCIMIENTO`) cuenta
        como fallo: api-pjud nunca avisó."""
        inicio = self._reloj()
        ultima_pregunta = inicio
        while True:
            self.db.expire_all()
            job = self.jobs.por_job_id(job_id)
            if job is None:
                return PjudColaSync.ERROR, f"El job {job_id} desapareció de pjud_sincronizacion"
            if job.estado == JOB_LISTO:
                return PjudColaSync.LISTO, None
            if job.estado == JOB_ERROR:
                return PjudColaSync.ERROR, job.mensaje_error or "api-pjud terminó el job con error"
            if job.estado == SINCRONIZANDO and self.jobs.vencida(job):
                return PjudColaSync.ERROR, "api-pjud no avisó que terminó (job vencido)"

            ahora = self._reloj()
            if (
                ahora - inicio >= GRACIA_RECONCILIAR
                and ahora - ultima_pregunta >= PAUSA_RECONCILIAR
            ):
                ultima_pregunta = ahora
                try:
                    if self._reconciliar(fila, cliente) == "listo":
                        self.jobs.cerrar(job_id, exito=True)
                        return PjudColaSync.LISTO, None
                except Exception:
                    logger.exception("Cola PJUD: no se pudo preguntar a api-pjud por %s", fila.rol)
                    self.db.rollback()
            self._pausa(INTERVALO_ESPERA)
