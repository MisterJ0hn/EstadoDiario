"""Escritura del registro de mensajes de WhatsApp (`whatsapp_log`).

**Nada de lo que hay acá puede botar un envío ni un webhook.** El registro es para
mirar; el circuito es el que avisa al abogado. Por eso cada función usa su PROPIA
sesión sobre la base principal —un INSERT fallido no contamina la transacción de
quien llama— y se traga cualquier excepción dejándola en el log de la aplicación.

La sesión propia además confirma en el acto, y eso importa: Meta avisa "entregado"
un segundo después de enviar, y si la fila esperara al commit del final del lote
ese aviso no encontraría a quién actualizar.
"""

import functools
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.exc import IntegrityError

from app.core.database import SesionMaestra
from app.models.maestra.whatsapp_envio import WhatsappEnvio
from app.models.maestra.whatsapp_log import WhatsappLog
from app.repositories.whatsapp_log_repository import WhatsappLogRepository

logger = logging.getLogger(__name__)

# Ventana de conversación de WhatsApp: el texto libre que llega dentro de ella se
# atribuye al estudio que escribió, si fue uno solo.
VENTANA_CONVERSACION = timedelta(hours=24)

# Desde qué estados se puede pasar a cada uno. Los avisos llegan desordenados y
# repetidos: un "entregado" atrasado no puede pisar un "leído".
_DESDE = {
    WhatsappLog.ESTADO_ENTREGADO: (WhatsappLog.ESTADO_ENVIADO,),
    WhatsappLog.ESTADO_LEIDO: (WhatsappLog.ESTADO_ENVIADO, WhatsappLog.ESTADO_ENTREGADO),
    WhatsappLog.ESTADO_FALLIDO: (WhatsappLog.ESTADO_ENVIADO,),
}


def _solo_registro(funcion):
    """Con sesión propia, y sin dejar escapar ningún error."""

    @functools.wraps(funcion)
    def envoltura(*args, **kwargs) -> None:
        db = None
        try:
            db = SesionMaestra()
            funcion(db, *args, **kwargs)
        except IntegrityError:
            # `mensaje_id` es único: dos entregas simultáneas del mismo callback.
            db.rollback()
            logger.info("Mensaje de WhatsApp ya registrado")
        except Exception:
            logger.exception("No se pudo registrar el mensaje de WhatsApp (%s)", funcion.__name__)
        finally:
            if db is not None:
                db.close()

    return envoltura


def _digitos(numero: Optional[str]) -> str:
    return re.sub(r"\D", "", numero or "")[:30]


def _corto(texto: Optional[str], largo: int) -> Optional[str]:
    return str(texto)[:largo] if texto else None


@_solo_registro
def registrar_envio(
    db, *, proveedor: str, cliente_id: int, agenda_id: int, numero: str,
    contacto: Optional[str], rol: Optional[str], texto: str, mensaje_id: str,
) -> None:
    """El proveedor aceptó el mensaje. Si llegó o no, lo dirá `actualizar_estado`."""
    db.add(WhatsappLog(
        proveedor=proveedor,
        tipo=WhatsappLog.TIPO_ENVIADO,
        estado=WhatsappLog.ESTADO_ENVIADO,
        cliente_id=cliente_id,
        agenda_id=agenda_id,
        numero=_digitos(numero),
        contacto=_corto(contacto, 255),
        rol=_corto(rol, 100),
        texto=texto,
        mensaje_id=mensaje_id,
    ))
    db.commit()


@_solo_registro
def registrar_error_envio(
    db, *, proveedor: str, cliente_id: int, agenda_id: int, numero: Optional[str],
    contacto: Optional[str], rol: Optional[str], texto: str, codigo: str, motivo: str,
) -> None:
    """El mensaje no salió. El mismo error del mismo recordatorio en el mismo día
    suma un intento en vez de otra fila."""
    codigo = str(codigo)[:20]
    ahora = datetime.now(timezone.utc)
    previo = WhatsappLogRepository(db).error_de_hoy(
        cliente_id=cliente_id, agenda_id=agenda_id, codigo=codigo
    )
    if previo is not None:
        previo.intentos = (previo.intentos or 1) + 1
        previo.error_motivo = motivo
        previo.fecha_actualizacion = ahora
    else:
        db.add(WhatsappLog(
            proveedor=proveedor,
            tipo=WhatsappLog.TIPO_ERRONEO,
            estado=WhatsappLog.ESTADO_FALLIDO,
            cliente_id=cliente_id,
            agenda_id=agenda_id,
            numero=_digitos(numero),
            contacto=_corto(contacto, 255),
            rol=_corto(rol, 100),
            texto=texto,
            error_codigo=codigo,
            error_motivo=motivo,
            fecha_actualizacion=ahora,
        ))
    db.commit()


