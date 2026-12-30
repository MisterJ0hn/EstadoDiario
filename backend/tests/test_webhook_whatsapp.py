"""WhatsApp: envío con la cuenta de cada estudio, autenticación de los webhooks y a qué
base se entra con cada callback.

Los webhooks son públicos —quien llama es el proveedor, que no manda ningún token—, así
que el estudio sale de la clave de la URL. Lo de las URL antiguas (una para todos, con el
estudio deducido del id del mensaje) también se prueba acá.

No tocan PostgreSQL ni la red: las sesiones y `requests` van simulados.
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
from app.services import whatsapp_log_service, whatsapp_proveedores, whatsapp_webhook_service
from app.services.estado_diario_service import EstadoDiarioService
from app.services.whatsapp_proveedores import (
    ErrorMeta,
    MetaWhatsappClient,
    normalizar_telefono,
)
from app.services.whatsapp_service import (
    WhatsappService,
    token_de_verificacion_valido,
    validar_firma_meta,
    validar_firma_twilio,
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
        cliente_id=CLIENTE_ID,
        activo=True,
        activado_en=None,
        webhook_clave="clave-del-estudio",
        webhook_secreto_cifrado=cifrar("secreto-whapi"),
        whapi_token_cifrado=cifrar("token-whapi"),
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
    servicio.config_repo.find_by_cliente.return_value = config or _config()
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

    with patch.object(whatsapp_proveedores.requests, "request", return_value=_respuesta_meta()) as llamada:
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

    with patch.object(whatsapp_proveedores.requests, "request", return_value=_respuesta_meta()) as llamada:
        servicio.enviar_pendientes()

    componentes = llamada.call_args.kwargs["json"]["template"]["components"]
    assert [c["type"] for c in componentes] == ["body"]


def test_al_enviar_se_busca_la_cuenta_del_propio_estudio_y_se_guarda_el_id():
    agenda = _agenda_pendiente()
    servicio, db, _ = _servicio(agenda)
    with patch.object(whatsapp_proveedores.requests, "request", return_value=_respuesta_meta()):
        resultado = servicio.enviar_pendientes()

    servicio.config_repo.find_by_cliente.assert_called_once_with(CLIENTE_ID)
    assert resultado["enviados"] == 1
    assert (agenda.enviado, agenda.whatsapp_mensaje_id) == (True, WAMID)
    db.commit.assert_called()


def test_sin_cuenta_propia_no_se_envia_nada_ni_se_busca_otra():
    """No hay cuenta de la plataforma como respaldo."""
    servicio, _, db_maestra = _servicio(_agenda_pendiente())
    servicio.config_repo.find_by_cliente.return_value = None
    with patch.object(whatsapp_proveedores.requests, "request") as llamada:
        resultado = servicio.enviar_pendientes()

    llamada.assert_not_called()
    servicio.agenda_repo.find_pendientes_whatsapp.assert_not_called()
    servicio.config_repo.find_antigua_plataforma.assert_not_called()
    assert resultado == {"exito": True, "mensaje": "WhatsApp sin configurar", "procesados": 0}


def test_cada_mensaje_se_confirma_antes_de_enviar_el_siguiente():
    """Si la corrida se corta, lo que ya salió no puede volver a salir."""
    primero, segundo = _agenda_pendiente(), _agenda_pendiente()
    servicio, db, _ = _servicio(primero)
    servicio.agenda_repo.find_pendientes_whatsapp.return_value = [primero, segundo]
    confirmados = []
    db.commit.side_effect = lambda: confirmados.append((primero.enviado, segundo.enviado))
    with patch.object(whatsapp_proveedores.requests, "request", return_value=_respuesta_meta()):
        servicio.enviar_pendientes()
    assert confirmados == [(True, False), (True, True)]


def test_lo_que_vencio_antes_de_activar_no_se_envia():
    activado = datetime(2026, 12, 30, tzinfo=timezone.utc)
    servicio, _, _ = _servicio(_agenda_pendiente(), _config(activado_en=activado))
    with patch.object(whatsapp_proveedores.requests, "request", return_value=_respuesta_meta()):
        servicio.enviar_pendientes()
    assert servicio.agenda_repo.find_pendientes_whatsapp.call_args.kwargs == {"desde": activado}


def test_un_error_de_meta_queda_en_el_recordatorio_y_no_lo_marca_enviado():
    agenda = _agenda_pendiente()
    servicio, _, db_maestra = _servicio(agenda)
    error = _respuesta_meta(400, {"error": {
        "message": "Template name does not exist in the translation",
        "code": 132001, "error_data": {"details": "template not found"},
    }})

    with patch.object(whatsapp_proveedores.requests, "request", return_value=error):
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
        whatsapp_proveedores.requests, "request",
        side_effect=whatsapp_proveedores.requests.ConnectionError("sin red"),
    ):
        resultado = servicio.enviar_pendientes()

    assert resultado["exito"] is True
    assert resultado["errores"] == 1
    assert "No se pudo contactar a Meta" in agenda.mensaje_error


def test_sin_telefono_valido_no_se_llama_a_meta():
    agenda = _agenda_pendiente()
    agenda.whatsapp_telefono = "sin número"
    servicio, _, _ = _servicio(agenda)

    with patch.object(whatsapp_proveedores.requests, "request") as llamada:
        resultado = servicio.enviar_pendientes()

    llamada.assert_not_called()
    assert resultado["errores"] == 1
    assert agenda.mensaje_error == "Sin número de teléfono destino"


@pytest.mark.parametrize("cambios, motivo", [
    ({"meta_token_cifrado": None}, "token"),
    ({"meta_phone_number_id": None}, "Phone Number ID"),
    ({"plantilla_nombre": None}, "plantilla"),
])
def test_configuracion_incompleta_no_envia_nada(cambios, motivo):
    agenda = _agenda_pendiente()
    servicio, _, _ = _servicio(agenda, _config(**cambios))

    with patch.object(whatsapp_proveedores.requests, "request") as llamada:
        resultado = servicio.enviar_pendientes()

    llamada.assert_not_called()
    assert resultado["exito"] is False
    assert motivo in resultado["mensaje"]


def test_desactivado_no_envia_y_no_cuenta_como_error_de_la_corrida():
    servicio, _, _ = _servicio(_agenda_pendiente(), _config(activo=False))
    with patch.object(whatsapp_proveedores.requests, "request") as llamada:
        resultado = servicio.enviar_pendientes()
    llamada.assert_not_called()
    assert resultado["exito"] is True and "desactivado" in resultado["mensaje"]


def test_probar_conexion_lee_el_numero_emisor_sin_enviar():
    respuesta = _respuesta_meta(200, {"display_phone_number": "+56 9 2222 2222", "verified_name": "Estudio"})
    with patch.object(whatsapp_proveedores.requests, "request", return_value=respuesta) as llamada:
        texto = MetaWhatsappClient(_config()).probar()

    assert texto == "+56 9 2222 2222 (Estudio)"
    assert llamada.call_args.args[0] == "GET"
    assert llamada.call_args.args[1].endswith("/1234567890")


def test_probar_conexion_con_token_malo_devuelve_el_motivo_de_meta():
    respuesta = _respuesta_meta(401, {"error": {"message": "Invalid OAuth access token.", "code": 190}})
    with patch.object(whatsapp_proveedores.requests, "request", return_value=respuesta):
        with pytest.raises(ErrorMeta, match="Invalid OAuth access token"):
            MetaWhatsappClient(_config()).probar()


# ── Webhook: verificación de la URL y firma ───────────────


def test_el_get_de_verificacion_devuelve_el_desafio_con_el_token_correcto():
    config = _config()
    assert whatsapp_webhook_service.verificar_suscripcion(
        config, "subscribe", "mi-verify-token", "1158201444"
    ) == "1158201444"


@pytest.mark.parametrize("modo, token", [
    ("subscribe", "otro-token"),
    ("subscribe", None),
    ("unsubscribe", "mi-verify-token"),
    (None, "mi-verify-token"),
])
def test_el_get_de_verificacion_rechaza_token_o_modo_incorrecto(modo, token):
    config = _config()
    with pytest.raises(ForbiddenException):
        whatsapp_webhook_service.verificar_suscripcion(config, modo, token, "123")


def test_sin_verify_token_guardado_nada_pasa_la_verificacion():
    config = _config(meta_verify_token_cifrado=None)
    assert token_de_verificacion_valido(config, "") is False
    assert token_de_verificacion_valido(config, "cualquiera") is False


def _firmar(cuerpo: bytes, secreto: str = APP_SECRET) -> str:
    return "sha256=" + hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()


def test_firma_valida_sobre_el_cuerpo_exacto():
    cuerpo = b'{"object":"whatsapp_business_account"}'
    config = _config()
    assert validar_firma_meta(config, cuerpo, _firmar(cuerpo)) is None


def test_firma_de_otro_secreto_o_cuerpo_alterado_se_rechaza():
    cuerpo = b'{"a":1}'
    config = _config()
    assert validar_firma_meta(config, cuerpo, _firmar(cuerpo, "otro")) is not None
    assert validar_firma_meta(config, cuerpo + b" ", _firmar(cuerpo)) is not None
    assert validar_firma_meta(config, cuerpo, None) == "Falta la cabecera X-Hub-Signature-256"


def test_sin_app_secret_o_con_la_validacion_apagada_no_se_exige_firma():
    """Sin el secreto no hay contra qué comparar: rechazarlo todo dejaría el
    webhook mudo (los botones dejarían de hacer efecto sin dejar rastro)."""
    for cambios in ({"meta_app_secret_cifrado": None}, {"validar_firma_webhook": False}):
        config = _config(**cambios)
        assert validar_firma_meta(config, b"{}", None) is None


def test_un_callback_con_firma_falsa_no_abre_ninguna_base_de_cliente():
    """Primero la firma, después el cliente: un callback falso no puede hacernos
    recorrer las bases de los estudios."""
    config = _config()
    with patch.object(whatsapp_webhook_service, "sesion_tenant") as sesion, \
            patch.object(whatsapp_webhook_service, "_resolver_cliente") as resolver:
        with pytest.raises(ForbiddenException):
            whatsapp_webhook_service.procesar_callback(MagicMock(), config, b"{}", "sha256=falsa")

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
    config = _config(validar_firma_webhook=False)
    cuerpo = json.dumps(_callback(estados=[{"id": WAMID, "status": "read"}])).encode()
    with patch.object(whatsapp_webhook_service, "_resolver_cliente") as resolver:
        resultado = whatsapp_webhook_service.procesar_callback(MagicMock(), config, cuerpo, None)

    assert resultado["exito"] is True
    resolver.assert_not_called()


def test_un_cuerpo_que_no_es_json_responde_ok_para_que_meta_no_reintente():
    config = _config(validar_firma_webhook=False)
    assert whatsapp_webhook_service.procesar_callback(MagicMock(), config, b"no es json", None)["exito"] is True


def test_el_boton_se_delega_en_la_base_del_cliente_resuelto():
    config = _config()
    cuerpo = json.dumps(_callback(_boton_plantilla("Resuelto", "0"))).encode()
    servicio = MagicMock()
    servicio.return_value.webhook_whatsapp.return_value = {"exito": True, "mensaje": "resuelto"}

    with patch.object(whatsapp_webhook_service, "_resolver_cliente", return_value="guid-del-7"), \
            patch.object(whatsapp_webhook_service, "sesion_tenant") as sesion, \
            patch.object(whatsapp_webhook_service, "EstadoDiarioService", servicio):
        resultado = whatsapp_webhook_service.procesar_callback(MagicMock(), config, cuerpo, _firmar(cuerpo))

    sesion.assert_called_once_with("guid-del-7")
    servicio.return_value.webhook_whatsapp.assert_called_once()
    assert servicio.return_value.webhook_whatsapp.call_args.args[:3] == (WAMID, "Resuelto", "0")
    assert resultado == {"exito": True, "mensaje": "resuelto"}


def test_un_mensaje_que_nadie_reconoce_responde_ok():
    config = _config(validar_firma_webhook=False)
    cuerpo = json.dumps(_callback(_boton_plantilla())).encode()
    with patch.object(whatsapp_webhook_service, "_resolver_cliente", return_value=None):
        resultado = whatsapp_webhook_service.procesar_callback(MagicMock(), config, cuerpo, None)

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


# ── A qué base se entra ───────────────────────────────────


def _cliente(cliente_id=CLIENTE_ID, estado="listo"):
    return SimpleNamespace(
        cliente_id=cliente_id, guid=f"guid-del-{cliente_id}", estado_aprovisionamiento=estado
    )


def _resolver(cliente_id, envio=None, cliente=None):
    db_maestra = MagicMock()
    db_maestra.query.return_value.filter.return_value.order_by.return_value.first.return_value = envio
    with patch.object(whatsapp_webhook_service, "ClienteRepository") as Repo:
        Repo.return_value.find_by_id.side_effect = lambda id_: cliente or _cliente(id_)
        guid = whatsapp_webhook_service._resolver_cliente(db_maestra, cliente_id, WAMID)
    return guid, db_maestra


def test_el_webhook_de_un_estudio_solo_entra_a_su_base():
    """Aunque el id del mensaje sea de otro: el índice ni se consulta."""
    ajeno = WhatsappEnvio(mensaje_id=WAMID, cliente_id=99)
    guid, db_maestra = _resolver(CLIENTE_ID, envio=ajeno)
    assert guid == "guid-del-7"
    db_maestra.query.assert_not_called()


def test_la_url_antigua_usa_el_indice_y_nada_mas():
    guid, _ = _resolver(None, envio=WhatsappEnvio(mensaje_id=WAMID, cliente_id=3))
    assert guid == "guid-del-3"
    # Un mensaje enviado con la cuenta de un estudio no está en el índice.
    assert _resolver(None, envio=None)[0] is None


def test_un_cliente_a_medio_aprovisionar_no_se_abre():
    assert _resolver(CLIENTE_ID, cliente=_cliente(estado="creando"))[0] is None


# ── La ruta real: el GET de verificación tiene que llegar a su handler ──


def test_las_rutas_publicas_llegan_a_su_handler_sin_sesion():
    """Con una petición real y no mirando las dependencias: si algo exigiera sesión, Meta
    vería 403 "Not authenticated" y no podría validar la URL."""
    from fastapi.testclient import TestClient

    from app.api.v1.endpoints import whatsapp_webhook
    from app.core.database import get_db_maestra
    from app.main import app

    repo = MagicMock()
    repo.return_value.find_by_clave.side_effect = (
        lambda clave: _config() if clave == "clave-del-estudio" else None
    )
    app.dependency_overrides[get_db_maestra] = lambda: MagicMock()
    try:
        with patch.object(whatsapp_webhook, "ConfiguracionWhatsappRepository", repo):
            http = TestClient(app)
            base = "/api/v1/whatsapp/webhook"
            pedir = {"hub.mode": "subscribe", "hub.verify_token": "mi-verify-token",
                     "hub.challenge": "1158201444"}
            ok = http.get(f"{base}/meta/clave-del-estudio", params=pedir)
            mal = http.get(f"{base}/meta/clave-del-estudio", params={**pedir, "hub.verify_token": "x"})
            ajena = [http.post(f"{base}/{p}/otra", json={}).status_code for p in ("meta", "twilio", "whapi")]
            sin_firma = [
                http.post(f"{base}/{p}/clave-del-estudio", json={}).status_code
                for p in ("meta", "twilio", "whapi")
            ]
            whapi = http.post(f"{base}/whapi/clave-del-estudio", json={"messages": []},
                              headers={"X-Webhook-Secreto": "secreto-whapi"})
    finally:
        app.dependency_overrides.pop(get_db_maestra, None)

    assert ok.status_code == 200
    assert ok.text == "1158201444"  # texto plano, tal cual: sin comillas de JSON
    assert ok.headers["content-type"].startswith("text/plain")
    assert mal.status_code == 403 and "Not authenticated" not in mal.text
    assert ajena == [404, 404, 404]
    assert sin_firma == [403, 403, 403]
    assert whapi.status_code == 200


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
    ok = validar_firma_twilio(config, ["http://interna/x", url], params, "0/KCTR6DLpKmkAf8muzZqo1nDgQ=")
    malo = validar_firma_twilio(config, [url], params, "firma-falsa")
    sin = validar_firma_twilio(config, [url], params, None)
    assert ok is None
    assert "inválida" in malo
    assert "Falta la cabecera" in sin


def test_enviar_en_modo_texto_con_twilio_usa_body_y_guarda_el_sid():
    agenda = _agenda_pendiente()
    servicio, db, _ = _servicio(agenda, _config(proveedor="twilio", modo_envio="texto"))
    respuesta = MagicMock(status_code=201)
    respuesta.json.return_value = {"sid": "SM123"}
    with patch.object(whatsapp_proveedores.requests, "request", return_value=respuesta) as llamada:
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
    with patch.object(whatsapp_proveedores.requests, "request", return_value=respuesta) as llamada:
        servicio.enviar_pendientes()
    datos = llamada.call_args.kwargs["data"]
    assert datos["ContentSid"] == "HXabc"
    assert json.loads(datos["ContentVariables"]) == {
        "1": "C-1234-2026", "2": "revisar el escrito", "3": "99",
    }


def test_enviar_en_modo_texto_con_meta_manda_un_mensaje_de_texto():
    agenda = _agenda_pendiente()
    servicio, db, _ = _servicio(agenda, _config(modo_envio="texto", plantilla_nombre=None))
    with patch.object(whatsapp_proveedores.requests, "request", return_value=_respuesta_meta()) as llamada:
        resultado = servicio.enviar_pendientes()
    assert resultado["enviados"] == 1
    cuerpo = llamada.call_args.kwargs["json"]
    assert cuerpo["type"] == "text" and "C-1234-2026" in cuerpo["text"]["body"]
