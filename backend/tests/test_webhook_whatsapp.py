"""WhatsApp por la Cloud API de Meta: envío, firma del webhook y ruteo por cliente.

El webhook `/api/v1/estado-diario/request-wa` es público —quien llama es Meta, que
no manda ningún token— así que no puede sacar el tenant de un JWT como el resto del
backend. Lo resuelve por el id del mensaje, y buena parte de estos tests tratan de
eso: que el id se anote al enviar, y que al volver se traduzca al cliente correcto.

No tocan PostgreSQL ni la red: las sesiones y `requests` van simulados. Lo que se
prueba es la decisión de a qué base ir y lo que se le manda a Meta, no que
SQLAlchemy sepa escribir.
"""

import hashlib
import hmac
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.core.crypto import cifrar
from app.core.exceptions import ForbiddenException
from app.models.maestra.whatsapp_envio import WhatsappEnvio
from app.services import whatsapp_log_service, whatsapp_service, whatsapp_webhook_service
from app.services.estado_diario_service import EstadoDiarioService
from app.services.whatsapp_service import (
    ErrorMeta,
    MetaWhatsappClient,
    WhatsappService,
    normalizar_telefono,
    token_de_verificacion_valido,
    validar_firma_meta,
)

CLIENTE_ID = 7
WAMID = "wamid.HBgLNTY5MTExMTExMTEVAgARGBI5QUY0OTc3RjE5OTJBNDQ5NjQA"
APP_SECRET = "secreto-de-la-app"


@pytest.fixture(autouse=True)
def _sin_registro():
    """El registro de mensajes abre su propia sesión contra PostgreSQL; acá no hay.
    Lo que escribe se prueba en test_whatsapp_log.py."""
    with patch.object(whatsapp_log_service, "SesionMaestra", MagicMock()):
        yield


def _config(**cambios):
    datos = dict(
        activo=True,
        meta_token_cifrado=cifrar("token-meta"),
        meta_phone_number_id="1234567890",
        meta_verify_token_cifrado=cifrar("mi-verify-token"),
        meta_app_secret_cifrado=cifrar(APP_SECRET),
        meta_version_api="v21.0",
        proveedor="meta",
        modo_envio="plantilla",
        twilio_account_sid="ACabc",
        twilio_auth_token_cifrado=cifrar("auth-twilio"),
        twilio_numero_whatsapp="+14155238886",
        plantilla_content_sid="HXabc",
        plantilla_nombre="recordatorio_estado_diario",
        plantilla_idioma="es",
        plantilla_botones="0,60,1440",
        validar_firma_webhook=True,
    )
    datos.update(cambios)
    return SimpleNamespace(**datos)


def _agenda_pendiente():
    return SimpleNamespace(
        id=42,
        whatsapp_telefono="+56 9 1111 1111",
        detalle="revisar\nel escrito",
        estado_diario=SimpleNamespace(id=99, rol="C-1234-2026"),
        enviado=False,
        fecha_envio=None,
        whatsapp_mensaje_id=None,
        mensaje_error="algo previo",
    )


def _servicio(agenda, config=None):
    db, db_maestra = MagicMock(), MagicMock()
    servicio = WhatsappService(db, db_maestra, CLIENTE_ID)
    servicio.config_repo = MagicMock()
    servicio.config_repo.get_or_create.return_value = config or _config()
    servicio.agenda_repo = MagicMock()
    servicio.agenda_repo.find_pendientes_whatsapp.return_value = [agenda]
    return servicio, db, db_maestra


def _respuesta_meta(estado=200, json_=None):
    r = MagicMock()
    r.status_code = estado
    r.json.return_value = json_ if json_ is not None else {"messages": [{"id": WAMID}]}
    return r


# ── Al enviar: lo que sale hacia Meta ─────────────────────


def test_normaliza_el_telefono_a_solo_digitos():
    assert normalizar_telefono("+56 9 1111-1111") == "56911111111"
    assert normalizar_telefono(None) == ""