@_solo_registro
def registrar_recibido(
    db, *, proveedor: str, numero: str, texto: str, mensaje_id: str,
    responde_a: Optional[str] = None, contacto: Optional[str] = None,
    fecha_hora: Optional[datetime] = None,
) -> None:
    """Alguien nos escribió o tocó un botón."""
    repo = WhatsappLogRepository(db)
    if not mensaje_id or repo.por_mensaje_id(mensaje_id) is not None:
        return  # sin id no hay cómo distinguirlo de un reintento del proveedor

    numero = _digitos(numero)
    original = repo.por_mensaje_id(responde_a) if responde_a else None
    cliente_id = _cliente_del_recibido(db, repo, numero, responde_a, original)
    # Como lo llama el estudio, antes que el nombre que la persona se puso.
    conocido = repo.contacto_de(cliente_id, numero) if cliente_id is not None else None
    db.add(WhatsappLog(
        proveedor=proveedor,
        tipo=WhatsappLog.TIPO_RECIBIDO,
        cliente_id=cliente_id,
        agenda_id=original.agenda_id if original else None,
        rol=original.rol if original else None,
        numero=numero,
        contacto=_corto(conocido or contacto, 255),
        texto=texto,
        mensaje_id=mensaje_id,
        responde_a=responde_a or None,
        fecha_hora=fecha_hora or datetime.now(timezone.utc),
    ))
    db.commit()


def _cliente_del_recibido(
    db, repo: WhatsappLogRepository, numero: str, responde_a: Optional[str],
    original: Optional[WhatsappLog],
) -> Optional[int]:
    """De qué estudio es un mensaje entrante, o None si no hay certeza.

    El número emisor es el mismo para todos, así que un texto suelto no dice a
    quién le habla. Ante la duda queda sin estudio y solo lo ve la consola:
    mostrárselo al estudio equivocado sería filtrar datos de otro.
    """
    if original is not None:
        return original.cliente_id
    if responde_a:
        # Enviado antes de que existiera este registro.
        envio = (
            db.query(WhatsappEnvio)
            .filter(WhatsappEnvio.mensaje_id == responde_a)
            .order_by(WhatsappEnvio.id.desc())
            .first()
        )
        if envio is not None:
            return envio.cliente_id
    if not numero:
        return None
    candidatos = repo.clientes_que_escribieron(
        numero, datetime.now(timezone.utc) - VENTANA_CONVERSACION
    )
    return candidatos[0] if len(candidatos) == 1 else None


@_solo_registro
def actualizar_estado(
    db, mensaje_id: str, estado: str, *,
    codigo: Optional[str] = None, motivo: Optional[str] = None,
) -> None:
    """Aviso de entrega. Un mensaje que no está registrado se ignora.

    Va como un solo UPDATE condicionado y no leyendo la fila primero: "entregado"
    y "leído" pueden llegar a la vez en dos peticiones.
    """
    desde = _DESDE.get(estado)
    if not mensaje_id or desde is None:
        return
    cambios = {
        WhatsappLog.estado: estado,
        WhatsappLog.fecha_actualizacion: datetime.now(timezone.utc),
    }
    if estado == WhatsappLog.ESTADO_FALLIDO:
        cambios.update({
            WhatsappLog.tipo: WhatsappLog.TIPO_ERRONEO,
            WhatsappLog.error_codigo: _corto(codigo, 20) or "otro",
            WhatsappLog.error_motivo: motivo or "El proveedor no pudo entregar el mensaje",
        })
    db.query(WhatsappLog).filter(
        WhatsappLog.mensaje_id == mensaje_id, WhatsappLog.estado.in_(desde)
    ).update(cambios, synchronize_session=False)
    db.commit()
