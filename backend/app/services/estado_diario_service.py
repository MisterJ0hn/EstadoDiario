import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundException, BadRequestException
from app.models.estado_diario import EstadoDiario
from app.models.estado_diario_agenda import EstadoDiarioAgenda
from app.models.api_llamado_estado_diario import ApiLlamadoEstadoDiario
from app.repositories.estado_diario_repository import EstadoDiarioRepository
from app.repositories.estado_diario_agenda_repository import EstadoDiarioAgendaRepository
from app.repositories.usuario_repository import UsuarioRepository
from app.repositories.api_log_repository import ApiLogRepository
from app.services import auditoria_service as auditoria
from app.services.google_calendar_service import GoogleCalendarService

logger = logging.getLogger(__name__)

# Usuario propio de un cliente de integración: solo se guarda como texto.
_USUARIO_EXTERNO = re.compile(r"[\w .@+\-]{1,100}")

# "5 min", "1 hora", "2 días"... dentro del texto de un botón de WhatsApp.
_DURACION = re.compile(
    r"\b(\d{1,4})\s*(m|mins?|minutos?|h|hrs?|horas?|d|d[ií]as?)\b", re.IGNORECASE
)
_MINUTOS_POR_UNIDAD = {"m": 1, "h": 60, "d": 1440}


def _minutos_de_postergacion(boton_texto: str, boton_payload: str) -> Optional[int]:
    """Cuántos minutos posterga un botón, o None si no hay forma de saberlo.

    Manda el texto ("Recordar en 5 min"), que es lo que la persona leyó al
    tocarlo. Cuando no se configuran payloads al enviar, Meta devuelve como
    payload ese mismo texto. Si el texto no trae una duración ("Mañana"), se usa
    el payload numérico.
    """
    minutos = sum(
        int(cantidad) * _MINUTOS_POR_UNIDAD[unidad[0].lower()]
        for cantidad, unidad in _DURACION.findall(boton_texto)
    )
    if minutos:
        return minutos
    return int(boton_payload) if boton_payload.isdigit() else None


def _describir(ed: EstadoDiario) -> str:
    """Cómo se nombra un movimiento en la bitácora.

    El id solo no sirve: quien lee la bitácora desde la consola no tiene cómo
    resolverlo a una causa. Con el ROL y el caratulado la línea se entiende sin
    abrir nada más.
    """
    partes = [p for p in (ed.rol, ed.caratulado, ed.tribunal) if p]
    if not partes:
        return f"movimiento #{ed.id}"
    return f"movimiento #{ed.id} · " + " · ".join(partes)