def test_el_envio_arma_la_plantilla_con_variables_y_payload_de_los_botones():
    agenda = _agenda_pendiente()
    servicio, _, _ = _servicio(agenda)

    with patch.object(whatsapp_service.requests, "request", return_value=_respuesta_meta()) as llamada:
        servicio.enviar_pendientes()

    args, kwargs = llamada.call_args
    assert args == ("POST", "https://graph.facebook.com/v21.0/1234567890/messages")
    assert kwargs["headers"]["Authorization"] == "Bearer token-meta"
    cuerpo = kwargs["json"]
    assert cuerpo["to"] == "56911111111"
    assert cuerpo["type"] == "template"
    plantilla = cuerpo["template"]
    assert plantilla["name"] == "recordatorio_estado_diario"
    assert plantilla["language"] == {"code": "es"}

    cuerpo_msg, *botones = plantilla["components"]
    # rol / detalle (sin saltos de línea, que Meta rechaza)
    assert [p["text"] for p in cuerpo_msg["parameters"]] == ["C-1234-2026", "revisar el escrito"]
    assert [(b["index"], b["parameters"][0]["payload"]) for b in botones] == [
        ("0", "0"), ("1", "60"), ("2", "1440"),
    ]
    assert all(b["sub_type"] == "quick_reply" for b in botones)


def test_sin_botones_configurados_no_se_mandan_componentes_de_boton():
    agenda = _agenda_pendiente()
    servicio, _, _ = _servicio(agenda, _config(plantilla_botones=None))

    with patch.object(whatsapp_service.requests, "request", return_value=_respuesta_meta()) as llamada:
        servicio.enviar_pendientes()

    componentes = llamada.call_args.kwargs["json"]["template"]["components"]
    assert [c["type"] for c in componentes] == ["body"]


def test_al_enviar_se_anota_el_id_contra_su_cliente():
    """Sin esta fila el webhook no tendría de dónde sacar el tenant.

    Es el único momento en que el sistema sabe, a la vez, el id que Meta acaba de
    asignar y de qué cliente es la base que se está recorriendo.
    """
    agenda = _agenda_pendiente()
    servicio, db, db_maestra = _servicio(agenda)

    with patch.object(whatsapp_service.requests, "request", return_value=_respuesta_meta()):
        resultado = servicio.enviar_pendientes()

    assert resultado["enviados"] == 1
    assert agenda.enviado is True
    assert agenda.whatsapp_mensaje_id == WAMID
    assert agenda.mensaje_error is None

    anotados = [
        fila
        for (fila,), _ in db_maestra.add.call_args_list
        if isinstance(fila, WhatsappEnvio)
    ]
    assert len(anotados) == 1, "el envío no quedó anotado en la base principal"
    assert anotados[0].mensaje_id == WAMID
    assert anotados[0].cliente_id == CLIENTE_ID
    assert anotados[0].agenda_id == agenda.id
    db_maestra.commit.assert_called_once()


def test_si_falla_anotar_el_indice_el_envio_no_se_reporta_como_fallido():
    """El mensaje ya salió: marcar la corrida como fallida haría que el job
    reintentara y el abogado recibiera el recordatorio dos veces. El hueco lo
    cubre el respaldo por recorrido del webhook."""
    agenda = _agenda_pendiente()
    servicio, _, db_maestra = _servicio(agenda)
    db_maestra.commit.side_effect = RuntimeError("base principal caída")

    with patch.object(whatsapp_service.requests, "request", return_value=_respuesta_meta()):
        resultado = servicio.enviar_pendientes()

    assert resultado["exito"] is True
    assert resultado["enviados"] == 1
    db_maestra.rollback.assert_called_once()


