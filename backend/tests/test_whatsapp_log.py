"""Registro de mensajes de WhatsApp: qué se escribe, cómo se filtra y quién lo ve.

Usa SQLite en memoria. Lo único de PostgreSQL que necesita la consulta del gráfico
es `timezone(zona, fecha)`, que acá se registra como función de Python.
"""

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.crypto import cifrar
from app.models.maestra.cliente import Cliente
from app.models.maestra.whatsapp_envio import WhatsappEnvio
from app.models.maestra.whatsapp_log import WhatsappLog
from app.repositories.whatsapp_log_repository import FiltroWhatsapp, WhatsappLogRepository
from app.services import (
    twilio_webhook_service,
    whatsapp_log_service,
    whatsapp_proveedores,
    whatsapp_webhook_service,
)
from app.services.whatsapp_consulta_service import (
    WhatsappConsultaService,
    filtros_de_la_peticion,
)
from app.services.whatsapp_service import WhatsappService

NUMERO = "56911111111"


def _timezone(zona, valor):
    utc = datetime.fromisoformat(valor).replace(tzinfo=timezone.utc)
    return utc.astimezone(ZoneInfo(zona)).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture()
def Sesion():
    engine = create_engine(
        "sqlite:///:memory:", poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    event.listen(
        engine, "connect", lambda con, _: con.create_function("timezone", 2, _timezone)
    )
    WhatsappLog.metadata.create_all(
        bind=engine,
        tables=[Cliente.__table__, WhatsappEnvio.__table__, WhatsappLog.__table__],
    )
    fabrica = sessionmaker(bind=engine, autoflush=False)
    with patch.object(whatsapp_log_service, "SesionMaestra", fabrica):
        yield fabrica


@pytest.fixture()
def db(Sesion):
    sesion = Sesion()
    yield sesion
    sesion.close()


def _enviar(mensaje_id="wamid.1", cliente_id=1, **cambios):
    datos = dict(
        proveedor="meta", cliente_id=cliente_id, agenda_id=10, numero="+56 9 1111 1111",
        contacto="Ana Pérez", rol="C-1-2026", texto="Recordatorio", mensaje_id=mensaje_id,
    )
    whatsapp_log_service.registrar_envio(**{**datos, **cambios})


def _fallar(**cambios):
    datos = dict(
        proveedor="meta", cliente_id=1, agenda_id=10, numero=NUMERO, contacto=None,
        rol="C-1-2026", texto="Recordatorio", codigo="131037", motivo="Nombre sin aprobar",
    )
    whatsapp_log_service.registrar_error_envio(**{**datos, **cambios})


def _recibir(mensaje_id="wamid.r1", **cambios):
    datos = dict(proveedor="meta", numero=NUMERO, texto="Resuelto", mensaje_id=mensaje_id, cliente_id=1)
    whatsapp_log_service.registrar_recibido(**{**datos, **cambios})


def _filas(db):
    db.expire_all()
    return db.query(WhatsappLog).order_by(WhatsappLog.id).all()


# ── Escritura ─────────────────────────────────────────────


def test_un_envio_queda_con_el_numero_normalizado(db):
    _enviar()
    [fila] = _filas(db)
    assert (fila.tipo, fila.estado, fila.numero) == ("enviado", "enviado", NUMERO)


def test_los_reintentos_del_mismo_error_suman_intentos_y_no_filas(db):
    """El cron pasa cada 5 minutos: sin esto serían 288 mensajes al día en el chat."""
    for _ in range(3):
        _fallar()
    [fila] = _filas(db)
    assert (fila.tipo, fila.intentos) == ("erroneo", 3)


def test_otro_error_otro_recordatorio_u_otro_dia_es_otra_fila(db):
    _fallar()
    _fallar(codigo="130429")
    _fallar(agenda_id=11)
    db.query(WhatsappLog).update(
        {WhatsappLog.fecha_hora: datetime.now(timezone.utc) - timedelta(days=2)}
    )
    db.commit()
    _fallar()
    assert [f.intentos for f in _filas(db)] == [1, 1, 1, 1]


@pytest.mark.parametrize("avisos, final", [
    (["entregado", "leido"], "leido"),
    (["leido", "entregado"], "leido"),
    (["entregado", "entregado"], "entregado"),
    (["leido", "fallido"], "leido"),
])
def test_los_avisos_de_entrega_no_retroceden(db, avisos, final):
    _enviar()
    for aviso in avisos:
        whatsapp_log_service.actualizar_estado("wamid.1", aviso, cliente_id=1)
    [fila] = _filas(db)
    assert (fila.estado, fila.tipo) == (final, "enviado")


def test_un_mensaje_aceptado_que_falla_despues_pasa_a_erroneo(db):
    _enviar()
    whatsapp_log_service.actualizar_estado("wamid.1", "fallido", cliente_id=1, codigo=131026, motivo="Sin WhatsApp")
    [fila] = _filas(db)
    assert (fila.tipo, fila.estado, fila.error_codigo) == ("erroneo", "fallido", "131026")


def test_un_recibido_repetido_por_el_proveedor_no_se_duplica(db):
    _recibir()
    _recibir()
    assert len(_filas(db)) == 1


def test_una_respuesta_hereda_el_estudio_y_la_causa_del_mensaje_citado(db):
    _enviar(cliente_id=1)
    _enviar("wamid.2", cliente_id=2)  # mismo número en otro estudio
    _recibir(responde_a="wamid.1", contacto="anita")
    fila = _filas(db)[-1]
    assert (fila.cliente_id, fila.rol, fila.agenda_id) == (1, "C-1-2026", 10)
    assert fila.contacto == "Ana Pérez"  # como lo llama el estudio


def test_un_webhook_no_alcanza_los_mensajes_de_otro_estudio(db):
    _enviar("wamid.2", cliente_id=2)
    whatsapp_log_service.actualizar_estado("wamid.2", "leido", cliente_id=1)
    _recibir(cliente_id=1, responde_a="wamid.2")
    ajeno, recibido = _filas(db)
    assert ajeno.estado == "enviado"
    assert (recibido.cliente_id, recibido.rol, recibido.agenda_id) == (1, None, None)


def test_por_la_url_antigua_el_estudio_sale_solo_del_indice(db):
    db.add(WhatsappEnvio(mensaje_id="wamid.viejo", cliente_id=5))
    db.commit()
    _enviar("wamid.viejo", cliente_id=5)
    _enviar("wamid.nuevo", cliente_id=1)  # con la cuenta del estudio: no está en el índice
    for id_ in ("wamid.viejo", "wamid.nuevo"):
        whatsapp_log_service.actualizar_estado(id_, "leido", cliente_id=None)
    _recibir("r1", cliente_id=None, responde_a="wamid.viejo")
    _recibir("r2", cliente_id=None, responde_a="wamid.nuevo")
    _recibir("r3", cliente_id=None)
    viejo, nuevo, *recibidos = _filas(db)
    assert (viejo.estado, nuevo.estado) == ("leido", "enviado")
    assert [r.cliente_id for r in recibidos] == [5, None, None]


def test_si_el_registro_falla_nadie_se_entera():
    with patch.object(whatsapp_log_service, "SesionMaestra", side_effect=RuntimeError("caída")):
        _enviar()
        _fallar()
        _recibir()
        whatsapp_log_service.actualizar_estado("wamid.1", "leido", cliente_id=1)


# ── Desde el envío y los webhooks ─────────────────────────


def _config(**cambios):
    return SimpleNamespace(**{**dict(
        cliente_id=1, activo=True, activado_en=None, webhook_clave="clave",
        proveedor="meta", modo_envio="texto",
        meta_token_cifrado=cifrar("t"), meta_phone_number_id="1", meta_version_api="v21.0",
        plantilla_nombre=None, plantilla_idioma="es", plantilla_botones="",
        plantilla_content_sid=None, twilio_account_sid="ACabc",
        twilio_auth_token_cifrado=cifrar("t"), twilio_numero_whatsapp="+14155238886",
        validar_firma_webhook=False,
    ), **cambios})


def _correr_envio(respuesta, **config):
    agenda = SimpleNamespace(
        id=42, whatsapp_telefono="+56 9 1111 1111", detalle="revisar escrito",
        estado_diario=SimpleNamespace(id=99, rol="C-1234-2026"),
        usuario_registro=SimpleNamespace(nombre_completo="Ana Pérez"),
        enviado=False, fecha_envio=None, whatsapp_mensaje_id=None, mensaje_error=None,
    )
    servicio = WhatsappService(MagicMock(), MagicMock(), 7)
    servicio.config_repo = MagicMock()
    servicio.config_repo.find_by_cliente.return_value = _config(**config)
    servicio.agenda_repo = MagicMock()
    servicio.agenda_repo.find_pendientes_whatsapp.return_value = [agenda]
    with patch.object(whatsapp_proveedores.requests, "request", return_value=respuesta) as llamada:
        servicio.enviar_pendientes()
    return llamada


def _respuesta(estado, cuerpo):
    r = MagicMock(status_code=estado)
    r.json.return_value = cuerpo
    return r


def test_enviar_pendientes_registra_el_envio(db):
    _correr_envio(_respuesta(200, {"messages": [{"id": "wamid.x"}]}))
    [fila] = _filas(db)
    assert (fila.cliente_id, fila.agenda_id, fila.mensaje_id) == (7, 42, "wamid.x")
    assert (fila.contacto, fila.rol) == ("Ana Pérez", "C-1234-2026")
    assert "revisar escrito" in fila.texto


def test_enviar_pendientes_registra_el_rechazo_con_su_codigo(db):
    _correr_envio(_respuesta(400, {"error": {"message": "Display name", "code": 131037}}))
    [fila] = _filas(db)
    assert (fila.tipo, fila.error_codigo) == ("erroneo", "131037")
    assert "Display name" in fila.error_motivo


@pytest.mark.parametrize("base, pide", [
    ("https://app.ejemplo.cl/", "https://app.ejemplo.cl/api/v1/whatsapp/webhook/twilio/clave"),
    ("http://localhost:8090", None),
])
def test_twilio_pide_el_aviso_de_entrega_solo_con_url_publica(db, base, pide):
    with patch.object(whatsapp_proveedores.settings, "PUBLIC_BASE_URL", base):
        llamada = _correr_envio(_respuesta(201, {"sid": "SM1"}), proveedor="twilio")
    assert llamada.call_args.kwargs["data"].get("StatusCallback") == pide


def _callback_meta(valor):
    cuerpo = json.dumps({"entry": [{"changes": [{"value": valor}]}]}).encode()
    with patch.object(whatsapp_webhook_service, "validar_firma_meta", return_value=None), \
            patch.object(whatsapp_webhook_service, "_resolver_cliente", return_value=None):
        return whatsapp_webhook_service.procesar_callback(MagicMock(), _config(), cuerpo)


def test_meta_texto_libre_y_estado_fallido(db):
    _enviar()
    _callback_meta({
        "contacts": [{"wa_id": NUMERO, "profile": {"name": "Anita"}}],
        "messages": [
            {"id": "wamid.t", "from": NUMERO, "type": "text", "text": {"body": "gracias"},
             "timestamp": "1767000000"},
            {"id": "wamid.i", "from": NUMERO, "type": "image", "image": {"caption": "foto"}},
        ],
        "statuses": [{"id": "wamid.1", "status": "failed", "errors": [
            {"code": 131047, "title": "Re-engagement message",
             "error_data": {"details": "Pasaron más de 24 horas"}},
        ]}],
    })
    enviado, texto, imagen = _filas(db)
    assert (texto.texto, imagen.texto) == ("gracias", "[Imagen] foto")
    assert texto.fecha_hora == datetime(2025, 12, 29, 9, 20)
    assert (enviado.tipo, enviado.error_codigo) == ("erroneo", "131047")
    assert "24 horas" in enviado.error_motivo


def test_un_callback_de_meta_deforme_no_bota_el_webhook(db):
    assert _callback_meta({"contacts": ["no es un contacto"], "statuses": [None]})["exito"] is True


def _callback_twilio(**datos):
    with patch.object(twilio_webhook_service, "validar_firma_twilio", return_value=None), \
            patch.object(whatsapp_webhook_service, "_resolver_cliente", return_value=None):
        return twilio_webhook_service.procesar_callback(MagicMock(), _config(), datos)


def test_twilio_boton_y_aviso_de_entrega(db):
    _enviar("SM1", proveedor="twilio")
    _callback_twilio(MessageSid="SM2", SmsStatus="received", From=f"whatsapp:+{NUMERO}",
                     Body="Resuelto", ButtonText="Resuelto", OriginalRepliedMessageSid="SM1")
    _callback_twilio(MessageSid="SM1", SmsStatus="undelivered", MessageStatus="undelivered",
                     To=f"whatsapp:+{NUMERO}", ErrorCode="63016")
    enviado, recibido = _filas(db)
    assert (recibido.tipo, recibido.numero, recibido.cliente_id) == ("recibido", NUMERO, 1)
    assert (enviado.tipo, enviado.error_codigo) == ("erroneo", "63016")


# ── Consulta ──────────────────────────────────────────────


def _hoy(**cambios):
    return filtros_de_la_peticion(**{**dict.fromkeys(
        ["desde", "hasta", "numero", "rol", "motivo", "tipo", "proveedor"]
    ), **cambios})


def test_un_estudio_no_ve_mensajes_de_otro_ni_los_sin_atribuir(db):
    _enviar("wamid.1", cliente_id=1)
    _enviar("wamid.2", cliente_id=2, texto="secreto")
    _recibir("wamid.r", texto="sin dueño", cliente_id=None)  # por la URL antigua
    servicio = WhatsappConsultaService(db)
    filtro = _hoy().del_cliente(1)

    [conversacion] = servicio.conversaciones(filtro, page=1, per_page=50).conversaciones
    assert (conversacion.cliente_id, conversacion.total) == (1, 1)
    r = servicio.mensajes(filtro, cliente_id=1, numero=NUMERO, antes=None, limite=50)
    assert [m.texto for m in r.mensajes] == ["Recordatorio"]
    assert servicio.resumen(filtro).recibidos == 0

    # La consola sí ve las tres, separadas por estudio.
    assert servicio.conversaciones(_hoy(), page=1, per_page=50).total == 3


def test_la_cita_no_puede_traer_un_mensaje_de_otro_estudio(db):
    _enviar("wamid.ajeno", cliente_id=2, texto="secreto")
    db.add(WhatsappLog(proveedor="meta", tipo="recibido", cliente_id=1, numero=NUMERO,
                       texto="Resuelto", mensaje_id="wamid.r", responde_a="wamid.ajeno"))
    db.commit()
    r = WhatsappConsultaService(db).mensajes(
        _hoy().del_cliente(1), cliente_id=1, numero=NUMERO, antes=None, limite=50
    )
    assert r.mensajes[0].cita is None


def test_la_api_del_estudio_no_acepta_el_cliente_como_parametro():
    from app.main import app

    # Los webhooks no llevan sesión: se identifican por la clave de la URL.
    rutas = [
        r for r in app.routes
        if getattr(r, "path", "").startswith("/api/v1/whatsapp/") and "/webhook/" not in r.path
    ]
    assert len(rutas) == 4

    def recorrer(dependant):
        yield dependant
        for hija in dependant.dependencies:
            yield from recorrer(hija)

    for ruta in rutas:
        dependencias = list(recorrer(ruta.dependant))
        assert "get_tenant_actual" in {
            getattr(d.call, "__name__", "") for d in dependencias
        }
        parametros = {p.name for d in dependencias for p in d.query_params}
        assert not any("cliente" in p for p in parametros)


@pytest.mark.parametrize("filtro, esperados", [
    (dict(numero="+56 9 1111"), 3),
    (dict(numero="ana"), 1),
    (dict(numero="999"), 0),
    (dict(rol="c-1-"), 2),
    (dict(motivo="131037"), 1),
    (dict(motivo="sin aprobar"), 1),
    (dict(motivo="%"), 0),
    (dict(tipo="recibido"), 1),
    (dict(proveedor="twilio"), 0),
])
def test_los_filtros_afectan_igual_a_la_lista_el_chat_y_el_grafico(db, filtro, esperados):
    _recibir(texto="hola")
    db.query(WhatsappLog).update({WhatsappLog.cliente_id: 1})
    db.commit()
    _enviar()
    _fallar()
    servicio = WhatsappConsultaService(db)
    f = _hoy(**filtro).del_cliente(1)

    resumen = servicio.resumen(f)
    assert resumen.enviados + resumen.recibidos + resumen.erroneos == esperados
    assert sum(
        c.total for c in servicio.conversaciones(f, page=1, per_page=50).conversaciones
    ) == esperados
    chat = servicio.mensajes(f, cliente_id=1, numero=NUMERO, antes=None, limite=50)
    assert len(chat.mensajes) == esperados


def test_el_dia_del_grafico_es_el_de_chile(db):
    """Las 22:00 del 28 en Chile ya son el 29 en UTC."""
    _enviar()
    db.query(WhatsappLog).update(
        {WhatsappLog.fecha_hora: datetime(2026, 12, 29, 1, 0, tzinfo=timezone.utc)}
    )
    db.commit()
    dia = date(2026, 12, 28)
    r = WhatsappConsultaService(db).resumen(FiltroWhatsapp(desde=dia, hasta=dia))
    assert [(d.dia, d.enviados) for d in r.dias] == [(dia, 1)]
    otro = date(2026, 12, 29)
    assert WhatsappConsultaService(db).resumen(FiltroWhatsapp(desde=otro, hasta=otro)).enviados == 0


def test_el_chat_se_pagina_hacia_atras_y_cita_el_original(db):
    _enviar()
    for i in range(4):
        _recibir(f"wamid.r{i}", responde_a="wamid.1", texto=str(i))
    servicio = WhatsappConsultaService(db)
    primera = servicio.mensajes(_hoy(), cliente_id=1, numero=NUMERO, antes=None, limite=3)
    assert [m.texto for m in primera.mensajes] == ["3", "2", "1"]
    assert primera.hay_mas and primera.mensajes[0].cita.texto == "Recordatorio"
    segunda = servicio.mensajes(
        _hoy(), cliente_id=1, numero=NUMERO, antes=primera.mensajes[-1].id, limite=3
    )
    assert [m.texto for m in segunda.mensajes] == ["0", "Recordatorio"]
    assert not segunda.hay_mas


def test_la_purga_respeta_el_estudio_y_el_plazo(db):
    _enviar("wamid.1", cliente_id=1)
    _enviar("wamid.2", cliente_id=2)
    db.query(WhatsappLog).update(
        {WhatsappLog.fecha_hora: datetime.now(timezone.utc) - timedelta(days=40)}
    )
    db.commit()
    _enviar("wamid.3", cliente_id=1)
    repo = WhatsappLogRepository(db)
    assert repo.purgar(0, 1) == 0
    assert repo.purgar(30, 1) == 1
    assert [f.mensaje_id for f in _filas(db)] == ["wamid.2", "wamid.3"]


@pytest.mark.parametrize("rango", [
    dict(desde=date(2026, 2, 1), hasta=date(2026, 1, 1)),
    dict(desde=date(2024, 1, 1), hasta=date(2026, 1, 1)),
])
def test_un_rango_imposible_se_rechaza(rango):
    from app.core.exceptions import BadRequestException

    with pytest.raises(BadRequestException):
        _hoy(**rango)
