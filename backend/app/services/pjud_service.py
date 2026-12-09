"""Cliente de la API externa api-pjud.codifica.cl.

Trae el detalle procesal de una causa **Civil** directamente desde el PJUD, en
vivo, a pedido de la pantalla de la causa. No tiene nada que ver con
`movimiento.py` / `MovimientoRepository`: aquello viene de los Excel que manda
el estudio; esto se consulta por API cuando el usuario lo pide.

Solo Civil porque es lo único que la API expone hoy (`/consultar_civil`,
`/consultar_movimientos_civil`, catálogo `competencia=civil`). Si la causa es
de otra materia, se rechaza antes de llamar a nada.

El "Rol" de una causa Civil viene en el Excel como `C-10825-2026`
(tipo-rol-año) y el tribunal como su nombre completo
("23° Juzgado Civil de Santiago"); la API en cambio pide IDs numéricos de un
catálogo (`/catalogo/tribunales`), así que hay que resolver el nombre contra
ese catálogo antes de poder pedir nada.

**El scrape del proveedor es asíncrono.** La primera vez que se pide una causa,
`/consultar_civil` responde 404 (nunca vista) o `estado="Sincronizando"` sin
cuadernos, y hay que llamar antes a `/sincronizar_civil` —que solo encola un
job de Playwright y responde al instante— y esperar unos minutos. Por eso
`obtener_detalle` distingue "sincronizando" de "error": lo primero se devuelve
como un estado normal para que la pantalla muestre "Reintentar", no un 502.
"""

import functools
import json
import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import quote, urlsplit

import requests

from app.core.config import settings
from app.services.cartera_sync_service import tipo_libro_de

logger = logging.getLogger(__name__)

# Formato medido sobre la cartera real (ver ARCHITECTURE.md, cruce de
# reportes): tipo de 1 a 4 letras, rol numérico, año de 4 dígitos.
_RE_ROL_CIVIL = re.compile(r"^\s*([A-Za-zÑñ]{1,4})-(\d+)-(\d{4})\s*$")

# Penal: el RIT es solo rol-año (`1653-2023`); el tipo va aparte.
_RE_ROL_PENAL = re.compile(r"^\s*(?:[A-Za-zÑñ]{1,4}-)?(\d+)-(\d{4})\s*$")

# El catálogo de tribunales cambia poquísimo (juzgados no se crean todos los
# días); cachearlo evita pedirlo en cada clic de "ver detalle".
_CATALOGO_TTL_SEGUNDOS = 6 * 3600

# Lo que devuelve `/consultar_civil` en `estado` mientras el worker del
# proveedor todavía está scrapeando la causa.
_ESTADOS_SINCRONIZANDO = {"sincronizando", "pendiente", "en proceso", "encolada"}

# `estado` cuando el scrape del proveedor terminó mal (login al OJV fallido,
# causa que el OJV no deja ver, timeout del worker, etc.). El detalle legible va
# en `detalle_estado`.
_ESTADOS_ERROR = {"error", "fallido", "fallida", "fallo", "rechazada"}

_MENSAJE_SINCRONIZANDO = (
    "La primera consulta puede tardar varios minutos."
)

_MENSAJE_ERROR_SYNC = (
    "La sincronización de esta causa con el Poder Judicial falló. "
    "Puedes reintentarla."
)


def es_causa_no_encontrada(mensaje: Optional[str]) -> bool:
    """¿El error del job es "Causa X no encontrada en PJUD"? Es lo que dice el worker de
    api-pjud cuando la cuenta con que inició sesión ya no ve la causa; el único error
    que justifica reintentar con la credencial de otro abogado."""
    texto = (mensaje or "").lower()
    return "no encontrada" in texto and "pjud" in texto


class PjudApiError(Exception):
    """Cualquier motivo por el que no se pudo traer el detalle de una causa.

    El mensaje va en español y pensado para mostrarse tal cual en la pantalla:
    credenciales, causa que no calza con Civil, tribunal que no está en el
    catálogo, o la API misma respondiendo un error.
    """

    # Lo que se alcanzó a hacer antes de fallar (ver `_diagnostico_en_error`).
    diagnostico: Optional[str] = None


class PjudNoEncontrado(PjudApiError):
    """La API respondió 404: la causa no está (todavía) en su base.

    No es necesariamente un error: la primera vez que se pide una causa hay que
    encolar el scrape con `/sincronizar_civil` y volver a consultar más tarde.
    """


class PjudConflicto(PjudApiError):
    """La API respondió 409: ya hay una sincronización en curso para esa causa,
    o se pidió otra antes del intervalo mínimo. No es un error para el usuario:
    significa "espera"."""


def _diagnostico_en_error(metodo):
    """Si `metodo` termina en `PjudApiError`, adjunta a la excepción el
    diagnóstico acumulado hasta ahí (`self._diag`), para que el log de consultas
    muestre qué se envió aun cuando la consulta falló y no hay resultado."""

    @functools.wraps(metodo)
    def envoltura(self, *args, **kwargs):
        try:
            return metodo(self, *args, **kwargs)
        except PjudApiError as e:
            diag = getattr(self, "_diag", None)
            if diag and e.diagnostico is None:
                e.diagnostico = " · ".join(diag) + f" · FALLÓ: {e}"
            raise

    return envoltura


def _normalizar(texto: str) -> str:
    """Para comparar nombres de tribunal sin que un acento o un espacio de
    más (o un "°" vs "º") haga fallar un calce que a simple vista es el mismo
    tribunal."""
    texto = texto.strip().lower()
    reemplazos = {
        "á": "a", "é": "e", "í": "i", "ó": "o", "ú": "u", "ñ": "n",
        "°": "", "º": "", ".": "", "  ": " ",
    }
    for viejo, nuevo in reemplazos.items():
        texto = texto.replace(viejo, nuevo)
    return " ".join(texto.split())