def test_un_error_de_meta_queda_en_el_recordatorio_y_no_lo_marca_enviado():
    agenda = _agenda_pendiente()
    servicio, _, db_maestra = _servicio(agenda)
    error = _respuesta_meta(400, {"error": {
        "message": "Template name does not exist in the translation",
        "code": 132001, "error_data": {"details": "template not found"},
    }})

    with patch.object(whatsapp_service.requests, "request", return_value=error):
        resultado = servicio.enviar_pendientes()

    assert resultado["errores"] == 1
    assert agenda.enviado is False
    assert agenda.whatsapp_mensaje_id is None
    assert "Template name does not exist" in agenda.mensaje_error
    assert "132001" in agenda.mensaje_error
    db_maestra.add.assert_not_called()


def test_una_red_caida_es_un_error_del_recordatorio_no_de_la_corrida():
    agenda = _agenda_pendiente()
    servicio, _, _ = _servicio(agenda)

    with patch.object(
        whatsapp_service.requests, "request",
        side_effect=whatsapp_service.requests.ConnectionError("sin red"),
    ):
        resultado = servicio.enviar_pendientes()

    assert resultado["exito"] is True
    assert resultado["errores"] == 1
    assert "No se pudo contactar a Meta" in agenda.mensaje_error


def test_sin_telefono_valido_no_se_llama_a_meta():
    agenda = _agenda_pendiente()
    agenda.whatsapp_telefono = "sin número"
    servicio, _, _ = _servicio(agenda)

    with patch.object(whatsapp_service.requests, "request") as llamada:
        resultado = servicio.enviar_pendientes()

    llamada.assert_not_called()
    assert resultado["errores"] == 1
    assert agenda.mensaje_error == "Sin número de teléfono destino"


@pytest.mark.parametrize("cambios, motivo", [
    ({"activo": False}, "desactivado"),
    ({"meta_token_cifrado": None}, "token"),
    ({"meta_phone_number_id": None}, "Phone Number ID"),
    ({"plantilla_nombre": None}, "plantilla"),
])
def test_configuracion_incompleta_no_envia_nada(cambios, motivo):
    agenda = _agenda_pendiente()
    servicio, _, _ = _servicio(agenda, _config(**cambios))

    with patch.object(whatsapp_service.requests, "request") as llamada:
        resultado = servicio.enviar_pendientes()

    llamada.assert_not_called()
    assert resultado["exito"] is False
    assert motivo in resultado["mensaje"]


def test_probar_conexion_lee_el_numero_emisor_sin_enviar():
    respuesta = _respuesta_meta(200, {"display_phone_number": "+56 9 2222 2222", "verified_name": "Estudio"})
    with patch.object(whatsapp_service.requests, "request", return_value=respuesta) as llamada:
        texto = MetaWhatsappClient(_config()).probar()

    assert texto == "+56 9 2222 2222 (Estudio)"
    assert llamada.call_args.args[0] == "GET"
    assert llamada.call_args.args[1].endswith("/1234567890")


def test_probar_conexion_con_token_malo_devuelve_el_motivo_de_meta():
    respuesta = _respuesta_meta(401, {"error": {"message": "Invalid OAuth access token.", "code": 190}})
    with patch.object(whatsapp_service.requests, "request", return_value=respuesta):
        with pytest.raises(ErrorMeta, match="Invalid OAuth access token"):
            MetaWhatsappClient(_config()).probar()


# ── Webhook: verificación de la URL y firma ───────────────


def _db_con_config(config):
    db_maestra = MagicMock()
    return db_maestra, patch.object(
        whatsapp_service, "ConfiguracionWhatsappRepository",
        return_value=MagicMock(get_or_create=MagicMock(return_value=config)),
    )


def test_el_get_de_verificacion_devuelve_el_desafio_con_el_token_correcto():
    db_maestra, parche = _db_con_config(_config())
    with parche:
        assert whatsapp_webhook_service.verificar_suscripcion(
            db_maestra, "subscribe", "mi-verify-token", "1158201444"
        ) == "1158201444"