class EstadoDiarioService:
    def __init__(self, db: Session):
        self.db = db
        self.repo = EstadoDiarioRepository(db)
        self.agenda_repo = EstadoDiarioAgendaRepository(db)
        self.user_repo = UsuarioRepository(db)
        self.log_repo = ApiLogRepository(db)
        self.google_service = GoogleCalendarService(db)

    def _create_log(self, endpoint: str, request_data: str = "") -> ApiLlamadoEstadoDiario:
        log = ApiLlamadoEstadoDiario(
            endpoint=endpoint,
            json_request=request_data,
            fecha_registro=datetime.now(timezone.utc),
        )
        return log

    def _save_log(self, log: ApiLlamadoEstadoDiario, exito: bool, response: str = "", error: str = ""):
        log.exito = exito
        if response:
            log.json_response = response
        if error:
            log.mensaje_error = error
        self.db.add(log)
        self.db.commit()

    def get_movimientos_no_leidos(
        self,
        jurisdiccion_id: Optional[int] = None,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
        rut: Optional[str] = None,
        page: Optional[int] = None,
        limit: Optional[int] = None,
        roles: Optional[list[tuple[str, Optional[str]]]] = None,
    ):
        log = self._create_log("no-leidos", json.dumps({
            "jurisdiccion": jurisdiccion_id, "fecha_desde": fecha_desde, "fecha_hasta": fecha_hasta, "rut": rut,
            "roles": len(roles) if roles else None,
        }))
        try:
            items, total, current_page, total_pages = self.repo.find_filtered(
                jurisdiccion_id, fecha_desde, fecha_hasta, rut, None, page, limit, roles
            )
            data = [self._map_movimiento(m) for m in items]
            result = {
                "exito": True, "total": total,
                "page": current_page, "total_pages": total_pages,
                "movimientos": data,
            }
            self._save_log(log, True, json.dumps(result, default=str))
            return result
        except Exception as e:
            self._save_log(log, False, error=str(e))
            raise

    def get_movimientos_leidos(
        self,
        jurisdiccion_id: Optional[int] = None,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
        rut: Optional[str] = None,
        page: Optional[int] = None,
        limit: Optional[int] = None,
        roles: Optional[list[tuple[str, Optional[str]]]] = None,
    ):
        log = self._create_log("leidos", json.dumps({
            "jurisdiccion": jurisdiccion_id, "fecha_desde": fecha_desde, "fecha_hasta": fecha_hasta, "rut": rut,
            "roles": len(roles) if roles else None,
        }))
        try:
            items, total, current_page, total_pages = self.repo.find_filtered(
                jurisdiccion_id, fecha_desde, fecha_hasta, rut, "resuelto", page, limit, roles
            )
            data = [self._map_movimiento(m) for m in items]
            result = {
                "exito": True, "total": total,
                "page": current_page, "total_pages": total_pages,
                "movimientos": data,
            }
            self._save_log(log, True, json.dumps(result, default=str))
            return result
        except Exception as e:
            self._save_log(log, False, error=str(e))
            raise

    def get_movimientos_pendientes(
        self,
        jurisdiccion_id: Optional[int] = None,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
        rut: Optional[str] = None,
        page: Optional[int] = None,
        limit: Optional[int] = None,
        roles: Optional[list[tuple[str, Optional[str]]]] = None,
    ):
        log = self._create_log("pendientes", json.dumps({
            "jurisdiccion": jurisdiccion_id, "fecha_desde": fecha_desde, "fecha_hasta": fecha_hasta, "rut": rut,
            "roles": len(roles) if roles else None,
        }))
        try:
            items, total, current_page, total_pages = self.repo.find_filtered(
                jurisdiccion_id, fecha_desde, fecha_hasta, rut, "pendiente", page, limit, roles
            )
            data = [self._map_movimiento(m, include_pendiente=True) for m in items]
            result = {
                "exito": True, "total": total,
                "page": current_page, "total_pages": total_pages,
                "movimientos": data,
            }
            self._save_log(log, True, json.dumps(result, default=str))
            return result
        except Exception as e:
            self._save_log(log, False, error=str(e))
            raise

    def marcar_leido(
        self,
        estado_diario_id: int,
        usuario_id: Optional[int] = None,
        observacion: Optional[str] = None,
        ip: Optional[str] = None,
    ):
        """`usuario_id` es quién ejecuta la acción: queda registrado como
        autor de la resolución. No es un permiso — dentro de un estudio todos
        ven y resuelven todo.
        """
        log = self._create_log("leido")
        ed = self.repo.find_by_id(estado_diario_id)
        if not ed:
            # Mismo 404 exista o no: si el movimiento es de una jurisdicción
            # que esta persona no puede ver, un 403 confirmaría que existe.
            self._save_log(log, False, error="No encontrado")
            raise NotFoundException("Estado diario no encontrado")

        log.estado_diario_id = ed.id
        ed.leido = True
        ed.fecha_leido = datetime.now(timezone.utc)
        ed.usuario_leido_id = usuario_id
        if observacion is not None:
            observacion = observacion.strip()
            ed.observacion_resuelto = observacion or None

        # Antes del save: `registrar` no confirma, se suma a esta transacción.
        detalle = f"Resuelto {_describir(ed)}"
        if ed.observacion_resuelto:
            detalle += f" — {ed.observacion_resuelto}"
        auditoria.registrar(
            self.db, auditoria.MODULO_ESTADO_DIARIO, auditoria.ACCION_MARCAR_LEIDO,
            usuario_id=usuario_id, ip=ip, detalle=detalle,
        )
        self.repo.save()

        self._save_log(log, True, json.dumps({"exito": True}))
        return {"exito": True}

    def marcar_no_leido(
        self,
        estado_diario_id: int,
        usuario_id: Optional[int] = None,
        ip: Optional[str] = None,
    ):
        """Deshace un "resuelto": vuelve el movimiento a No Leído. Se usa desde
        la pestaña Resueltos cuando alguien se equivocó o el caso se reabre."""
        log = self._create_log("no-leido")
        ed = self.repo.find_by_id(estado_diario_id)
        if not ed:
            self._save_log(log, False, error="No encontrado")
            raise NotFoundException("Estado diario no encontrado")

        log.estado_diario_id = ed.id
        ed.leido = False
        ed.fecha_leido = None
        ed.usuario_leido_id = None
        ed.observacion_resuelto = None

        auditoria.registrar(
            self.db, auditoria.MODULO_ESTADO_DIARIO, auditoria.ACCION_MARCAR_NO_LEIDO,
            usuario_id=usuario_id, ip=ip, detalle=f"Vuelto a No Leído {_describir(ed)}",
        )
        self.repo.save()

        self._save_log(log, True, json.dumps({"exito": True}))
        return {"exito": True}

    @staticmethod
    def _parse_fecha_hora(valor: str) -> datetime:
        try:
            return datetime.strptime(valor, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return datetime.fromisoformat(valor)

    def marcar_pendiente(self, estado_diario_id: int, nivel: str, username: Optional[str] = None,
                         mensaje: Optional[str] = None, fecha_hora: Optional[str] = None,
                         notificar_whatsapp: bool = False, whatsapp_telefono: Optional[str] = None,
                         fecha_hora_whatsapp: Optional[str] = None,
                         usuario_id: Optional[int] = None, ip: Optional[str] = None,
                         integracion=None):
        """`integracion` es el usuario de la API key cuando llama una integración
        (None si es una persona): habilita `username` externo.

        `usuario_id` es quién aprieta el botón, que no siempre es el mismo
        que `username`: se puede dejar pendiente y agendarle el recordatorio a
        otra persona del estudio. En la bitácora va el primero, porque lo que
        se pregunta es quién ejecutó la acción."""
        log = self._create_log("pendiente", json.dumps({
            "nivel": nivel, "username": username, "mensaje": mensaje, "fecha_hora": fecha_hora,
            "notificar_whatsapp": notificar_whatsapp,
        }))

        ed = self.repo.find_by_id(estado_diario_id)
        if not ed:
            self._save_log(log, False, error="No encontrado")
            raise NotFoundException("Estado diario no encontrado")

        log.estado_diario_id = ed.id

        if ed.leido:
            self._save_log(log, False, error="Movimiento ya resuelto")
            raise BadRequestException(
                "El movimiento ya está resuelto; no se pueden crear recordatorios ni marcarlo pendiente"
            )

        if nivel not in ("bajo", "medio", "alto"):
            self._save_log(log, False, error="Nivel inválido")
            raise BadRequestException("El campo nivel es obligatorio y debe ser bajo, medio o alto")

        # El WhatsApp queda reservado a los pendientes urgentes: tiene costo por
        # mensaje y, sobre todo, un aviso que llega para todo deja de avisar.
        #
        # La regla se valida acá y no solo en la pantalla porque el APK de
        # Android consume esta misma API: un teléfono sin actualizar seguiría
        # mandando la combinación vieja, y el modal nuevo no lo detendría.
        # Tampoco va en el schema: `MarcarPendienteRequest` no puede expresar
        # una dependencia entre dos campos sin un validador aparte, y el resto
        # de las reglas de este flujo ya viven en este método.
        if notificar_whatsapp and nivel != "alto":
            self._save_log(log, False, error=f"WhatsApp pedido con nivel '{nivel}'")
            raise BadRequestException(
                "El aviso por WhatsApp solo está disponible en los pendientes de nivel alto"
            )

        agendar = bool(mensaje and mensaje.strip() and fecha_hora)

        if notificar_whatsapp and not agendar:
            self._save_log(log, False, error="WhatsApp requiere mensaje y fecha_hora")
            raise BadRequestException("Para notificar por WhatsApp debe indicar mensaje y fecha_hora")
        if notificar_whatsapp and not fecha_hora_whatsapp:
            self._save_log(log, False, error="Falta fecha_hora_whatsapp")
            raise BadRequestException("Indique la fecha y hora de envío del WhatsApp")

        usuario = None
        externo = None
        if agendar or username:
            if not username:
                self._save_log(log, False, error="Username requerido para agendar")
                raise BadRequestException("El campo username es obligatorio para agendar")

            if integracion is None:
                usuario = self.user_repo.find_by_usuario(username)
                if not usuario:
                    self._save_log(log, False, error="Username no existe")
                    raise BadRequestException("username no existe")
            else:
                # Una integración trae el usuario de su propio sistema, que no
                # tiene por qué existir acá. Si coincide con una persona activa
                # del estudio se enlaza como siempre; si no, queda como texto de
                # atribución. Quién actuó lo dice la API key (`integracion`),
                # nunca este valor, que no autoriza nada.
                usuario = self.user_repo.find_elegible_por_usuario(username)
                if not usuario:
                    externo = username.strip()
                    if not _USUARIO_EXTERNO.fullmatch(externo):
                        self._save_log(log, False, error="Usuario externo con formato inválido")
                        raise BadRequestException(
                            "username solo admite letras, números, espacios y . _ @ + - (máx. 100)"
                        )

        ed.pendiente = True
        ed.nivel_pendiente = nivel
        ed.fecha_pendiente = datetime.now(timezone.utc)
        ed.usuario_pendiente = usuario
        ed.usuario_pendiente_externo = externo

        agenda = None
        if agendar:
            agenda = EstadoDiarioAgenda(
                estado_diario=ed,
                detalle=mensaje.strip(),
                fecha_hora=self._parse_fecha_hora(fecha_hora),
                nivel=nivel,
                # Con usuario externo el recordatorio es de la cuenta de integración.
                usuario_registro=usuario or (integracion if externo else None),
                usuario_registro_externo=externo,
                fecha_hora_registro=datetime.now(timezone.utc),
                notificar_whatsapp=notificar_whatsapp,
                whatsapp_telefono=(whatsapp_telefono or (usuario.telefono if usuario else None))
                    if notificar_whatsapp else None,
                fecha_hora_whatsapp=self._parse_fecha_hora(fecha_hora_whatsapp)
                    if notificar_whatsapp else None,
            )
            self.db.add(agenda)

        detalle = f"Pendiente (nivel {nivel}) {_describir(ed)}"
        if agenda is not None:
            detalle += f" — recordatorio {fecha_hora}"
            if usuario is not None:
                detalle += f" para {usuario.usuario}"
        if externo:
            detalle += f" (usuario externo: {externo})"
        auditoria.registrar(
            self.db, auditoria.MODULO_ESTADO_DIARIO, auditoria.ACCION_MARCAR_PENDIENTE,
            usuario_id=usuario_id, ip=ip, detalle=detalle,
        )

        self.db.commit()

        # Sincronización con Google Calendar: best-effort, no debe romper la
        # respuesta si Google falla o el usuario no conectó su cuenta.
        if agenda is not None and usuario is not None:
            self.db.refresh(agenda)
            self.google_service.crear_o_actualizar_evento(agenda, usuario)
            self.db.commit()

        self._save_log(log, True, json.dumps({"exito": True}))
        return {"exito": True}

    def finalizar_agenda(self, agenda_id: int, marcar_resuelto: bool, current_user,
                         ip: Optional[str] = None):
        log = self._create_log("finalizar_agenda", json.dumps({
            "agenda_id": agenda_id, "marcar_resuelto": marcar_resuelto,
        }))

        agenda = self.agenda_repo.find_by_id(agenda_id)
        if not agenda:
            self._save_log(log, False, error="Agenda no encontrada")
            raise NotFoundException("Recordatorio no encontrado")

        log.estado_diario_id = agenda.estado_diario_id

        agenda.finalizado = True
        agenda.fecha_finalizacion = datetime.now(timezone.utc)
        agenda.usuario_finaliza_id = current_user.id

        if marcar_resuelto:
            # Mismo comportamiento que el botón "Resuelto" del resto de la
            # app: no se duplica lógica, solo se reutiliza. La línea de bitácora
            # la deja `marcar_leido`.
            self.marcar_leido(agenda.estado_diario_id, current_user.id, ip=ip)

        # El evento se sincroniza en el calendario de quien lo creó, no en
        # el de quien lo finaliza (puede ser un admin finalizando por otro).
        dueno = agenda.usuario_registro or current_user
        self.google_service.finalizar_evento(agenda, dueno)

        self.db.commit()
        self._save_log(log, True, json.dumps({"exito": True}))
        return {"exito": True}

    def get_calendario(self, current_user):
        agendas = self.agenda_repo.find_vigentes()

        recordatorios = [
            {
                "id": a.id,
                "estado_diario_id": a.estado_diario_id,
                "detalle": a.detalle,
                "fecha_hora": a.fecha_hora.isoformat(),
                "nivel": a.nivel,
                "usuario_registro": a.usuario_registro_externo
                    or (a.usuario_registro.usuario if a.usuario_registro else None),
                "movimiento_caratulado": a.estado_diario.caratulado if a.estado_diario else None,
                "movimiento_rol": a.estado_diario.rol if a.estado_diario else None,
                "movimiento_tribunal": a.estado_diario.tribunal if a.estado_diario else None,
            }
            for a in agendas
        ]
        return {"exito": True, "total": len(recordatorios), "recordatorios": recordatorios}

    def crear_agenda(self, estado_diario_id: int, detalle: str, fecha_hora_str: str,
                     username: Optional[str] = None):
        log = self._create_log("agenda", json.dumps({
            "detalle": detalle, "fecha_hora": fecha_hora_str, "username": username
        }))

        ed = self.repo.find_by_id(estado_diario_id)
        if not ed:
            self._save_log(log, False, error="No encontrado")
            raise NotFoundException("Estado diario no encontrado")

        log.estado_diario_id = ed.id

        try:
            fecha_hora_dt = datetime.strptime(fecha_hora_str, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            fecha_hora_dt = datetime.fromisoformat(fecha_hora_str)

        usuario = None
        if username:
            usuario = self.user_repo.find_by_usuario(username)
            if not usuario:
                self._save_log(log, False, error="Username no existe")
                raise BadRequestException("username no existe")

        agenda = EstadoDiarioAgenda(
            estado_diario=ed,
            detalle=detalle,
            fecha_hora=fecha_hora_dt,
            usuario_registro=usuario,
            fecha_hora_registro=datetime.now(timezone.utc),
        )
        self.db.add(agenda)
        self.db.commit()
        self.db.refresh(agenda)

        self._save_log(log, True, json.dumps({"exito": True, "id": agenda.id}))
        return {"exito": True, "id": agenda.id}

    def get_agendas(self, estado_diario_id: int):
        ed = self.repo.find_by_id(estado_diario_id)
        if not ed:
            raise NotFoundException("Estado diario no encontrado")

        agendas = self.agenda_repo.find_by_estado_diario(estado_diario_id)
        data = [
            {
                "id": a.id,
                "detalle": a.detalle,
                "fecha_hora": a.fecha_hora.isoformat() if a.fecha_hora else None,
                "fecha_hora_registro": a.fecha_hora_registro.isoformat() if a.fecha_hora_registro else None,
                "nivel": a.nivel,
                "finalizado": a.finalizado,
                "fecha_finalizacion": a.fecha_finalizacion.isoformat() if a.fecha_finalizacion else None,
                "notificar_whatsapp": a.notificar_whatsapp,
                "fecha_hora_whatsapp": a.fecha_hora_whatsapp.isoformat() if a.fecha_hora_whatsapp else None,
                "enviado": a.enviado,
                "fecha_envio": a.fecha_envio.isoformat() if a.fecha_envio else None,
                "google_event_id": a.google_event_id,
                "google_sync_error": a.google_sync_error,
                "usuario_registro": a.usuario_registro_externo
                    or (a.usuario_registro.usuario if a.usuario_registro else None),
            }
            for a in agendas
        ]
        return {"exito": True, "total": len(data), "agendas": data}

    def webhook_whatsapp(
        self, mensaje_id: str, boton_texto: str, boton_payload: str, crudo: Optional[dict] = None,
        canal: str = "request-wa",
    ):
        """Respuesta de botón de un recordatorio de WhatsApp (Cloud API de Meta).

        Recibe una sesión sobre la base del cliente que YA está resuelto: la
        autenticación del callback (firma X-Hub-Signature-256) y averiguar de
        qué cliente es pasan antes, en `whatsapp_webhook_service.procesar_callback`,
        porque ninguna de las dos cosas se puede hacer desde la base de un
        cliente. Acá empieza lo que sí es de este estudio.

        El mensaje original se identifica por su id (`context.id` del callback),
        que calza con EstadoDiarioAgenda.whatsapp_mensaje_id guardado al enviarlo.
        El botón "Resuelto" marca el movimiento leído; cualquier otro botón
        posterga los minutos que diga su texto o, si no dice ninguno, su payload
        (ver `_minutos_de_postergacion`).

        Nunca lanza por datos que no calzan (mensaje desconocido, botón sin
        duración): responde exito=true con el motivo, para que Meta no
        reintente indefinidamente algo que no va a cambiar. Solo un fallo real
        (por ejemplo, la base caída) propaga el error y devuelve 500.
        """
        log = self._create_log(
            canal,
            json.dumps(crudo or {"id": mensaje_id, "texto": boton_texto, "payload": boton_payload},
                       ensure_ascii=False, default=str),
        )

        try:
            if not mensaje_id:
                return self._responder_webhook(log, "Sin id del mensaje original: nada que procesar")

            agenda = self.agenda_repo.find_by_mensaje_id(mensaje_id)
            if agenda is None:
                return self._responder_webhook(
                    log, f"No hay recordatorio con el mensaje {mensaje_id}"
                )

            ed = agenda.estado_diario
            if ed is None:
                return self._responder_webhook(
                    log, f"El recordatorio {agenda.id} no tiene movimiento asociado"
                )

            log.estado_diario_id = ed.id

            if boton_texto.lower() == "resuelto":
                mensaje = self._webhook_resolver(agenda, ed)
            else:
                minutos = _minutos_de_postergacion(boton_texto, boton_payload)
                if minutos is None:
                    return self._responder_webhook(
                        log, f"El botón «{boton_texto}» no indica cuánto postergar: nada que procesar"
                    )
                mensaje = self._webhook_postergar(agenda, ed, minutos)

            return self._responder_webhook(log, mensaje)
        except Exception as e:
            logger.exception("Fallo procesando el webhook de WhatsApp")
            self.db.rollback()
            self._save_log(log, False, error=str(e))
            raise

    def _responder_webhook(self, log: ApiLlamadoEstadoDiario, mensaje: str) -> dict:
        respuesta = {"exito": True, "mensaje": mensaje}
        logger.info("Webhook WhatsApp: %s", mensaje)
        self._save_log(log, True, json.dumps(respuesta, ensure_ascii=False))
        return respuesta

    def _webhook_resolver(self, agenda: EstadoDiarioAgenda, ed: EstadoDiario) -> str:
        """Botón "Resuelto": el movimiento queda leído y el recordatorio
        finalizado, igual que el botón "Resolver" de la app. Quien responde el
        WhatsApp es el dueño del recordatorio, así que él figura como autor."""
        ahora = datetime.now(timezone.utc)

        ed.leido = True
        ed.fecha_leido = ahora
        ed.usuario_leido_id = agenda.usuario_registro_id

        agenda.finalizado = True
        agenda.fecha_finalizacion = ahora
        agenda.usuario_finaliza_id = agenda.usuario_registro_id

        if agenda.usuario_registro is not None:
            self.google_service.finalizar_evento(agenda, agenda.usuario_registro)

        # También va a la bitácora: si no, el movimiento aparecería resuelto sin
        # que nadie lo haya tocado en la aplicación. No hay IP de la persona,
        # la petición viene de Meta.
        auditoria.registrar(
            self.db, auditoria.MODULO_ESTADO_DIARIO, auditoria.ACCION_MARCAR_LEIDO,
            usuario_id=agenda.usuario_registro_id,
            detalle=f"Resuelto por WhatsApp {_describir(ed)}",
        )

        self.db.commit()
        return f"Movimiento {ed.id} resuelto desde el recordatorio {agenda.id}"

    def _webhook_postergar(self, agenda: EstadoDiarioAgenda, ed: EstadoDiario, minutos: int) -> str:
        """Cualquier otro botón posterga N minutos: se agenda un recordatorio
        nuevo copiando el original (el original ya está enviado y el job no lo
        reenvía) y se finaliza el anterior para que no queden duplicados
        vigentes en el calendario tras varias postergaciones."""
        ahora = datetime.now(timezone.utc)
        nueva_fecha = ahora + timedelta(minutes=minutos)

        nueva = EstadoDiarioAgenda(
            estado_diario=ed,
            detalle=agenda.detalle,
            fecha_hora=nueva_fecha,
            fecha_hora_registro=ahora,
            nivel=agenda.nivel,
            usuario_registro_id=agenda.usuario_registro_id,
            # Se reenvía por el mismo canal: sin esto el job de WhatsApp no lo
            # tomaría y la postergación quedaría muda.
            notificar_whatsapp=True,
            whatsapp_telefono=agenda.whatsapp_telefono,
            fecha_hora_whatsapp=nueva_fecha,
            enviado=False,
        )
        self.db.add(nueva)

        agenda.finalizado = True
        agenda.fecha_finalizacion = ahora
        agenda.usuario_finaliza_id = agenda.usuario_registro_id

        usuario = agenda.usuario_registro
        if usuario is not None:
            self.google_service.finalizar_evento(agenda, usuario)

        self.db.commit()

        # Google Calendar es best-effort: si falla, el recordatorio ya quedó
        # guardado y el error se registra en la propia agenda.
        if usuario is not None:
            self.db.refresh(nueva)
            self.google_service.crear_o_actualizar_evento(nueva, usuario)
            self.db.commit()

        return (
            f"Recordatorio {agenda.id} postergado {minutos} minutos "
            f"(nuevo recordatorio {nueva.id} para {nueva_fecha.isoformat()})"
        )

    def get_movimiento_detalle(self, estado_diario_id: int):
        ed = self.repo.find_by_id(estado_diario_id)
        if not ed:
            raise NotFoundException("Estado diario no encontrado")
        return {"exito": True, "movimiento": self._map_movimiento(ed, include_pendiente=True)}

    def _map_movimiento(self, m: EstadoDiario, include_pendiente: bool = False) -> dict:
        data = {
            "id": m.id,
            "jurisdiccion": m.jurisdiccion.nombre if m.jurisdiccion else None,
            "jurisdiccion_id": m.jurisdiccion_id,
            "rol": m.rol,
            "rol_unico": m.rol_unico,
            "fecha_ingreso": m.fecha_ingreso.isoformat() if m.fecha_ingreso else None,
            "caratulado": m.caratulado,
            "tribunal": m.tribunal,
            "estado": m.estado,
            "tipo_causa": m.tipo_causa,
            "ubicacion": m.ubicacion,
            "fecha_ubicacion": m.fecha_ubicacion.isoformat() if m.fecha_ubicacion else None,
            "corte": m.corte,
            "leido": m.leido,
            "fecha_leido": m.fecha_leido.isoformat() if m.fecha_leido else None,
            "observacion_resuelto": m.observacion_resuelto,
            "pendiente": m.pendiente,
            "rut": m.estado_diario_origen.rut if m.estado_diario_origen else None,
            "fecha_estado_diario": m.estado_diario_origen.fecha.isoformat() if m.estado_diario_origen and m.estado_diario_origen.fecha else None,
        }
        if include_pendiente:
            data["nivel_pendiente"] = m.nivel_pendiente
            data["fecha_pendiente"] = m.fecha_pendiente.isoformat() if m.fecha_pendiente else None
            data["usuario_pendiente"] = m.usuario_pendiente_externo or (
                m.usuario_pendiente.usuario if m.usuario_pendiente else None)
        return data