class PjudService:
    """Un login y un catálogo compartidos por todo el proceso.

    La credencial es de la plataforma (una sola cuenta en api-pjud.codifica.cl
    para todo Estado Diario), así que el token y el catálogo se cachean a
    nivel de módulo y no por request: pedir un login nuevo por cada clic de un
    usuario sería maltratar una API que no es nuestra.
    """

    # Reentrante a propósito: `_obtener_catalogo` toma el lock y por dentro
    # `_request` llama a `_obtener_token`, que lo vuelve a tomar. Con un Lock
    # normal eso es un deadlock y la consulta se cuelga hasta que el proxy la
    # corta con un 502.
    _lock = threading.RLock()
    _token: Optional[str] = None
    _token_expira: float = 0.0
    # Catálogo de tribunales cacheado por competencia ("civil" | "familia"):
    # cada una tiene su propio árbol de cortes/tribunales en el proveedor.
    _catalogo: dict[str, list[dict]] = {}
    _catalogo_ts: dict[str, float] = {}

    def __init__(self) -> None:
        if not settings.pjud_api_activo:
            raise PjudApiError(
                "La consulta de detalle PJUD no está configurada "
                "(faltan las credenciales de api-pjud.codifica.cl)."
            )
        self._base_url = settings.PJUD_API_BASE_URL.rstrip("/")
        # `job_id` del último `sincronizar_*` que api-pjud aceptó en esta
        # instancia (None si no encoló ninguno). El endpoint lo guarda en
        # `pjud_sincronizacion` para cerrarlo cuando llegue el callback.
        self.job_id: Optional[str] = None
        # True = solo leer (`consultar_*`): `_sincronizar` no encola nada. Lo usa
        # el endpoint para mostrar los datos ya guardados de una causa cuya
        # última sincronización quedó en error, sin disparar otro job.
        self.solo_lectura: bool = False
        # `(competencia, cuerpo_causa)` de cada `sincronizar_*` que api-pjud aceptó
        # en esta instancia. El endpoint lo usa para descartar la copia del espejo.
        self.encolados: list[tuple[str, dict]] = []
        # Reserva del cupo de sync de la causa (ver `PjudSincronizacionRepository.reservar`).
        # Si el endpoint la pone, `_sincronizar` reserva ANTES de llamar a api-pjud: sin
        # eso, dos consultas simultáneas de la misma causa encolan las dos. Tiene
        # `reservar()` (None = ya hay uno en curso), `confirmar(reserva, job_id)` y
        # `liberar(reserva)`; estos dos nunca lanzan.
        self.guardia = None

    @staticmethod
    def callback_url() -> str:
        """Dirección completa de nuestro endpoint que api-pjud llama al terminar
        un `sincronizar_*`. Sale de PUBLIC_BASE_URL y no de `request.base_url`:
        detrás de nginx el request llega como `http://backend:8000`."""
        return f"{settings.PUBLIC_BASE_URL.rstrip('/')}/api/v1/causas/pjud/callback"

    # ── HTTP ──────────────────────────────────────────────────

    def _headers(self, con_token: bool = True) -> dict:
        headers = {}
        if settings.PJUD_API_CLIENT_KEY:
            headers["x-client-key"] = settings.PJUD_API_CLIENT_KEY
        if con_token:
            headers["Authorization"] = f"Bearer {self._obtener_token()}"
        return headers

    def _request(self, metodo: str, ruta: str, con_token: bool = True, **kwargs) -> dict:
        try:
            respuesta = requests.request(
                metodo,
                f"{self._base_url}{ruta}",
                headers=self._headers(con_token=con_token),
                timeout=settings.PJUD_API_TIMEOUT_SEGUNDOS,
                **kwargs,
            )
        except requests.exceptions.Timeout as e:
            raise PjudApiError("El servicio de detalle PJUD no respondió a tiempo.") from e
        except requests.exceptions.RequestException as e:
            raise PjudApiError("No se pudo conectar con el servicio de detalle PJUD.") from e

        if respuesta.status_code == 401:
            # El token pudo vencer entre que se cacheó y este request; un
            # reintento solo tras invalidar la caché evita quedar en loop si
            # las credenciales simplemente están mal.
            raise PjudApiError(
                "El servicio de detalle PJUD rechazó las credenciales configuradas."
            )
        if respuesta.status_code == 404:
            raise PjudNoEncontrado("El PJUD todavía no tiene registrada esta causa.")
        if respuesta.status_code == 409:
            raise PjudConflicto("El PJUD ya está sincronizando esta causa.")
        if respuesta.status_code >= 400:
            # El proveedor manda `{"mensaje": "Error en campo [rut]"}` en los
            # 400/422. Se propaga ese texto tal cual: es lo que dice qué campo
            # rechazó, y sin él el error queda como un genérico inútil.
            detalle_proveedor = self._mensaje_error(respuesta)
            logger.warning(
                "PJUD API %s %s -> HTTP %s: %s",
                metodo, ruta, respuesta.status_code, respuesta.text[:500],
            )
            raise PjudApiError(
                f"api-pjud respondió HTTP {respuesta.status_code}"
                + (f": {detalle_proveedor}" if detalle_proveedor else "")
            )

        try:
            return respuesta.json()
        except ValueError as e:
            raise PjudApiError("El servicio de detalle PJUD devolvió una respuesta ilegible.") from e

    def reenviar(self, ruta: str, cuerpo: dict) -> dict:
        """POST a api-pjud con el cuerpo tal cual y la respuesta JSON cruda, sin
        normalizar. Es lo que usa el espejo para sistemas externos, que esperan el
        mismo contrato del proveedor. Las credenciales del OJV (`rut`/`clave`) viajan
        solo en el request, nunca se guardan ni se escriben en el log."""
        return self._request("POST", ruta, json=cuerpo)

    @staticmethod
    def reescribir_documentos(texto: str) -> str:
        """Cambia las URLs absolutas de documentos del proveedor
        (`http(s)://<host de api-pjud>/public/...`) por las de nuestro espejo
        (`<PUBLIC_BASE_URL>/api/v1/pjud/public/...`), para que el sistema externo
        baje los PDF de nosotros y no necesite acceso a api-pjud."""
        hosts = PjudService._hosts_propios()
        if not hosts:
            return texto
        nuestra = f"{settings.PUBLIC_BASE_URL.rstrip('/')}/api/v1/pjud/public/"
        alternativa = "|".join(re.escape(h) for h in sorted(hosts))
        return re.sub(rf"https?://(?:{alternativa})(?::\d+)?/public/", nuestra, texto)

    @staticmethod
    def _mensaje_error(respuesta) -> Optional[str]:
        """El `mensaje` del cuerpo de error del proveedor, si trae uno."""
        try:
            cuerpo = respuesta.json()
        except ValueError:
            return (respuesta.text or "").strip()[:200] or None
        if isinstance(cuerpo, dict):
            return cuerpo.get("mensaje") or cuerpo.get("detail") or None
        return None

    # ── Login (cacheado a nivel de proceso) ─────────────────────

    def _obtener_token(self) -> str:
        with self._lock:
            if PjudService._token and time.monotonic() < PjudService._token_expira:
                return PjudService._token

            data = self._request(
                "POST", "/auth/login", con_token=False,
                json={"email": settings.PJUD_API_EMAIL, "password": settings.PJUD_API_PASSWORD},
            )
            token = data.get("token")
            if not token:
                raise PjudApiError("El login contra el PJUD no devolvió un token.")

            PjudService._token = token
            # `expira_en` es informativo del proveedor; se resta un margen y,
            # si no se puede interpretar, se cachea igual un rato corto en vez
            # de repetir el login en cada llamada de la misma pantalla.
            PjudService._token_expira = time.monotonic() + self._segundos_hasta_vencer(
                data.get("expira_en")
            )
            return token

    @staticmethod
    def _segundos_hasta_vencer(expira_en: Optional[str]) -> float:
        margen = 30.0
        if expira_en:
            try:
                venc = datetime.fromisoformat(expira_en.replace("Z", "+00:00"))
                if venc.tzinfo is None:
                    venc = venc.replace(tzinfo=timezone.utc)
                restante = (venc - datetime.now(timezone.utc)).total_seconds() - margen
                if restante > 0:
                    return restante
            except ValueError:
                pass
        return 300.0

    # ── Catálogo de tribunales (por competencia) ────────────────
    # `/catalogo/tribunales?competencia=<civil|laboral>` sirve para las dos.
    # Familia no tiene catálogo (esa misma ruta le da HTTP 400 "Error en campo
    # [competencia]" — su búsqueda privada filtra solo por Rit/Rol/Año, ver
    # `resolver_tribunal`/`obtener_detalle_familia`).

    def _obtener_catalogo(self, competencia: str) -> list[dict]:
        with self._lock:
            obtenido_en = PjudService._catalogo_ts.get(competencia, 0.0)
            vigente = (
                competencia in PjudService._catalogo
                and time.monotonic() - obtenido_en < _CATALOGO_TTL_SEGUNDOS
            )
            if not vigente:
                data = self._request(
                    "GET", "/catalogo/tribunales", params={"competencia": competencia},
                )
                cortes = data.get("cortes") or []
                if not cortes:
                    # Un catálogo vacío es un api-pjud sin cargar, no un dato:
                    # no se cachea, para que apenas lo carguen se vea sin
                    # esperar el TTL ni reiniciar el backend.
                    PjudService._catalogo.pop(competencia, None)
                    PjudService._catalogo_ts.pop(competencia, None)
                    raise PjudApiError(
                        f"api-pjud devolvió el catálogo de tribunales {competencia} vacío "
                        "(el servicio de detalle PJUD no tiene cargados los tribunales)."
                    )
                PjudService._catalogo[competencia] = cortes
                PjudService._catalogo_ts[competencia] = time.monotonic()
            return PjudService._catalogo.get(competencia) or []

    def catalogo_tribunales(self, competencia: str) -> list[dict]:
        """Cortes y tribunales de api-pjud de esa competencia, tal como los entrega
        `/catalogo/tribunales` (cacheados por proceso). Lo expone el espejo para que
        un sistema externo obtenga los ids que piden `consultar_*` y `sincronizar_*`."""
        return self._obtener_catalogo(competencia)

    def resolver_tribunal(
        self, nombre_tribunal: str, competencia: str = "civil"
    ) -> tuple[int, int]:
        """`(corte_id, tribunal_id)` del catálogo de esa competencia que calza
        con ese nombre."""
        objetivo = _normalizar(nombre_tribunal)
        for corte in self._obtener_catalogo(competencia):
            for tribunal in corte.get("tribunales", []):
                if _normalizar(tribunal["nombre"]) == objetivo:
                    return corte["id"], tribunal["id"]
        raise PjudApiError(
            f"El tribunal «{nombre_tribunal}» no está en el catálogo {competencia} del PJUD."
        )

    # ── Rol / RIT (`C-10825-2026`) ───────────────────────────────

    @staticmethod
    def parsear_rol_civil(rol: Optional[str]) -> tuple[str, int, int]:
        """`(tipo, rol, año)` a partir del Rol tal como lo trae el Excel.

        El RIT de una causa de Familia tiene el mismo formato tipo-rol-año, así
        que este parseo también sirve para el detalle de Familia."""
        match = _RE_ROL_CIVIL.match(rol or "")
        if not match:
            raise PjudApiError(
                f"El rol «{rol}» no tiene el formato de una causa Civil (tipo-rol-año)."
            )
        tipo, numero, anio = match.groups()
        return tipo.upper(), int(numero), int(anio)

    @staticmethod
    def parsear_rol_penal(rol: Optional[str]) -> tuple[int, int]:
        """`(rol, año)` del RIT de Penal, que viene como `1653-2023` (sin letra
        de tipo: el tipo sale de `Causa.tipo_causa`). Tolera un prefijo de
        letras (`O-1653-2023`) por si algún archivo lo trae."""
        match = _RE_ROL_PENAL.match(rol or "")
        if not match:
            raise PjudApiError(
                f"El rol «{rol}» no tiene el formato de una causa Penal (rol-año)."
            )
        return int(match.group(1)), int(match.group(2))

    # ── Flujo completo ───────────────────────────────────────────

    @staticmethod
    def _con_credenciales(cuerpo: dict, credenciales: Optional[dict]) -> dict:
        """Agrega `rut`, `clave` y `metodo_login` del abogado dueño de la causa.

        Los tres campos son opcionales en api-pjud (`consultar_*`,
        `consultar_movimientos_*` y `sincronizar_*`): sin ellos extrae desde
        consultas unificadas y no hace login. Por eso, si el dueño no tiene
        credenciales —o la causa no tiene dueño— el cuerpo va **sin** los tres
        campos, nunca con nulos o vacíos. 1 = Clave del Poder Judicial,
        2 = ClaveÚnica.

        La clave no se escribe en logs ni en el diagnóstico (ver `_cuerpo_para_log`).
        """
        if not (credenciales and credenciales.get("rut") and credenciales.get("clave")):
            return cuerpo
        return {
            **cuerpo,
            "rut": credenciales["rut"],
            "clave": credenciales["clave"],
            "metodo_login": credenciales.get("metodo_login") or 1,
        }

    def _cuerpo_para_log(self, cuerpo_causa: dict, credenciales: Optional[dict]) -> str:
        """El cuerpo que realmente viaja a api-pjud, con la `clave` tapada, para
        el diagnóstico. Sirve para compararlo campo a campo con lo que funciona
        a mano en Postman."""
        cuerpo = self._con_credenciales(cuerpo_causa, credenciales)
        if "clave" in cuerpo:
            cuerpo = {**cuerpo, "clave": "***"}
        return json.dumps(cuerpo, ensure_ascii=False, sort_keys=True)

    def _sincronizar(
        self, cuerpo_causa: dict, credenciales: Optional[dict], competencia: str = "civil"
    ) -> str:
        """Encola el scrape en el proveedor. Con credenciales del dueño de la
        causa, `/sincronizar_<competencia>` inicia sesión en el OJV como él; sin
        ellas, api-pjud igual sincroniza (ver `_con_credenciales`).

        Best-effort: un 409 (ya en curso) o cualquier otra falla acá no corta la
        pantalla. Devuelve una nota corta de qué pasó, para el log de
        diagnóstico (no se le muestra al usuario)."""
        if self.solo_lectura:
            return f"sincronizar_{competencia}: omitido (solo lectura)"
        cuerpo = {
            **self._con_credenciales(cuerpo_causa, credenciales),
            "callback_url": self.callback_url(),
        }
        ruta = f"/sincronizar_{competencia}"
        enviado = (
            f"body={self._cuerpo_para_log(cuerpo_causa, credenciales)} "
            f"callback_url={cuerpo['callback_url']}"
        )
        reserva = None
        if self.guardia is not None:
            try:
                reserva = self.guardia.reservar()
            except Exception:
                # Reservar es una mejora: si falla se envía como antes.
                logger.exception("PJUD: no se pudo reservar el sync, se envía sin reserva")
            else:
                if reserva is None:
                    return f"sincronizar_{competencia}: omitido (ya hay un sync en curso de esta causa)"
        confirmada = False
        try:
            respuesta = self._request("POST", ruta, json=cuerpo)
            self.encolados.append((competencia, dict(cuerpo_causa)))
            job_id = str((respuesta or {}).get("job_id") or "").strip() or None
            if job_id:
                self.job_id = job_id
                if reserva is not None:
                    confirmada = self.guardia.confirmar(reserva, job_id)
                return f"sincronizar_{competencia}: 200 (encolado) job_id={job_id} {enviado}"
            return f"sincronizar_{competencia}: 200 (encolado, sin job_id) {enviado}"
        except PjudConflicto:
            # Ya hay un job en curso, o se pidió otro antes del intervalo mínimo
            # del proveedor (30 min). Si esto se repite en cada intento y la
            # causa nunca queda lista, el job del proveedor está pegado o falló.
            return f"sincronizar_{competencia}: 409 (ya en curso / muy pronto) {enviado}"
        except PjudApiError as e:
            logger.warning("PJUD: %s falló, se sigue igual: %s", ruta, e)
            return f"sincronizar_{competencia}: error ({e}) {enviado}"
        finally:
            # Sin job no habrá callback que cierre la reserva: se devuelve el cupo.
            if reserva is not None and not confirmada:
                self.guardia.liberar(reserva)

    @_diagnostico_en_error
    def obtener_detalle(
        self,
        causa,
        forzar_sincronizacion: bool = False,
        cuaderno_id: Optional[int] = None,
        credenciales_dueno: Optional[dict] = None,
    ) -> dict:
        """Detalle completo de una `Causa` (materia Civil) desde el PJUD.

        Devuelve siempre un dict con `estado`:
          - `"sincronizando"`: el proveedor está scrapeando la causa. Se
            devuelve lo que ya haya expuesto (cabecera de la causa y, si hay
            cuadernos, la historia); puede venir todo vacío al principio. La
            pantalla muestra el aviso, `detalle_estado` (progreso del worker) y
            "Reintentar" por encima de esos datos parciales.
          - `"error"`: el scrape del proveedor terminó mal. `causa` viene en
            `None` y `detalle_estado` trae el motivo; la pantalla lo muestra en
            rojo.
          - `"listo"`: `causa` y las cinco secciones están pobladas.

        `detalle_estado` es el campo homónimo de `/consultar_civil`: un texto
        legible con el progreso ("Procesando cuaderno 2 de 3") o el motivo del
        fallo. Puede venir vacío.

        `credenciales_dueno`: `{"rut", "clave", "metodo_login"}` del abogado
        dueño de la causa (ver `credenciales_pjud.credenciales_del_dueno`). Van en
        `consultar_*`, movimientos y `sincronizar_*`; sin ellas se llama igual,
        sin esos campos.

        `forzar_sincronizacion` pide un scrape nuevo antes de consultar (botón
        "Actualizar desde el PJUD").

        `cuaderno_id` elige qué cuaderno traer en Historia/Notificaciones; por
        defecto, el primero.
        """
        if (causa.materia or "").strip().lower() != "civil":
            raise PjudApiError("El detalle PJUD solo está disponible para causas Civiles.")

        tipo, rol, anio = self.parsear_rol_civil(causa.rol)
        try:
            corte_id, tribunal_id = self.resolver_tribunal(causa.tribunal or "")
        except PjudApiError as e:
            # Sin el id numérico del tribunal no hay `/sincronizar_civil` ni
            # `/consultar_civil` posibles. Se devuelve como error "normal" (con
            # diagnóstico) en vez de dejar que la excepción suba pelada al
            # endpoint, que la reportaba con el mensaje genérico de un 404
            # ("causa no encontrada") y sin diagnóstico.
            return {
                "estado": "error",
                "mensaje": _MENSAJE_ERROR_SYNC,
                "detalle_estado": None,
                "ultimo_error": (
                    f"No se pudo resolver el tribunal «{causa.tribunal}» contra el "
                    f"catálogo Civil del PJUD: {e}"
                ),
                "diagnostico": (
                    f"tipo={tipo} rol={rol} anio={anio} tribunal_nombre={causa.tribunal!r} "
                    f"· resolver_tribunal(civil): {e}"
                ),
            }
        cuerpo_causa = {
            "corte": corte_id, "tribunal": tribunal_id,
            "tipo": tipo, "rol": rol, "anio": anio,
        }

        # Notas técnicas de cada paso, para el log de la consola. No se le
        # muestran al usuario; sirven para responder "¿y por qué sigue
        # sincronizando?" sin tener que abrir los logs del servidor de api-pjud.
        diag = self._diag = [f"corte={corte_id} tribunal={tribunal_id} tipo={tipo} rol={rol} anio={anio}"]
        if forzar_sincronizacion:
            diag.append("forzar=" + self._sincronizar(cuerpo_causa, credenciales_dueno))

        detalle_estado: Optional[str] = None
        ultimo_error: Optional[str] = None
        diag.append(
            "consultar_civil: body=" + self._cuerpo_para_log(cuerpo_causa, credenciales_dueno)
        )
        try:
            detalle = self._request(
                "POST", "/consultar_civil",
                json=self._con_credenciales(cuerpo_causa, credenciales_dueno),
            )["causa"]
            estado_raw = detalle.get("estado")
            detalle_estado = (detalle.get("detalle_estado") or "").strip() or None
            ultimo_error = (detalle.get("ultimo_error") or "").strip() or None
            diag.append(
                f"consultar_civil: 200 estado={estado_raw!r} "
                f"detalle_estado={detalle_estado!r} "
                f"últ.sync={detalle.get('fecha_ultima_sincronizacion')!r} "
                f"ultimo_error={ultimo_error!r} "
                f"cuadernos={len(detalle.get('cuadernos') or [])}"
            )
        except PjudNoEncontrado:
            detalle = None
            # 404 = api-pjud NUNCA creó esta causa. Si tras varios `/sincronizar`
            # sigue en 404, su worker no está tomando el job (caído, o falla el
            # login al OJV y se rinde). Revisar worker.log en el servidor de
            # api-pjud.
            diag.append("consultar_civil: 404 (api-pjud no tiene la causa)")

        estado_norm = (detalle.get("estado") or "").strip().lower() if detalle else ""

        # El scrape terminó mal: no se reintenta solo, se muestra el motivo en
        # rojo y la pantalla ofrece "Reintentar" (que fuerza un sync nuevo).
        con_error = estado_norm in _ESTADOS_ERROR
        if con_error and not (detalle or {}).get("identificador"):
            return {
                "estado": "error",
                "mensaje": _MENSAJE_ERROR_SYNC,
                "detalle_estado": detalle_estado,
                "ultimo_error": ultimo_error,
                "diagnostico": " · ".join(diag),
            }

        cuadernos = (detalle.get("cuadernos") or []) if detalle else []
        esta_sincronizando = not con_error and (
            detalle is None
            or estado_norm in _ESTADOS_SINCRONIZANDO
            or not cuadernos
        )

        # `forzar` ya disparó el sync arriba; sin `forzar` se dispara acá para
        # que el worker del proveedor siga avanzando entre reintentos.
        if esta_sincronizando and not forzar_sincronizacion:
            diag.append(self._sincronizar(cuerpo_causa, credenciales_dueno))

        # Se responde con TODO lo que el proveedor ya haya alcanzado a exponer:
        # mientras sincroniza, `/consultar_civil` va poblando primero la
        # cabecera de la causa y luego los cuadernos. El frontend muestra esos
        # datos parciales y mantiene el aviso de sincronización arriba.
        identificador = (detalle or {}).get("identificador")
        resultado: dict = {
            "estado": "error" if con_error else ("sincronizando" if esta_sincronizando else "listo"),
            "mensaje": _MENSAJE_ERROR_SYNC if con_error else (_MENSAJE_SINCRONIZANDO if esta_sincronizando else None),
            "detalle_estado": detalle_estado,
            "ultimo_error": ultimo_error,
            "diagnostico": " · ".join(diag),
            "causa": detalle if identificador else None,
            "cuaderno_consultado_id": None,
            "historia": [],
            "litigantes": [],
            "notificaciones": [],
            "escritos_resolver": [],
            "exhortos": [],
            "piezas_exhorto": [],
        }

        if cuadernos and identificador:
            cuaderno = self._elegir_cuaderno(cuadernos, cuaderno_id)
            try:
                movimientos = self._request(
                    "POST", "/consultar_movimientos_civil",
                    json=self._con_credenciales(
                        {"identificador": identificador, "cuadeno": cuaderno["id"]}, credenciales_dueno
                    ),
                )
            except PjudApiError as e:
                # Durante la sincronización los movimientos de un cuaderno
                # pueden no estar listos todavía: se devuelve la cabecera y se
                # deja la historia vacía en vez de fallar.
                if not esta_sincronizando and not con_error:
                    raise
                diag.append(f"movimientos: no disponibles aún ({e})")
                resultado["diagnostico"] = " · ".join(diag)
            else:
                historia = movimientos.get("historia") or []
                self._normalizar_documentos(historia, identificador, cuaderno["id"])
                piezas_exhorto = movimientos.get("piezas_exhorto") or []
                self._normalizar_piezas_exhorto(piezas_exhorto, identificador, cuaderno["id"])
                diag.append(
                    f"movimientos: cuaderno {cuaderno['id']}, {len(historia)} trámites"
                )
                resultado.update(
                    diagnostico=" · ".join(diag),
                    cuaderno_consultado_id=cuaderno["id"],
                    historia=historia,
                    litigantes=movimientos.get("litigantes") or [],
                    notificaciones=movimientos.get("notificaciones") or [],
                    escritos_resolver=movimientos.get("escritos_resolver") or [],
                    exhortos=movimientos.get("exhortos") or [],
                    piezas_exhorto=piezas_exhorto,
                )

        return resultado

    # ── Familia ─────────────────────────────────────────────────

    @_diagnostico_en_error
    def obtener_detalle_familia(
        self,
        causa,
        forzar_sincronizacion: bool = False,
        credenciales_dueno: Optional[dict] = None,
    ) -> dict:
        """Detalle completo de una `Causa` de materia Familia desde el PJUD.

        Mismo flujo asíncrono que `obtener_detalle` (Civil): la primera consulta
        encola el scrape (`/sincronizar_familia`) y devuelve `sincronizando`;
        `error` si el scrape del proveedor terminó mal; `listo` cuando está todo.

        Cambia respecto a Civil:
          - la sección de trámites se llama `movimientos` (no `historia`);
          - hay `materias`, `plazos` y `diligencias` en vez de `escritos_resolver`
            y `exhortos`;
          - Familia no expone cuadernos: siempre se consulta el 1;
          - NO se resuelve el tribunal contra un catálogo: la búsqueda privada de
            Familia filtra solo por Rit/Rol/Año, así que `corte` y `tribunal` se
            mandan en 0 (van en el cuerpo solo por formar parte de la clave).
        """
        if (causa.materia or "").strip().lower() != "familia":
            raise PjudApiError(
                "El detalle de Familia solo está disponible para causas de esa materia."
            )

        tipo, rol, anio = self.parsear_rol_civil(causa.rol)
        cuerpo_causa = {
            "corte": 0, "tribunal": 0,
            "tipo": tipo, "rol": rol, "anio": anio,
        }

        diag = self._diag = [f"tipo={tipo} rol={rol} anio={anio}"]
        if forzar_sincronizacion:
            diag.append(
                "forzar=" + self._sincronizar(cuerpo_causa, credenciales_dueno, "familia")
            )

        detalle_estado: Optional[str] = None
        ultimo_error: Optional[str] = None
        diag.append(
            "consultar_familia: body=" + self._cuerpo_para_log(cuerpo_causa, credenciales_dueno)
        )
        try:
            data = self._request(
                "POST", "/consultar_familia",
                json=self._con_credenciales(cuerpo_causa, credenciales_dueno),
            )
            # El proveedor devuelve la causa bajo `causa`; se tolera también que
            # venga en la raíz por si el envoltorio cambia.
            detalle = data.get("causa", data)
            estado_raw = detalle.get("estado")
            detalle_estado = (detalle.get("detalle_estado") or "").strip() or None
            ultimo_error = (detalle.get("ultimo_error") or "").strip() or None
            diag.append(
                f"consultar_familia: 200 estado={estado_raw!r} "
                f"detalle_estado={detalle_estado!r} "
                f"últ.sync={detalle.get('fecha_ultima_sincronizacion')!r} "
                f"ultimo_error={ultimo_error!r}"
            )
        except PjudNoEncontrado:
            detalle = None
            diag.append("consultar_familia: 404 (api-pjud no tiene la causa)")

        estado_norm = (detalle.get("estado") or "").strip().lower() if detalle else ""

        con_error = estado_norm in _ESTADOS_ERROR
        if con_error and not (detalle or {}).get("identificador"):
            return {
                "estado": "error",
                "mensaje": _MENSAJE_ERROR_SYNC,
                "detalle_estado": detalle_estado,
                "ultimo_error": ultimo_error,
                "diagnostico": " · ".join(diag),
            }

        # A diferencia de Civil, no se mira `cuadernos`: Familia no los expone.
        esta_sincronizando = not con_error and (
            detalle is None or estado_norm in _ESTADOS_SINCRONIZANDO
        )

        if esta_sincronizando and not forzar_sincronizacion:
            diag.append(self._sincronizar(cuerpo_causa, credenciales_dueno, "familia"))

        identificador = (detalle or {}).get("identificador")
        causa_out = detalle if identificador else None
        if causa_out is not None and "ruc" not in causa_out and "Ruc" in causa_out:
            # El proveedor manda `Ruc` con mayúscula; el schema espera `ruc`.
            causa_out["ruc"] = causa_out.get("Ruc")

        resultado: dict = {
            "estado": "error" if con_error else ("sincronizando" if esta_sincronizando else "listo"),
            "mensaje": _MENSAJE_ERROR_SYNC if con_error else (_MENSAJE_SINCRONIZANDO if esta_sincronizando else None),
            "detalle_estado": detalle_estado,
            "ultimo_error": ultimo_error,
            "diagnostico": " · ".join(diag),
            "causa": causa_out,
            "movimientos": [],
            "litigantes": [],
            "notificaciones": [],
            "materias": [],
            "plazos": [],
            "diligencias": [],
        }

        if identificador:
            try:
                mov = self._request(
                    "POST", "/consultar_movimientos_familia",
                    json=self._con_credenciales(
                        {"identificador": identificador, "cuadeno": 1}, credenciales_dueno
                    ),
                )
            except PjudApiError as e:
                # Durante la sincronización los movimientos pueden no estar
                # listos: se devuelve la cabecera y las secciones vacías.
                if not esta_sincronizando and not con_error:
                    raise
                diag.append(f"movimientos: no disponibles aún ({e})")
                resultado["diagnostico"] = " · ".join(diag)
            else:
                movimientos = mov.get("movimientos") or []
                self._normalizar_documentos_familia(movimientos, identificador)
                diag.append(f"movimientos: {len(movimientos)} trámites")
                resultado.update(
                    diagnostico=" · ".join(diag),
                    movimientos=movimientos,
                    litigantes=mov.get("litigantes") or [],
                    notificaciones=mov.get("notificaciones") or [],
                    materias=mov.get("materias") or [],
                    plazos=mov.get("plazos") or [],
                    diligencias=mov.get("diligencias") or [],
                )

        return resultado

    def _normalizar_documentos_familia(
        self, movimientos: list[dict], identificador: str
    ) -> None:
        """Como `_normalizar_documentos` pero para la forma de Familia: `doc` es
        una lista de `{"doc": url}` (sin la clave `doc2`; el certificado se
        reconoce por el sufijo `_doc2` en el nombre del archivo) y los anexos
        traen `{folio, doc, fecha, nombre_documento, observacion}`. Familia no
        tiene cuadernos, así que la URL relativa se arma contra el cuaderno 1."""
        for item in movimientos:
            item["documentos"] = [
                {"url": url, "tipo": tipo, "color": color}
                for crudo, tipo, color in self._docs_de_tramite(item.pop("doc", None))
                if (url := self._url_documento(crudo, identificador, 1))
            ]
            for anexo in item.get("anexo") or []:
                anexo["doc"] = self._url_documento(anexo.get("doc"), identificador, 1)

    @staticmethod
    def _elegir_cuaderno(cuadernos: list[dict], cuaderno_id: Optional[int]) -> dict:
        if cuaderno_id is not None:
            for c in cuadernos:
                if c.get("id") == cuaderno_id:
                    return c
        return cuadernos[0]

    def _normalizar_documentos(
        self, historia: list[dict], identificador: str, cuaderno_id: int
    ) -> None:
        """Deja en cada trámite un `documentos` usable (lista, 0-2 ítems), cada
        uno con `url` y `tipo` (`principal` | `certificado`).

        El proveedor hoy entrega `doc` como una lista `[{"doc": ...}, {"doc2": ...}]`
        —un trámite puede tener 0, 1 o 2 documentos—, con cada URL absoluta
        (`https://api-pjud.codifica.cl/public/<rol>/<cuaderno>/<archivo>.pdf`).
        Versiones anteriores lo mandaban como un solo string, o como solo el
        nombre de archivo. Se cubren los tres casos, y lo mismo para los anexos
        del trámite."""
        for item in historia:
            item["documentos"] = [
                {"url": url, "tipo": tipo, "color": color}
                for crudo, tipo, color in self._docs_de_tramite(item.pop("doc", None))
                if (url := self._url_documento(crudo, identificador, cuaderno_id))
            ]
            for anexo in item.get("anexo") or []:
                anexo["doc"] = self._url_documento(
                    anexo.get("doc"), identificador, cuaderno_id
                )

    def _normalizar_piezas_exhorto(
        self, piezas: list[dict], identificador: str, cuaderno_id: int
    ) -> None:
        """Resuelve el `doc` de cada pieza (un único string, no una lista como
        en `historia`) a URL absoluta, con el mismo criterio que
        `_url_documento`."""
        for pieza in piezas:
            pieza["doc"] = self._url_documento(pieza.get("doc"), identificador, cuaderno_id)

    @staticmethod
    def _docs_de_tramite(doc) -> list[tuple[str, str, Optional[str]]]:
        """Normaliza el `doc` de un trámite a `[(crudo, tipo, color), ...]`.

        `tipo`: `"principal"` para la clave `doc` (o un string suelto o el
        primer elemento), `"certificado"` para la clave `doc2`. `color` es el
        que el proveedor manda junto al documento (`{"doc": ..., "color": ...}`),
        o `None`: entonces el frontend pinta el primero rojo y el segundo azul.
        Acepta la forma nueva (`[{"doc": "..."}, {"doc2": "..."}]`), una lista
        de strings, o un único string (formas viejas). `None`/vacío → lista
        vacía."""
        if not doc:
            return []
        if isinstance(doc, str):
            return [(doc, "principal", None)]
        salida: list[tuple[str, str, Optional[str]]] = []
        for i, entrada in enumerate(doc):
            if isinstance(entrada, str):
                if entrada:
                    salida.append((entrada, "principal" if i == 0 else "certificado", None))
            elif isinstance(entrada, dict):
                color = entrada.get("color") or None
                if entrada.get("doc"):
                    salida.append((entrada["doc"], "principal", color))
                if entrada.get("doc2"):
                    salida.append((entrada["doc2"], "certificado", color))
        return salida

    def _url_documento(
        self, doc: Optional[str], identificador: str, cuaderno_id: int
    ) -> Optional[str]:
        if not doc:
            return None
        if doc.startswith(("http://", "https://")):
            return doc
        return (
            f"{self._base_url}/public/{quote(identificador, safe='')}/"
            f"{cuaderno_id}/{quote(doc, safe='')}"
        )

    # ── Laboral ─────────────────────────────────────────────────

    @_diagnostico_en_error
    def obtener_detalle_laboral(
        self,
        causa,
        forzar_sincronizacion: bool = False,
        credenciales_dueno: Optional[dict] = None,
    ) -> dict:
        """Detalle completo de una `Causa` de materia Laboral desde el PJUD.

        Mismo flujo asíncrono que Civil/Familia: `sincronizando` mientras el
        proveedor scrapea, `error` si el scrape terminó mal, `listo` cuando está todo.

        A diferencia de Familia (que manda `corte`/`tribunal` en 0 porque su
        búsqueda privada filtra solo por Rit/Rol/Año), Laboral SÍ necesita los
        IDs reales del catálogo del proveedor, como Civil: el árbol de
        tribunales de Laboral es propio, distinto al de Civil.

        El catálogo se pide a la misma `/catalogo/tribunales` que usa Civil,
        solo cambiando `competencia=laboral` (confirmado en vivo el
        2026-09-17; `resolver_tribunal(..., "laboral")` ya lo hace así).

        Cambia además respecto a Civil/Familia:
          - la sección de trámites se llama `movimiento` (no `historia` ni
            `movimientos`);
          - la cabecera trae `texto_demanda` (lista, con un ícono de estado
            por fila) y `audio_laboral` en vez de un único documento;
          - además de litigantes/notificaciones suma `diligencias`,
            `liquidacion`, `materias` y `escritos_pendientes`;
          - Laboral no expone cuadernos: siempre se consulta el 1.
        """
        if (causa.materia or "").strip().lower() != "laboral":
            raise PjudApiError(
                "El detalle de Laboral solo está disponible para causas de esa materia."
            )

        tipo, rol, anio = self.parsear_rol_civil(causa.rol)
        diag = self._diag = [f"tipo={tipo} rol={rol} anio={anio} tribunal_nombre={causa.tribunal!r}"]
        try:
            corte_id, tribunal_id = self.resolver_tribunal(causa.tribunal or "", "laboral")
        except PjudApiError as e:
            # No se puede seguir sin el id numérico del tribunal: sin esto no
            # hay `/sincronizar_laboral` ni `/consultar_laboral` posibles. Se
            # devuelve como error "normal" (con diagnóstico) en vez de dejar
            # que la excepción suba pelada al endpoint, que la reportaba como
            # "causa no encontrada" (el mensaje genérico de un 404) y sin
            # diagnóstico — confuso para depurar el catálogo de tribunales.
            diag.append(f"resolver_tribunal(laboral): {e}")
            return {
                "estado": "error",
                "mensaje": _MENSAJE_ERROR_SYNC,
                "detalle_estado": None,
                "ultimo_error": (
                    f"No se pudo resolver el tribunal «{causa.tribunal}» contra el "
                    f"catálogo Laboral del PJUD: {e}"
                ),
                "diagnostico": " · ".join(diag),
            }
        diag[0] = f"corte={corte_id} tribunal={tribunal_id} " + diag[0]
        cuerpo_causa = {
            "corte": corte_id, "tribunal": tribunal_id,
            "tipo": tipo, "rol": rol, "anio": anio,
        }

        if forzar_sincronizacion:
            diag.append(
                "forzar=" + self._sincronizar(cuerpo_causa, credenciales_dueno, "laboral")
            )

        detalle_estado: Optional[str] = None
        ultimo_error: Optional[str] = None
        diag.append(
            "consultar_laboral: body=" + self._cuerpo_para_log(cuerpo_causa, credenciales_dueno)
        )
        try:
            data = self._request(
                "POST", "/consultar_laboral",
                json=self._con_credenciales(cuerpo_causa, credenciales_dueno),
            )
            # Igual que Familia: se tolera que la causa venga bajo `causa` o en
            # la raíz, por si el envoltorio cambia.
            detalle = data.get("causa", data)
            estado_raw = detalle.get("estado")
            detalle_estado = (detalle.get("detalle_estado") or "").strip() or None
            ultimo_error = (detalle.get("ultimo_error") or "").strip() or None
            diag.append(
                f"consultar_laboral: 200 estado={estado_raw!r} "
                f"detalle_estado={detalle_estado!r} "
                f"últ.sync={detalle.get('fecha_ultima_sincronizacion')!r} "
                f"ultimo_error={ultimo_error!r}"
            )
        except PjudNoEncontrado:
            detalle = None
            diag.append("consultar_laboral: 404 (api-pjud no tiene la causa)")

        estado_norm = (detalle.get("estado") or "").strip().lower() if detalle else ""

        con_error = estado_norm in _ESTADOS_ERROR
        if con_error and not (detalle or {}).get("identificador"):
            return {
                "estado": "error",
                "mensaje": _MENSAJE_ERROR_SYNC,
                "detalle_estado": detalle_estado,
                "ultimo_error": ultimo_error,
                "diagnostico": " · ".join(diag),
            }

        # Como Familia, no se mira `cuadernos`: Laboral no los expone.
        esta_sincronizando = not con_error and (
            detalle is None or estado_norm in _ESTADOS_SINCRONIZANDO
        )

        if esta_sincronizando and not forzar_sincronizacion:
            diag.append(self._sincronizar(cuerpo_causa, credenciales_dueno, "laboral"))

        identificador = (detalle or {}).get("identificador")
        causa_out = detalle if identificador else None

        resultado: dict = {
            "estado": "error" if con_error else ("sincronizando" if esta_sincronizando else "listo"),
            "mensaje": _MENSAJE_ERROR_SYNC if con_error else (_MENSAJE_SINCRONIZANDO if esta_sincronizando else None),
            "detalle_estado": detalle_estado,
            "ultimo_error": ultimo_error,
            "diagnostico": " · ".join(diag),
            "causa": causa_out,
            "movimiento": [],
            "litigantes": [],
            "notificaciones": [],
            "diligencias": [],
            "liquidacion": [],
            "materias": [],
            "escritos_pendientes": [],
        }

        if identificador:
            try:
                mov = self._request(
                    "POST", "/consultar_movimientos_laboral",
                    json=self._con_credenciales(
                        {"identificador": identificador, "cuadeno": 1}, credenciales_dueno
                    ),
                )
            except PjudApiError as e:
                # Durante la sincronización el movimiento puede no estar listo
                # todavía: se devuelve la cabecera y las secciones vacías.
                if not esta_sincronizando and not con_error:
                    raise
                diag.append(f"movimiento: no disponible aún ({e})")
                resultado["diagnostico"] = " · ".join(diag)
            else:
                movimiento = mov.get("movimiento") or []
                self._normalizar_documentos_laboral(movimiento, identificador)
                diag.append(f"movimiento: {len(movimiento)} trámites")
                resultado.update(
                    diagnostico=" · ".join(diag),
                    movimiento=movimiento,
                    litigantes=mov.get("litigantes") or [],
                    notificaciones=mov.get("notificaciones") or [],
                    diligencias=mov.get("diligencias") or [],
                    liquidacion=mov.get("liquidacion") or [],
                    materias=mov.get("materias") or [],
                    escritos_pendientes=mov.get("escritos_pendientes") or [],
                )

        return resultado

    def _normalizar_documentos_laboral(
        self, movimiento: list[dict], identificador: str
    ) -> None:
        """Como `_normalizar_documentos_familia`: `doc` llega como lista de 0-2
        `{"doc": url}` y se resuelve a `documentos` con `url`/`tipo`, y el
        `doc` de cada anexo se resuelve igual que en Civil/Familia. Laboral no
        tiene cuadernos, así que la URL relativa se arma contra el cuaderno 1.

        (Sin confirmar en vivo: si el ícono "Doc." de un trámite abre un popup
        del OJV en vez de enlazar directo a un PDF, esta normalización no
        aplica y hay que revisarla — ver nota en "Solicitud Laboral.md".)"""
        for item in movimiento:
            item["documentos"] = [
                {"url": url, "tipo": tipo, "color": color}
                for crudo, tipo, color in self._docs_de_tramite(item.pop("doc", None))
                if (url := self._url_documento(crudo, identificador, 1))
            ]
            for anexo in item.get("anexo") or []:
                anexo["doc"] = self._url_documento(anexo.get("doc"), identificador, 1)

    # ── Cobranza ────────────────────────────────────────────────

    @_diagnostico_en_error
    def obtener_detalle_cobranza(
        self,
        causa,
        forzar_sincronizacion: bool = False,
        cuaderno_id: Optional[int] = None,
        credenciales_dueno: Optional[dict] = None,
    ) -> dict:
        """Detalle completo de una `Causa` de materia Cobranza desde el PJUD.

        Mismo flujo asíncrono que Civil/Familia/Laboral: `sincronizando`
        mientras el proveedor scrapea, `error` si el scrape terminó mal, `listo`
        cuando está todo.

        Como Civil (y a diferencia de Familia/Laboral), Cobranza SÍ expone
        `cuadernos` en la cabecera y necesita los IDs numéricos del catálogo
        del proveedor, con su propio árbol de tribunales
        (`/catalogo/tribunales?competencia=cobranza`, ver "Solicitud
        cobranza.md" — el archivo dice "laboral" en el cuerpo por error de
        tipeo, pero la URL que da es la de `cobranza`).

        (Sin confirmar en vivo: el ejemplo de `consultar_movimientos_cobranza`
        no muestra un parámetro de cuaderno en el request, pero la cabecera sí
        trae varios `cuadernos` como Civil; se asume el mismo contrato de
        Civil —`cuadeno: cuaderno["id"]`— hasta poder confirmarlo contra una
        causa real.)
        """
        if (causa.materia or "").strip().lower() != "cobranza":
            raise PjudApiError(
                "El detalle de Cobranza solo está disponible para causas de esa materia."
            )

        tipo, rol, anio = self.parsear_rol_civil(causa.rol)
        diag = self._diag = [f"tipo={tipo} rol={rol} anio={anio} tribunal_nombre={causa.tribunal!r}"]
        try:
            corte_id, tribunal_id = self.resolver_tribunal(causa.tribunal or "", "cobranza")
        except PjudApiError as e:
            diag.append(f"resolver_tribunal(cobranza): {e}")
            return {
                "estado": "error",
                "mensaje": _MENSAJE_ERROR_SYNC,
                "detalle_estado": None,
                "ultimo_error": (
                    f"No se pudo resolver el tribunal «{causa.tribunal}» contra el "
                    f"catálogo Cobranza del PJUD: {e}"
                ),
                "diagnostico": " · ".join(diag),
            }
        diag[0] = f"corte={corte_id} tribunal={tribunal_id} " + diag[0]
        cuerpo_causa = {
            "corte": corte_id, "tribunal": tribunal_id,
            "tipo": tipo, "rol": rol, "anio": anio,
        }

        if forzar_sincronizacion:
            diag.append(
                "forzar=" + self._sincronizar(cuerpo_causa, credenciales_dueno, "cobranza")
            )

        detalle_estado: Optional[str] = None
        ultimo_error: Optional[str] = None
        diag.append(
            "consultar_cobranza: body=" + self._cuerpo_para_log(cuerpo_causa, credenciales_dueno)
        )
        try:
            data = self._request(
                "POST", "/consultar_cobranza",
                json=self._con_credenciales(cuerpo_causa, credenciales_dueno),
            )
            # Igual que Familia/Laboral: se tolera que la causa venga bajo
            # `causa` o en la raíz, por si el envoltorio cambia.
            detalle = data.get("causa", data)
            estado_raw = detalle.get("estado")
            detalle_estado = (detalle.get("detalle_estado") or "").strip() or None
            ultimo_error = (detalle.get("ultimo_error") or "").strip() or None
            diag.append(
                f"consultar_cobranza: 200 estado={estado_raw!r} "
                f"detalle_estado={detalle_estado!r} "
                f"últ.sync={detalle.get('fecha_ultima_sincronizacion')!r} "
                f"ultimo_error={ultimo_error!r} "
                f"cuadernos={len(detalle.get('cuadernos') or [])}"
            )
        except PjudNoEncontrado:
            detalle = None
            diag.append("consultar_cobranza: 404 (api-pjud no tiene la causa)")

        estado_norm = (detalle.get("estado") or "").strip().lower() if detalle else ""

        con_error = estado_norm in _ESTADOS_ERROR
        if con_error and not (detalle or {}).get("identificador"):
            return {
                "estado": "error",
                "mensaje": _MENSAJE_ERROR_SYNC,
                "detalle_estado": detalle_estado,
                "ultimo_error": ultimo_error,
                "diagnostico": " · ".join(diag),
            }

        cuadernos = (detalle.get("cuadernos") or []) if detalle else []
        esta_sincronizando = not con_error and (
            detalle is None
            or estado_norm in _ESTADOS_SINCRONIZANDO
            or not cuadernos
        )

        if esta_sincronizando and not forzar_sincronizacion:
            diag.append(self._sincronizar(cuerpo_causa, credenciales_dueno, "cobranza"))

        # El proveedor manda `doc_demanda.ruta` en vez de `.url` (los demás
        # documentos de la cabecera sí usan `url`); se remapea acá antes de
        # construir el schema, que solo conoce `url`.
        identificador = (detalle or {}).get("identificador")
        causa_out = detalle if identificador else None
        if causa_out is not None:
            doc_demanda = causa_out.get("doc_demanda")
            if isinstance(doc_demanda, dict) and "ruta" in doc_demanda:
                doc_demanda["url"] = doc_demanda.pop("ruta")

        resultado: dict = {
            "estado": "error" if con_error else ("sincronizando" if esta_sincronizando else "listo"),
            "mensaje": _MENSAJE_ERROR_SYNC if con_error else (_MENSAJE_SINCRONIZANDO if esta_sincronizando else None),
            "detalle_estado": detalle_estado,
            "ultimo_error": ultimo_error,
            "diagnostico": " · ".join(diag),
            "causa": causa_out,
            "cuaderno_consultado_id": None,
            "historia": [],
            "litigantes": [],
            "notificaciones": [],
            "diligencias": [],
            "liquidacion": [],
        }

        if cuadernos and identificador:
            cuaderno = self._elegir_cuaderno(cuadernos, cuaderno_id)
            try:
                movimientos = self._request(
                    "POST", "/consultar_movimientos_cobranza",
                    json=self._con_credenciales(
                        {"identificador": identificador, "cuadeno": cuaderno["id"]}, credenciales_dueno
                    ),
                )
            except PjudApiError as e:
                if not esta_sincronizando and not con_error:
                    raise
                diag.append(f"historia: no disponible aún ({e})")
                resultado["diagnostico"] = " · ".join(diag)
            else:
                historia = movimientos.get("historia") or []
                self._normalizar_documentos_cobranza(historia, identificador, cuaderno["id"])
                diag.append(f"historia: cuaderno {cuaderno['id']}, {len(historia)} trámites")
                liquidacion = movimientos.get("liquidacion") or []
                # `liquidacion` es en realidad un documento (mismo criterio que
                # el "Doc." de Historia), no una glosa de texto: se resuelve a
                # URL absoluta con el mismo mecanismo.
                for li in liquidacion:
                    li["liquidacion"] = self._url_documento(
                        li.get("liquidacion"), identificador, cuaderno["id"]
                    )
                resultado.update(
                    diagnostico=" · ".join(diag),
                    cuaderno_consultado_id=cuaderno["id"],
                    historia=historia,
                    litigantes=movimientos.get("litigantes") or [],
                    notificaciones=movimientos.get("notificaciones") or [],
                    diligencias=movimientos.get("diligencias") or [],
                    liquidacion=liquidacion,
                )

        return resultado

    def _normalizar_documentos_cobranza(
        self, historia: list[dict], identificador: str, cuaderno_id: int
    ) -> None:
        """Como `_normalizar_documentos` (Civil), con dos diferencias del
        contrato de Cobranza (sin confirmar contra la API real, ver
        "Solicitud cobranza.md"):
          - la georeferencia llega en la clave `georref` (no `georeferencia`
            como en Civil/Laboral) y como lista vacía en vez de `null` cuando
            no hay; se remapea y se normaliza a `None` salvo que venga un
            objeto;
          - `descripcion_tramite` a veces llega como objeto
            (`{"descripcion": ..., "doc": {"nombre", "ruta"}}`) en vez de
            texto plano; se aplana a texto en `descripcion_tramite` y su
            documento se deja aparte en `descripcion_tramite_doc` (no se
            mezcla con `documentos`, que es la columna "Doc." del trámite):
            el frontend pinta la descripción como link a ese documento."""
        for item in historia:
            item["documentos"] = [
                {"url": url, "tipo": tipo, "color": color}
                for crudo, tipo, color in self._docs_de_tramite(item.pop("doc", None))
                if (url := self._url_documento(crudo, identificador, cuaderno_id))
            ]
            for anexo in item.get("anexo") or []:
                anexo["doc"] = self._url_documento(anexo.get("doc"), identificador, cuaderno_id)

            desc = item.get("descripcion_tramite")
            item["descripcion_tramite_doc"] = None
            if isinstance(desc, dict):
                ruta = (desc.get("doc") or {}).get("ruta")
                item["descripcion_tramite_doc"] = self._url_documento(ruta, identificador, cuaderno_id)
                item["descripcion_tramite"] = desc.get("descripcion")

            georref = item.pop("georref", None)
            item["georeferencia"] = georref if isinstance(georref, dict) else None

    # ── Penal ───────────────────────────────────────────────────

    # `tipo` del request de Penal es una palabra (no la letra del RIT): sale del
    # "Tipo Causa" del Excel (`Causa.tipo_causa`). Se canoniza contra la lista
    # del proveedor para tolerar mayúsculas/acentos ("EXTRADICION").
    _TIPOS_PENAL = ("Ordinaria", "Exhorto", "Administrativa", "Extradición", "Militar")

    @_diagnostico_en_error
    def obtener_detalle_penal(
        self,
        causa,
        forzar_sincronizacion: bool = False,
        cuaderno_id: Optional[int] = None,
        credenciales_dueno: Optional[dict] = None,
    ) -> dict:
        """Detalle completo de una `Causa` de materia Penal desde el PJUD.

        Mismo flujo asíncrono que Civil/Familia/Laboral/Cobranza
        (`sincronizando` / `error` / `listo`).

        Como Laboral y Cobranza, Penal necesita los IDs reales del catálogo
        (`/catalogo/tribunales?competencia=penal`, árbol propio). Cambia además:
          - `tipo` es una palabra ("Ordinaria", "Exhorto"...) tomada del Tipo
            Causa de la cartera, no la letra del RIT;
          - expone `cuadernos` como Civil/Cobranza: `/consultar_movimientos_penal`
            recibe `identificador` + `cuaderno` y devuelve `historia`,
            `litigantes`, `notificaciones` (con `geo`) y `Relaciones`.
        """
        if (causa.materia or "").strip().lower() != "penal":
            raise PjudApiError(
                "El detalle de Penal solo está disponible para causas de esa materia."
            )

        rol, anio = self.parsear_rol_penal(causa.rol)
        tipo = next(
            (t for t in self._TIPOS_PENAL
             if _normalizar(t) == _normalizar(getattr(causa, "tipo_causa", None) or "")),
            None,
        )
        if tipo is None:
            raise PjudApiError(
                f"El tipo de causa «{getattr(causa, 'tipo_causa', None) or ''}» de la causa "
                f"«{causa.rol}» no es uno de los del PJUD Penal "
                f"({', '.join(self._TIPOS_PENAL)})."
            )
        diag = self._diag = [
            f"tipo={tipo} rol={rol} anio={anio} tribunal_nombre={causa.tribunal!r}"
        ]
        try:
            corte_id, tribunal_id = self.resolver_tribunal(causa.tribunal or "", "penal")
        except PjudApiError as e:
            diag.append(f"resolver_tribunal(penal): {e}")
            return {
                "estado": "error",
                "mensaje": _MENSAJE_ERROR_SYNC,
                "detalle_estado": None,
                "ultimo_error": (
                    f"No se pudo resolver el tribunal «{causa.tribunal}» contra el "
                    f"catálogo Penal del PJUD: {e}"
                ),
                "diagnostico": " · ".join(diag),
            }
        diag[0] = f"corte={corte_id} tribunal={tribunal_id} " + diag[0]
        cuerpo_causa = {
            "corte": corte_id, "tribunal": tribunal_id,
            "tipo": tipo, "rol": rol, "anio": anio,
        }

        if forzar_sincronizacion:
            diag.append(
                "forzar=" + self._sincronizar(cuerpo_causa, credenciales_dueno, "penal")
            )

        detalle_estado: Optional[str] = None
        ultimo_error: Optional[str] = None
        diag.append(
            "consultar_penal: body=" + self._cuerpo_para_log(cuerpo_causa, credenciales_dueno)
        )
        try:
            data = self._request(
                "POST", "/consultar_penal",
                json=self._con_credenciales(cuerpo_causa, credenciales_dueno),
            )
            # Se tolera que la causa venga bajo `causa` o en la raíz.
            detalle = data.get("causa", data)
            estado_raw = detalle.get("estado")
            detalle_estado = (detalle.get("detalle_estado") or "").strip() or None
            ultimo_error = (detalle.get("ultimo_error") or "").strip() or None
            diag.append(
                f"consultar_penal: 200 estado={estado_raw!r} "
                f"detalle_estado={detalle_estado!r} "
                f"últ.sync={detalle.get('fecha_ultima_sincronizacion')!r} "
                f"ultimo_error={ultimo_error!r}"
            )
        except PjudNoEncontrado:
            detalle = None
            diag.append("consultar_penal: 404 (api-pjud no tiene la causa)")

        estado_norm = (detalle.get("estado") or "").strip().lower() if detalle else ""

        con_error = estado_norm in _ESTADOS_ERROR
        if con_error and not (detalle or {}).get("identificador"):
            return {
                "estado": "error",
                "mensaje": _MENSAJE_ERROR_SYNC,
                "detalle_estado": detalle_estado,
                "ultimo_error": ultimo_error,
                "diagnostico": " · ".join(diag),
            }

        cuadernos = (detalle.get("cuadernos") or []) if detalle else []
        esta_sincronizando = not con_error and (
            detalle is None
            or estado_norm in _ESTADOS_SINCRONIZANDO
            or not cuadernos
        )

        if esta_sincronizando and not forzar_sincronizacion:
            diag.append(self._sincronizar(cuerpo_causa, credenciales_dueno, "penal"))

        identificador = (detalle or {}).get("identificador")
        causa_out = self._normalizar_cabecera_penal(detalle) if identificador else None

        resultado: dict = {
            "estado": "error" if con_error else ("sincronizando" if esta_sincronizando else "listo"),
            "mensaje": _MENSAJE_ERROR_SYNC if con_error else (_MENSAJE_SINCRONIZANDO if esta_sincronizando else None),
            "detalle_estado": detalle_estado,
            "ultimo_error": ultimo_error,
            "diagnostico": " · ".join(diag),
            "causa": causa_out,
            "cuaderno_consultado_id": None,
            "historia": [],
            "litigantes": [],
            "notificaciones": [],
            "relaciones": [],
        }

        if cuadernos and identificador:
            cuaderno = self._elegir_cuaderno(cuadernos, cuaderno_id)
            try:
                mov = self._request(
                    "POST", "/consultar_movimientos_penal",
                    json=self._con_credenciales(
                        {"identificador": identificador, "cuaderno": cuaderno["id"]}, credenciales_dueno
                    ),
                )
            except PjudApiError as e:
                if not esta_sincronizando and not con_error:
                    raise
                diag.append(f"historia: no disponible aún ({e})")
                resultado["diagnostico"] = " · ".join(diag)
            else:
                historia = mov.get("historia") or []
                self._normalizar_historia_penal(historia, identificador)
                diag.append(f"historia: cuaderno {cuaderno['id']}, {len(historia)} trámites")
                resultado.update(
                    diagnostico=" · ".join(diag),
                    cuaderno_consultado_id=cuaderno["id"],
                    historia=historia,
                    litigantes=mov.get("litigantes") or [],
                    notificaciones=mov.get("notificaciones") or [],
                    # El proveedor la manda como `Relaciones` (con mayúscula).
                    relaciones=mov.get("Relaciones") or mov.get("relaciones") or [],
                )

        return resultado

    @staticmethod
    def _normalizar_cabecera_penal(detalle: dict) -> dict:
        """Deja la cabecera con las claves del schema: el proveedor puede mandar
        `rit`/`est_adm` (como los otros detalles) y `acumulada`/
        `certificado_envio` como objeto `{url}` en vez de URL suelta."""
        cab = dict(detalle)
        if not cab.get("rol") and cab.get("rit"):
            cab["rol"] = cab["rit"]
        if not cab.get("estado_adm") and cab.get("est_adm"):
            cab["estado_adm"] = cab["est_adm"]
        for clave in ("acumulada", "certificado_envio"):
            valor = cab.get(clave)
            if isinstance(valor, dict):
                cab[clave] = valor.get("url") or valor.get("ruta")
            elif not valor:
                cab[clave] = None
        return cab

    def _normalizar_historia_penal(self, historia: list[dict], identificador: str) -> None:
        """`doc` es una lista de `{"doc": url, "color": hex}` (0, 1 o varios por
        folio) y se resuelve a `documentos`, conservando el `color`; el `doc` de
        cada anexo se resuelve a URL absoluta. Penal no tiene cuadernos: la URL
        relativa se arma contra el cuaderno 1."""
        for item in historia:
            crudos = item.pop("doc", None)
            if isinstance(crudos, str):
                crudos = [{"doc": crudos}]
            documentos = []
            for entrada in crudos or []:
                if not isinstance(entrada, dict):
                    continue
                url = self._url_documento(entrada.get("doc"), identificador, 1)
                if url:
                    documentos.append({"url": url, "color": entrada.get("color")})
            item["documentos"] = documentos
            for anexo in item.get("anexo") or []:
                anexo["doc"] = self._url_documento(anexo.get("doc"), identificador, 1)

    # ── Corte de Apelaciones ────────────────────────────────────

    @_diagnostico_en_error
    def obtener_detalle_apelaciones(
        self,
        causa_corte,
        forzar_sincronizacion: bool = False,
        credenciales_dueno: Optional[dict] = None,
    ) -> dict:
        """Detalle de una `CausaCorte` de Corte de Apelaciones desde el PJUD.

        Mismo flujo asíncrono que las otras materias (`sincronizando` / `error` /
        `listo`), pero la clave de la causa es distinta y NO usa el catálogo de
        tribunales: el request es `{rol, anio, corte}` con la corte como texto
        ("C.A. de Santiago", tal cual la trae la hoja del Excel). No hay
        cuadernos: `/consultar_movimientos_apelaciones` recibe solo el
        `identificador` y devuelve `movimientos`, `liquidantes`, `exhortos` e
        `incompetencia`. Ver "solicitud apelaciones.md".
        """
        if (causa_corte.tipo or "").strip().lower() != "apelaciones":
            raise PjudApiError(
                "El detalle de Apelaciones solo está disponible para causas de Corte de Apelaciones."
            )
        numero = re.search(r"\d+", str(causa_corte.rol or ""))
        anio = re.search(r"\d{4}", str(causa_corte.era or ""))
        corte = (causa_corte.corte or "").strip()
        if not (numero and anio and corte):
            raise PjudApiError(
                f"La causa de corte «{causa_corte.rol}» no tiene rol, era y corte "
                "completos para consultar al PJUD."
            )
        cuerpo_causa = {"rol": int(numero.group()), "anio": int(anio.group()), "corte": corte}
        # api-pjud usa el caratulado para ubicar la causa en el scraping.
        caratulado = (getattr(causa_corte, "caratulado", None) or "").strip()
        if caratulado:
            cuerpo_causa["caratulado"] = caratulado
        # Tipo de libro del rol ("Civil" en "Civil-1620-2026"). Las filas cargadas
        # antes de que existiera la columna lo traen en el rol, si lo traen. Sin
        # dato no se manda la clave: un "libro" vacío haría fallar la búsqueda.
        libro = (getattr(causa_corte, "tipo_libro", None) or "").strip() or tipo_libro_de(causa_corte.rol)
        if libro:
            cuerpo_causa["libro"] = libro
        diag = self._diag = [
            f"rol={cuerpo_causa['rol']} anio={cuerpo_causa['anio']} corte={corte!r} libro={libro!r}"
        ]

        if forzar_sincronizacion:
            diag.append(
                "forzar=" + self._sincronizar(cuerpo_causa, credenciales_dueno, "apelaciones")
            )

        detalle_estado: Optional[str] = None
        ultimo_error: Optional[str] = None
        diag.append(
            "consultar_apelaciones: body=" + self._cuerpo_para_log(cuerpo_causa, credenciales_dueno)
        )
        try:
            data = self._request(
                "POST", "/consultar_apelaciones",
                json=self._con_credenciales(cuerpo_causa, credenciales_dueno),
            )
            # Se tolera que la causa venga bajo `causa` o en la raíz.
            detalle = data.get("causa", data)
            detalle_estado = (detalle.get("detalle_estado") or "").strip() or None
            ultimo_error = (detalle.get("ultimo_error") or "").strip() or None
            diag.append(
                f"consultar_apelaciones: 200 estado={detalle.get('estado')!r} "
                f"detalle_estado={detalle_estado!r} "
                f"últ.sync={detalle.get('fecha_ultima_sincronizacion')!r} "
                f"ultimo_error={ultimo_error!r}"
            )
        except PjudNoEncontrado:
            detalle = None
            diag.append("consultar_apelaciones: 404 (api-pjud no tiene la causa)")

        estado_norm = (detalle.get("estado") or "").strip().lower() if detalle else ""

        con_error = estado_norm in _ESTADOS_ERROR
        if con_error and not (detalle or {}).get("identificador"):
            return {
                "estado": "error",
                "mensaje": _MENSAJE_ERROR_SYNC,
                "detalle_estado": detalle_estado,
                "ultimo_error": ultimo_error,
                "diagnostico": " · ".join(diag),
            }

        esta_sincronizando = not con_error and (
            detalle is None or estado_norm in _ESTADOS_SINCRONIZANDO
        )

        if esta_sincronizando and not forzar_sincronizacion:
            diag.append(self._sincronizar(cuerpo_causa, credenciales_dueno, "apelaciones"))

        identificador = (detalle or {}).get("identificador")
        resultado: dict = {
            "estado": "error" if con_error else ("sincronizando" if esta_sincronizando else "listo"),
            "mensaje": _MENSAJE_ERROR_SYNC if con_error else (_MENSAJE_SINCRONIZANDO if esta_sincronizando else None),
            "detalle_estado": detalle_estado,
            "ultimo_error": ultimo_error,
            "diagnostico": " · ".join(diag),
            "causa": self._normalizar_cabecera_apelaciones(detalle, identificador) if identificador else None,
            "movimientos": [],
            "liquidantes": [],
            "exhortos": [],
            "incompetencia": [],
        }

        if identificador:
            try:
                mov = self._request(
                    "POST", "/consultar_movimientos_apelaciones",
                    json=self._con_credenciales({"identificador": identificador}, credenciales_dueno),
                )
            except PjudApiError as e:
                if not esta_sincronizando and not con_error:
                    raise
                diag.append(f"movimientos: no disponibles aún ({e})")
                resultado["diagnostico"] = " · ".join(diag)
            else:
                movimientos = mov.get("movimientos") or []
                self._normalizar_movimientos_apelaciones(movimientos, identificador)
                diag.append(f"movimientos: {len(movimientos)} trámites")
                resultado.update(
                    diagnostico=" · ".join(diag),
                    movimientos=movimientos,
                    liquidantes=mov.get("liquidantes") or [],
                    exhortos=[e for e in (mov.get("exhortos") or []) if e],
                    # El proveedor lo escribió con la errata `incompentencia`.
                    incompetencia=[
                        e for e in (mov.get("incompetencia") or mov.get("incompentencia") or []) if e
                    ],
                )

        return resultado

    def _doc_apelaciones(self, valor, identificador: str) -> Optional[dict]:
        """Un documento `{"doc": url, "color": hex}` (o la URL suelta) a
        `{"url", "color"}`; `None` si no hay documento."""
        if isinstance(valor, dict):
            url = self._url_documento(valor.get("doc") or valor.get("url"), identificador, 1)
            return {"url": url, "color": valor.get("color")} if url else None
        url = self._url_documento(valor, identificador, 1) if isinstance(valor, str) else None
        return {"url": url, "color": None} if url else None

    @staticmethod
    def _icono_apelaciones(valor) -> Optional[dict]:
        """`doc_principal` llega como un par ícono/color (`"fa-check"`,
        `"#AD5454"`); la forma exacta no está confirmada, así que se acepta
        objeto (`icono`/`color`), lista o string. Queda `{"icono", "color"}`."""
        if isinstance(valor, dict):
            icono = valor.get("icono") or valor.get("icon") or valor.get("clase")
            if icono is None:
                icono = next((v for v in valor.values() if isinstance(v, str) and v.startswith("fa")), None)
            if icono is None:
                icono = next((k for k in valor if isinstance(k, str) and k.startswith("fa")), None)
            color = valor.get("color")
            if color is None:
                color = next((v for v in valor.values() if isinstance(v, str) and v.startswith("#")), None)
            return {"icono": icono, "color": color} if (icono or color) else None
        if isinstance(valor, (list, tuple)):
            textos = [v for v in valor if isinstance(v, str)]
            if not textos:
                return None
            return {
                "icono": next((t for t in textos if not t.startswith("#")), None),
                "color": next((t for t in textos if t.startswith("#")), None),
            }
        if isinstance(valor, str) and valor:
            es_color = valor.startswith("#")
            return {"icono": None if es_color else valor, "color": valor if es_color else None}
        return None

    def _normalizar_cabecera_apelaciones(self, detalle: dict, identificador: str) -> dict:
        cab = dict(detalle)
        for clave in ("certificado_envio", "ebook"):
            cab[clave] = self._doc_apelaciones(cab.get(clave), identificador)
        cab["texto"] = [
            {
                "id": t.get("id"),
                "doc_principal": self._icono_apelaciones(t.get("doc_principal")),
                "doc": self._doc_apelaciones(t.get("doc"), identificador),
                "fecha": t.get("fecha"),
                "referencia": t.get("referencia"),
            }
            for t in cab.get("texto") or [] if isinstance(t, dict)
        ]
        cab["anexo"] = [
            {
                "id": a.get("id"),
                "doc": self._doc_apelaciones(a.get("doc"), identificador),
                "codigo": None if a.get("codigo") is None else str(a.get("codigo")),
                "tipo_documento": (a.get("tipo_documento") or "").strip() or None,
                "cantidad": None if a.get("cantidad") is None else str(a.get("cantidad")),
                "observacion_documento": a.get("observacion_documento"),
            }
            for a in cab.get("anexo") or [] if isinstance(a, dict)
        ]
        primera = cab.get("expediente_primera")
        cab["expediente_primera"] = primera if isinstance(primera, dict) and primera else None
        return cab

    def _normalizar_movimientos_apelaciones(self, movimientos: list[dict], identificador: str) -> None:
        """`doc` es una lista de `{"doc": url, "color": hex}` y se resuelve a
        `documentos`; el `doc` de cada anexo del movimiento queda como URL absoluta."""
        for item in movimientos:
            crudos = item.pop("doc", None)
            if isinstance(crudos, (str, dict)):
                crudos = [crudos]
            item["documentos"] = [
                d for d in (self._doc_apelaciones(c, identificador) for c in crudos or []) if d
            ]
            anexos = []
            for a in item.get("anexo") or []:
                if isinstance(a, dict):
                    doc = self._doc_apelaciones(a.get("doc"), identificador)
                    anexos.append({**a, "doc": doc["url"] if doc else None,
                                   "color": a.get("color") or (doc or {}).get("color")})
            item["anexo"] = anexos
            georef = item.get("georeferencia")
            item["georeferencia"] = georef if isinstance(georef, dict) and georef else None

    # ── Reenvío de un PDF al navegador ───────────────────────────

    @staticmethod
    def _hosts_propios() -> set[str]:
        """Host actual de api-pjud y los que usó antes (ver `PJUD_API_HOSTS_ANTERIORES`)."""
        hosts = {urlsplit(settings.PJUD_API_BASE_URL).hostname}
        hosts.update(h.strip() for h in settings.PJUD_API_HOSTS_ANTERIORES.split(",") if h.strip())
        hosts.discard(None)
        return hosts

    def abrir_documento(self, url: str):
        """Abre en streaming un PDF de `/public/...` del proveedor para que el
        endpoint lo reenvíe al navegador.

        El detalle deja los documentos como URLs absolutas del proveedor
        (`https://api-pjud.codifica.cl/public/<id>/<cuaderno>/<archivo>.pdf`):
        se sirven como adjunto y sin CORS, así que enlazadas directas el
        navegador las descarga o las bloquea. El frontend nos pasa esa misma
        `url`; acá se valida que apunte al **mismo host** que
        `PJUD_API_BASE_URL` y a `/public/...`, y se rehace la petición contra
        `PJUD_API_BASE_URL` (su esquema y host): el detalle a veces trae `https`
        con un certificado que no valida, mientras que la API se usa por `http`.
        Quedarse con la ruta ya validada es además lo que impide que el
        endpoint sirva de proxy abierto (SSRF).

        Devuelve la respuesta `requests` **sin consumir** (`stream=True`); el
        llamador la itera y la cierra. `PjudNoEncontrado` si el proveedor
        responde 404.
        """
        base = urlsplit(self._base_url)
        pedido = urlsplit((url or "").strip())
        if (
            pedido.scheme not in ("http", "https")
            or pedido.hostname not in self._hosts_propios()
            or not pedido.path.startswith("/public/")
            or ".." in pedido.path
        ):
            logger.warning("PJUD documento: URL rechazada por validación: %r", url)
            raise PjudApiError("La URL no corresponde a un documento del PJUD.")

        destino = f"{self._base_url}/{pedido.path.lstrip('/')}"
        if pedido.query:
            destino += f"?{pedido.query}"

        try:
            respuesta = requests.get(
                destino,
                headers=self._headers(con_token=False),
                stream=True,
                timeout=settings.PJUD_API_TIMEOUT_SEGUNDOS,
            )
        except requests.exceptions.Timeout as e:
            logger.warning("PJUD documento: timeout al pedir %s", destino)
            raise PjudApiError("El PJUD no entregó el documento a tiempo.") from e
        except requests.exceptions.RequestException as e:
            logger.warning("PJUD documento: fallo de red al pedir %s: %s", destino, e)
            raise PjudApiError("No se pudo conectar con el PJUD para traer el documento.") from e

        if respuesta.status_code == 404:
            respuesta.close()
            raise PjudNoEncontrado("El PJUD no tiene este documento.")
        if respuesta.status_code >= 400:
            estado = respuesta.status_code
            cuerpo = respuesta.text[:300]
            respuesta.close()
            logger.warning("PJUD documento: HTTP %s al pedir %s: %s", estado, destino, cuerpo)
            raise PjudApiError(f"El PJUD respondió HTTP {estado} al pedir el documento.")
        return respuesta