@pytest.mark.parametrize("modo, token", [
    ("subscribe", "otro-token"),
    ("subscribe", None),
    ("unsubscribe", "mi-verify-token"),
    (None, "mi-verify-token"),
])
def test_el_get_de_verificacion_rechaza_token_o_modo_incorrecto(modo, token):
    db_maestra, parche = _db_con_config(_config())
    with parche, pytest.raises(ForbiddenException):
        whatsapp_webhook_service.verificar_suscripcion(db_maestra, modo, token, "123")


def test_sin_verify_token_guardado_nada_pasa_la_verificacion():
    db_maestra, parche = _db_con_config(_config(meta_verify_token_cifrado=None))
    with parche:
        assert token_de_verificacion_valido(db_maestra, "") is False
        assert token_de_verificacion_valido(db_maestra, "cualquiera") is False


def _firmar(cuerpo: bytes, secreto: str = APP_SECRET) -> str:
    return "sha256=" + hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()


def test_firma_valida_sobre_el_cuerpo_exacto():
    cuerpo = b'{"object":"whatsapp_business_account"}'
    db_maestra, parche = _db_con_config(_config())
    with parche:
        assert validar_firma_meta(db_maestra, cuerpo, _firmar(cuerpo)) is None


def test_firma_de_otro_secreto_o_cuerpo_alterado_se_rechaza():
    cuerpo = b'{"a":1}'
    db_maestra, parche = _db_con_config(_config())
    with parche:
        assert validar_firma_meta(db_maestra, cuerpo, _firmar(cuerpo, "otro")) is not None
        assert validar_firma_meta(db_maestra, cuerpo + b" ", _firmar(cuerpo)) is not None
        assert validar_firma_meta(db_maestra, cuerpo, None) == "Falta la cabecera X-Hub-Signature-256"


def test_sin_app_secret_o_con_la_validacion_apagada_no_se_exige_firma():
    """Sin el secreto no hay contra qué comparar: rechazarlo todo dejaría el
    webhook mudo (los botones dejarían de hacer efecto sin dejar rastro)."""
    for cambios in ({"meta_app_secret_cifrado": None}, {"validar_firma_webhook": False}):
        db_maestra, parche = _db_con_config(_config(**cambios))
        with parche:
            assert validar_firma_meta(db_maestra, b"{}", None) is None


def test_un_callback_con_firma_falsa_no_abre_ninguna_base_de_cliente():
    """Primero la firma, después el cliente: un callback falso no puede hacernos
    recorrer las bases de los estudios."""
    db_maestra, parche = _db_con_config(_config())
    with parche, patch.object(whatsapp_webhook_service, "sesion_tenant") as sesion, \
            patch.object(whatsapp_webhook_service, "_resolver_cliente") as resolver:
        with pytest.raises(ForbiddenException):
            whatsapp_webhook_service.procesar_callback(db_maestra, b"{}", "sha256=falsa")

    resolver.assert_not_called()
    sesion.assert_not_called()


# ── Webhook: qué trae un callback de Meta ─────────────────


def _callback(*mensajes, estados=None):
    valor = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": "1234567890"}}
    if mensajes:
        valor["messages"] = list(mensajes)
    if estados:
        valor["statuses"] = estados
    return {"object": "whatsapp_business_account",
            "entry": [{"id": "999", "changes": [{"field": "messages", "value": valor}]}]}


def _boton_plantilla(texto="Resuelto", payload="0", contexto=WAMID):
    return {
        "from": "56911111111", "id": "wamid.respuesta", "type": "button",
        "button": {"text": texto, "payload": payload},
        "context": {"from": "56900000000", "id": contexto},
    }


def test_extrae_la_respuesta_de_un_boton_de_plantilla():
    [r] = whatsapp_webhook_service.extraer_respuestas(_callback(_boton_plantilla("Posponer 1 h", "60")))
    assert (r.mensaje_id, r.texto, r.payload) == (WAMID, "Posponer 1 h", "60")


def test_extrae_la_respuesta_de_un_boton_interactivo():
    mensaje = {
        "type": "interactive", "context": {"id": WAMID},
        "interactive": {"type": "button_reply", "button_reply": {"id": "60", "title": "Posponer"}},
    }
    [r] = whatsapp_webhook_service.extraer_respuestas(_callback(mensaje))
    assert (r.mensaje_id, r.texto, r.payload) == (WAMID, "Posponer", "60")


def test_ignora_estados_de_entrega_texto_libre_y_mensajes_sin_contexto():
    cuerpo = _callback(
        {"type": "text", "text": {"body": "hola"}, "context": {"id": WAMID}},
        _boton_plantilla(contexto=""),
        estados=[{"id": WAMID, "status": "delivered"}],
    )
    assert whatsapp_webhook_service.extraer_respuestas(cuerpo) == []
    assert whatsapp_webhook_service.extraer_respuestas({}) == []
    assert whatsapp_webhook_service.extraer_respuestas({"entry": [None, {"changes": None}]}) == []


def test_un_callback_de_estado_responde_ok_sin_tocar_ninguna_base():
    db_maestra, parche = _db_con_config(_config(validar_firma_webhook=False))
    cuerpo = json.dumps(_callback(estados=[{"id": WAMID, "status": "read"}])).encode()
    with parche, patch.object(whatsapp_webhook_service, "_resolver_cliente") as resolver:
        resultado = whatsapp_webhook_service.procesar_callback(db_maestra, cuerpo, None)

    assert resultado["exito"] is True
    resolver.assert_not_called()


def test_un_cuerpo_que_no_es_json_responde_ok_para_que_meta_no_reintente():
    db_maestra, parche = _db_con_config(_config(validar_firma_webhook=False))
    with parche:
        assert whatsapp_webhook_service.procesar_callback(db_maestra, b"no es json", None)["exito"] is True


def test_el_boton_se_delega_en_la_base_del_cliente_resuelto():
    db_maestra, parche = _db_con_config(_config())
    cuerpo = json.dumps(_callback(_boton_plantilla("Resuelto", "0"))).encode()
    servicio = MagicMock()
    servicio.return_value.webhook_whatsapp.return_value = {"exito": True, "mensaje": "resuelto"}

    with parche, \
            patch.object(whatsapp_webhook_service, "_resolver_cliente", return_value="guid-del-7"), \
            patch.object(whatsapp_webhook_service, "sesion_tenant") as sesion, \
            patch.object(whatsapp_webhook_service, "EstadoDiarioService", servicio):
        resultado = whatsapp_webhook_service.procesar_callback(db_maestra, cuerpo, _firmar(cuerpo))

    sesion.assert_called_once_with("guid-del-7")
    servicio.return_value.webhook_whatsapp.assert_called_once()
    assert servicio.return_value.webhook_whatsapp.call_args.args[:3] == (WAMID, "Resuelto", "0")
    assert resultado == {"exito": True, "mensaje": "resuelto"}


def test_un_mensaje_que_nadie_reconoce_responde_ok():
    db_maestra, parche = _db_con_config(_config(validar_firma_webhook=False))
    cuerpo = json.dumps(_callback(_boton_plantilla())).encode()
    with parche, patch.object(whatsapp_webhook_service, "_resolver_cliente", return_value=None):
        resultado = whatsapp_webhook_service.procesar_callback(db_maestra, cuerpo, None)

    assert resultado["exito"] is True
    assert WAMID in resultado["mensaje"]


# ── Qué hace cada botón ───────────────────────────────────


def _tocar_boton(texto, payload):
    """Pasa un botón por el servicio real; devuelve (respuesta, resolver, postergar)."""
    servicio = EstadoDiarioService(MagicMock())
    servicio.agenda_repo = MagicMock()
    agenda = servicio.agenda_repo.find_by_mensaje_id.return_value
    agenda.id, agenda.estado_diario.id = 5, 99
    with patch.object(servicio, "_webhook_resolver", return_value="resuelto") as resolver, \
            patch.object(servicio, "_webhook_postergar", return_value="postergado") as postergar:
        respuesta = servicio.webhook_whatsapp(WAMID, texto, payload)
    return respuesta, resolver, postergar


@pytest.mark.parametrize("payload", ["Resuelto", "", "0"])
def test_resuelto_no_depende_del_payload(payload):
    """Sin payloads configurados Meta devuelve el texto del botón como payload."""
    _, resolver, postergar = _tocar_boton("Resuelto", payload)
    resolver.assert_called_once()
    postergar.assert_not_called()


@pytest.mark.parametrize("texto, payload, minutos", [
    ("Recordar en 5 min", "Recordar en 5 min", 5),
    ("Recordar en 15 min", "Recordar en 15 min", 15),
    ("Recordar en 15 minutos", "", 15),
    ("Posponer 1 h", "", 60),
    ("Recordar en 2 días", "", 2880),
    # Manda lo que la persona leyó (en Twilio el payload puede ser un id).
    ("Recordar en 5 min", "99", 5),
    # Sin duración en el texto, el payload configurado.
    ("Mañana", "1440", 1440),
])
def test_los_minutos_salen_del_texto_o_del_payload(texto, payload, minutos):
    _, resolver, postergar = _tocar_boton(texto, payload)
    resolver.assert_not_called()
    assert postergar.call_args.args[2] == minutos


def test_un_boton_sin_duracion_no_hace_nada_y_responde_ok():
    respuesta, resolver, postergar = _tocar_boton("Más tarde", "Más tarde")
    assert respuesta["exito"] is True
    assert "Más tarde" in respuesta["mensaje"]
    resolver.assert_not_called()
    postergar.assert_not_called()


# ── Al volver: el id se traduce al cliente correcto ───────


def test_el_id_anotado_resuelve_su_cliente_sin_recorrer_nada():
    """El camino normal: una consulta a la base principal y listo."""
    db_maestra = MagicMock()
    consulta = db_maestra.query.return_value.filter.return_value.order_by.return_value
    consulta.first.return_value = WhatsappEnvio(
        mensaje_id=WAMID, cliente_id=CLIENTE_ID, fecha_envio=datetime.now(timezone.utc)
    )

    with patch.object(whatsapp_webhook_service, "ClienteRepository") as Repo:
        Repo.return_value.find_by_id.return_value = SimpleNamespace(guid="guid-del-7")
        with patch.object(whatsapp_webhook_service, "_buscar_recorriendo_clientes") as recorrido:
            guid = whatsapp_webhook_service._resolver_cliente(db_maestra, WAMID)

    assert guid == "guid-del-7"
    recorrido.assert_not_called()


def test_un_id_sin_anotar_se_busca_recorriendo_los_clientes():
    """Si el índice no tiene el mensaje (el commit a la base principal falló al
    enviar) el botón tiene que seguir funcionando."""
    db_maestra = MagicMock()
    db_maestra.query.return_value.filter.return_value.order_by.return_value.first.return_value = None

    with patch.object(whatsapp_webhook_service, "_buscar_recorriendo_clientes") as recorrido:
        recorrido.return_value = "guid-encontrado"
        guid = whatsapp_webhook_service._resolver_cliente(db_maestra, WAMID)

    assert guid == "guid-encontrado"
    recorrido.assert_called_once_with(db_maestra, WAMID)


def test_el_recorrido_anota_el_id_que_encontro():
    """Para que cada mensaje pague el recorrido una sola vez."""
    cliente = SimpleNamespace(
        cliente_id=CLIENTE_ID, guid="guid-del-7", estado_aprovisionamiento="listo"
    )
    db_maestra = MagicMock()

    with patch.object(whatsapp_webhook_service, "ClienteRepository") as Repo, \
            patch.object(whatsapp_webhook_service, "sesion_tenant"), \
            patch.object(whatsapp_webhook_service, "EstadoDiarioAgendaRepository") as AgendaRepo:
        Repo.return_value.find_activos.return_value = [cliente]
        AgendaRepo.return_value.find_by_mensaje_id.return_value = SimpleNamespace(id=42)
        guid = whatsapp_webhook_service._buscar_recorriendo_clientes(db_maestra, WAMID)

    assert guid == "guid-del-7"
    anotados = [
        fila
        for (fila,), _ in db_maestra.add.call_args_list
        if isinstance(fila, WhatsappEnvio)
    ]
    assert len(anotados) == 1
    assert anotados[0].mensaje_id == WAMID
    assert anotados[0].cliente_id == CLIENTE_ID


def test_un_cliente_a_medio_aprovisionar_no_se_consulta():
    """Su base puede ni existir: abrirla sería un error de conexión por cada
    callback, y encima de un cliente que no tiene nada que ver."""
    cliente = SimpleNamespace(
        cliente_id=3, guid="guid-a-medias", estado_aprovisionamiento="creando"
    )
    db_maestra = MagicMock()

    with patch.object(whatsapp_webhook_service, "ClienteRepository") as Repo, \
            patch.object(whatsapp_webhook_service, "sesion_tenant") as sesion:
        Repo.return_value.find_activos.return_value = [cliente]
        guid = whatsapp_webhook_service._buscar_recorriendo_clientes(db_maestra, WAMID)

    assert guid is None
    sesion.assert_not_called()


def test_una_base_caida_no_corta_la_busqueda_en_los_demas():
    """El callback puede ser de otro estudio; que uno esté caído no es motivo
    para dejarlo sin respuesta."""
    caido = SimpleNamespace(cliente_id=1, guid="guid-caido", estado_aprovisionamiento="listo")
    bueno = SimpleNamespace(cliente_id=2, guid="guid-bueno", estado_aprovisionamiento="listo")
    db_maestra = MagicMock()

    def abrir(guid):
        if guid == "guid-caido":
            raise RuntimeError("no se pudo conectar")
        return MagicMock()

    with patch.object(whatsapp_webhook_service, "ClienteRepository") as Repo, \
            patch.object(whatsapp_webhook_service, "sesion_tenant", side_effect=abrir), \
            patch.object(whatsapp_webhook_service, "EstadoDiarioAgendaRepository") as AgendaRepo:
        Repo.return_value.find_activos.return_value = [caido, bueno]
        AgendaRepo.return_value.find_by_mensaje_id.return_value = SimpleNamespace(id=42)
        guid = whatsapp_webhook_service._buscar_recorriendo_clientes(db_maestra, WAMID)

    assert guid == "guid-bueno"


# ── La ruta real: el GET de verificación tiene que llegar a su handler ──


def test_el_get_de_verificacion_no_lo_captura_la_ruta_con_parametro():
    """Regresión: `GET /{estado_diario_id}` exige sesión y captura cualquier path de
    un segmento. Si `/request-wa` se declara después, Meta recibe 403 "Not
    authenticated" y muestra "No se pudo validar la URL de devolución de llamada".
    Por eso se prueba con una petición real y no mirando las dependencias."""
    from fastapi.testclient import TestClient

    from app.core.database import get_db_maestra
    from app.main import app

    app.dependency_overrides[get_db_maestra] = lambda: MagicMock()
    try:
        repo = MagicMock()
        repo.return_value.get_or_create.return_value = _config()
        with patch.object(whatsapp_service, "ConfiguracionWhatsappRepository", repo):
            cliente = TestClient(app)
            ruta = "/api/v1/estado-diario/request-wa"
            ok = cliente.get(ruta, params={
                "hub.mode": "subscribe", "hub.verify_token": "mi-verify-token",
                "hub.challenge": "1158201444",
            })
            mal = cliente.get(ruta, params={
                "hub.mode": "subscribe", "hub.verify_token": "otro", "hub.challenge": "1",
            })
    finally:
        app.dependency_overrides.pop(get_db_maestra, None)

    assert ok.status_code == 200
    assert ok.text == "1158201444"  # texto plano, tal cual: sin comillas de JSON
    assert ok.headers["content-type"].startswith("text/plain")
    assert mal.status_code == 403
    assert "Not authenticated" not in mal.text


# ── Twilio y modo texto ──────────────────────────────────────────────────


def _firma_twilio(url, params, token="auth-twilio"):
    import base64
    digest = hmac.new(
        token.encode(), (url + "".join(f"{k}{params[k]}" for k in sorted(params))).encode(), hashlib.sha1
    ).digest()
    return base64.b64encode(digest).decode()


def test_la_firma_de_twilio_valida_con_el_ejemplo_de_su_documentacion():
    # Ejemplo publicado por Twilio: token 12345 → 0/KCTR6DLpKmkAf8muzZqo1nDgQ=
    params = {"CallSid": "CA1234567890ABCDE", "Caller": "+12349013030", "Digits": "1234",
              "From": "+12349013030", "To": "+18005551212"}
    url = "https://mycompany.com/myapp.php?foo=1&bar=2"
    config = _config(twilio_auth_token_cifrado=cifrar("12345"))
    with patch.object(whatsapp_service, "ConfiguracionWhatsappRepository") as repo:
        repo.return_value.get_or_create.return_value = config
        ok = whatsapp_service.validar_firma_twilio(
            MagicMock(), ["http://interna/x", url], params, "0/KCTR6DLpKmkAf8muzZqo1nDgQ="
        )
        malo = whatsapp_service.validar_firma_twilio(MagicMock(), [url], params, "firma-falsa")
        sin = whatsapp_service.validar_firma_twilio(MagicMock(), [url], params, None)
    assert ok is None
    assert "inválida" in malo
    assert "Falta la cabecera" in sin


def test_enviar_en_modo_texto_con_twilio_usa_body_y_guarda_el_sid():
    agenda = _agenda_pendiente()
    servicio, db, _ = _servicio(agenda, _config(proveedor="twilio", modo_envio="texto"))
    respuesta = MagicMock(status_code=201)
    respuesta.json.return_value = {"sid": "SM123"}
    with patch.object(whatsapp_service.requests, "request", return_value=respuesta) as llamada:
        resultado = servicio.enviar_pendientes()
    assert resultado["enviados"] == 1
    assert agenda.whatsapp_mensaje_id == "SM123"
    _, url = llamada.call_args.args[:2]
    assert url.endswith("/Accounts/ACabc/Messages.json")
    datos = llamada.call_args.kwargs["data"]
    assert datos["From"] == "whatsapp:+14155238886"
    assert datos["To"] == "whatsapp:+56911111111"
    assert "C-1234-2026" in datos["Body"] and "ContentSid" not in datos


def test_enviar_plantilla_con_twilio_manda_el_id_como_tercera_variable():
    agenda = _agenda_pendiente()
    servicio, _, _ = _servicio(agenda, _config(proveedor="twilio"))
    respuesta = MagicMock(status_code=201)
    respuesta.json.return_value = {"sid": "SM123"}
    with patch.object(whatsapp_service.requests, "request", return_value=respuesta) as llamada:
        servicio.enviar_pendientes()
    datos = llamada.call_args.kwargs["data"]
    assert datos["ContentSid"] == "HXabc"
    assert json.loads(datos["ContentVariables"]) == {
        "1": "C-1234-2026", "2": "revisar el escrito", "3": "99",
    }


def test_enviar_en_modo_texto_con_meta_manda_un_mensaje_de_texto():
    agenda = _agenda_pendiente()
    servicio, db, _ = _servicio(agenda, _config(modo_envio="texto", plantilla_nombre=None))
    with patch.object(whatsapp_service.requests, "request", return_value=_respuesta_meta()) as llamada:
        resultado = servicio.enviar_pendientes()
    assert resultado["enviados"] == 1
    cuerpo = llamada.call_args.kwargs["json"]
    assert cuerpo["type"] == "text" and "C-1234-2026" in cuerpo["text"]["body"]
