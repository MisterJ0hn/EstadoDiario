"""La cuenta de WhatsApp de cada estudio y el proveedor Whapi.

SQLite en memoria para lo que se guarda; `requests` simulado para lo que se envía.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.crypto import cifrar, descifrar
from app.core.deps import require_configura_whatsapp
from app.core.exceptions import BadRequestException, ForbiddenException
from app.models.maestra.cliente import Cliente
from app.models.maestra.configuracion_whatsapp import ConfiguracionWhatsapp
from app.models.maestra.whatsapp_envio import WhatsappEnvio
from app.models.maestra.whatsapp_log import WhatsappLog
from app.repositories.configuracion_whatsapp_repository import ConfiguracionWhatsappRepository
from app.schemas.configuracion_whatsapp import ConfiguracionWhatsappUpdate
from app.services import (
    whapi_webhook_service,
    whatsapp_log_service,
    whatsapp_proveedores,
    whatsapp_webhook_service,
)
from app.services.configuracion_whatsapp_service import ConfiguracionWhatsappService
from app.services.whatsapp_proveedores import (
    CABECERA_WHAPI,
    ErrorMeta,
    Recordatorio,
    WhapiWhatsappClient,
)

NUMERO = "56911111111"
RECORDATORIO = Recordatorio(
    telefono="+56 9 1111 1111", rol="C-1-2026", detalle="revisar", movimiento_id=99, texto="Rol: C-1-2026"
)


@pytest.fixture()
def Sesion():
    engine = create_engine(
        "sqlite:///:memory:", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    ConfiguracionWhatsapp.metadata.create_all(bind=engine, tables=[
        t.__table__ for t in (Cliente, ConfiguracionWhatsapp, WhatsappEnvio, WhatsappLog)
    ])
    fabrica = sessionmaker(bind=engine, autoflush=False)
    with patch.object(whatsapp_log_service, "SesionMaestra", fabrica):
        yield fabrica


@pytest.fixture()
def db(Sesion):
    sesion = Sesion()
    yield sesion
    sesion.close()


def _guardar(db, cliente_id=1, **datos):
    return ConfiguracionWhatsappService(db, cliente_id).guardar(ConfiguracionWhatsappUpdate(**datos))


def _respuesta(estado=200, cuerpo=None):
    r = MagicMock(status_code=estado)
    r.json.return_value = cuerpo if cuerpo is not None else {}
    return r


# ── Configuración ─────────────────────────────────────────


def test_consultar_no_crea_la_cuenta_y_guardar_crea_la_del_estudio(db):
    servicio = ConfiguracionWhatsappService(db, 1)
    assert servicio.obtener().url_webhook_whapi == ""
    assert servicio.estado().disponible is False
    assert db.query(ConfiguracionWhatsapp).count() == 0

    _guardar(db, cliente_id=1, proveedor="whapi", whapi_token="uno")
    _guardar(db, cliente_id=2, proveedor="twilio")
    repo = ConfiguracionWhatsappRepository(db)
    una, otra = repo.find_by_cliente(1), repo.find_by_cliente(2)
    assert una.webhook_clave != otra.webhook_clave and len(una.webhook_clave) >= 32
    assert repo.find_by_clave(una.webhook_clave).cliente_id == 1
    assert repo.find_by_cliente(3) is None


def test_la_fila_antigua_de_la_plataforma_no_le_sirve_a_ningun_estudio(db):
    db.add(ConfiguracionWhatsapp(activo=True, meta_token_cifrado=cifrar("t"), webhook_clave="x"))
    db.commit()
    repo = ConfiguracionWhatsappRepository(db)
    assert repo.find_by_cliente(1) is None
    assert repo.find_by_clave("x") is None
    assert repo.find_antigua_plataforma() is not None


def test_los_secretos_no_vuelven_y_vacio_conserva_el_guardado(db):
    respuesta = _guardar(db, proveedor="whapi", whapi_token="super-secreto")
    clave = ConfiguracionWhatsappRepository(db).find_by_cliente(1).webhook_clave
    assert respuesta.tiene_whapi_token is True
    assert "super-secreto" not in respuesta.model_dump_json()

    _guardar(db, proveedor="whapi", whapi_token="", activo=True)
    config = ConfiguracionWhatsappRepository(db).find_by_cliente(1)
    assert descifrar(config.whapi_token_cifrado) == "super-secreto"
    assert config.webhook_clave == clave  # la URL ya está pegada en el proveedor


@pytest.mark.parametrize("datos, motivo", [
    ({"proveedor": "whapi"}, "token del canal"),
    ({"proveedor": "meta", "meta_token": "t"}, "Phone Number ID"),
    ({"proveedor": "twilio", "twilio_account_sid": "AC", "twilio_auth_token": "t",
      "twilio_numero_whatsapp": "+1"}, "Content SID"),
])
def test_no_se_activa_una_cuenta_incompleta(db, datos, motivo):
    with pytest.raises(BadRequestException) as error:
        _guardar(db, activo=True, **datos)
    assert motivo in error.value.detail


def test_se_anota_cuando_se_activo_y_no_se_mueve_al_guardar_de_nuevo(db):
    _guardar(db, proveedor="whapi", whapi_token="t")
    repo = ConfiguracionWhatsappRepository(db)
    assert repo.find_by_cliente(1).activado_en is None
    _guardar(db, proveedor="whapi", activo=True)
    primera = repo.find_by_cliente(1).activado_en
    _guardar(db, proveedor="whapi", activo=True)
    assert primera is not None and repo.find_by_cliente(1).activado_en == primera
    assert ConfiguracionWhatsappService(db, 1).estado().disponible is True


def test_sin_el_permiso_no_se_entra():
    con = SimpleNamespace(puede_configurar_whatsapp=True)
    assert require_configura_whatsapp(con) is con
    with pytest.raises(HTTPException) as error:
        require_configura_whatsapp(SimpleNamespace(puede_configurar_whatsapp=False))
    assert error.value.status_code == 403


def test_toda_la_configuracion_exige_el_permiso():
    from app.main import app

    def llamables(dependant):
        yield dependant.call
        for d in dependant.dependencies:
            yield from llamables(d)

    rutas = [r for r in app.routes if getattr(r, "path", "").startswith("/api/v1/configuracion-whatsapp")]
    assert len(rutas) == 4
    for ruta in rutas:
        assert require_configura_whatsapp in list(llamables(ruta.dependant)), ruta.path


@pytest.mark.parametrize("libre, corridas", [(True, 1), (False, 0)])
def test_dos_corridas_del_job_no_se_superponen(libre, corridas):
    from app.jobs import enviar_recordatorios_whatsapp as job

    with patch.object(job, "engine_maestro") as engine, patch.object(job, "setup_logging"), \
            patch.object(job, "_enviar_a_todos", return_value=0) as enviar, \
            patch("sys.argv", ["job"]):
        conexion = engine.connect.return_value.__enter__.return_value
        conexion.execute.return_value.scalar.return_value = libre
        assert job.main() == 0
    assert enviar.call_count == corridas
    ordenes = [str(c.args[0]) for c in conexion.execute.call_args_list]
    assert any("unlock" in o for o in ordenes) is libre


# ── Whapi: lo que sale ────────────────────────────────────


def _whapi(**cambios):
    return SimpleNamespace(**{**dict(
        cliente_id=1, whapi_token_cifrado=cifrar("token"), modo_envio="plantilla",
        webhook_secreto_cifrado=cifrar("secreto"),
    ), **cambios})


def _llamar(funcion, *respuestas):
    with patch.object(whatsapp_proveedores.requests, "request", side_effect=respuestas) as llamada:
        return funcion(), llamada


def test_whapi_envia_con_botones():
    id_, llamada = _llamar(
        lambda: WhapiWhatsappClient(_whapi()).enviar(RECORDATORIO),
        _respuesta(200, {"sent": True, "message": {"id": "ABC-1"}}),
    )
    assert id_ == "ABC-1"
    assert llamada.call_args.args == ("POST", "https://gate.whapi.cloud/messages/interactive")
    assert llamada.call_args.kwargs["headers"] == {"Authorization": "Bearer token"}
    cuerpo = llamada.call_args.kwargs["json"]
    assert (cuerpo["to"], cuerpo["type"], cuerpo["body"]) == (NUMERO, "button", {"text": "Rol: C-1-2026"})
    botones = cuerpo["action"]["buttons"]
    assert [b["title"] for b in botones] == ["Resuelto", "Recordar en 5 min", "Recordar en 15 min"]
    assert all(b["type"] == "quick_reply" and len(b["title"]) <= 25 for b in botones)


def test_whapi_en_modo_texto():
    _, llamada = _llamar(
        lambda: WhapiWhatsappClient(_whapi(modo_envio="texto")).enviar(RECORDATORIO),
        _respuesta(200, {"message": {"id": "ABC-1"}}),
    )
    assert llamada.call_args.args[1].endswith("/messages/text")
    assert llamada.call_args.kwargs["json"] == {"to": NUMERO, "body": "Rol: C-1-2026"}


@pytest.mark.parametrize("estado, texto", [(401, "vinculado"), (402, "plan de prueba"), (429, "rápido")])
def test_whapi_explica_sus_errores(estado, texto):
    with pytest.raises(ErrorMeta, match=texto) as error:
        _llamar(lambda: WhapiWhatsappClient(_whapi()).enviar(RECORDATORIO),
                _respuesta(estado, {"error": {"code": estado, "message": "no"}}))
    assert error.value.codigo == str(estado)


def test_whapi_probar_distingue_un_canal_sin_vincular():
    texto, _ = _llamar(
        WhapiWhatsappClient(_whapi()).probar,
        _respuesta(200, {"status": {"code": 4, "text": "AUTH"}, "user": {"id": NUMERO, "name": "Estudio"}}),
    )
    assert texto == f"Número vinculado: +{NUMERO} (Estudio)"
    with pytest.raises(ErrorMeta, match="código QR"):
        _llamar(WhapiWhatsappClient(_whapi()).probar, _respuesta(200, {"status": {"text": "QR"}}))


def test_configurar_el_webhook_conserva_lo_demas_del_canal():
    """El PATCH reemplaza la lista y resetea lo que no se manda."""
    otro = {"url": "https://otro.cl/hook", "events": [{"type": "calls", "method": "post"}]}
    viejo = {"url": "https://app.cl/api/v1/whatsapp/webhook/whapi/vieja"}
    _, llamada = _llamar(
        lambda: WhapiWhatsappClient(_whapi()).configurar_webhook(
            "https://app.cl/api/v1/whatsapp/webhook/whapi/nueva", "secreto"),
        _respuesta(200, {"offline_mode": True, "proxy": None, "webhooks": [otro, viejo]}),
        _respuesta(200, {}),
    )
    assert llamada.call_args.args[0] == "PATCH"
    enviado = llamada.call_args.kwargs["json"]
    assert enviado["offline_mode"] is True and "proxy" not in enviado
    assert enviado["webhooks"][0] == otro
    [nuestro] = enviado["webhooks"][1:]
    assert nuestro["url"].endswith("/nueva")
    assert nuestro["headers"] == {CABECERA_WHAPI: "secreto"}
    assert {ev["type"] for ev in nuestro["events"]} == {"messages", "statuses"}


# ── Whapi: lo que llega ───────────────────────────────────


def _boton(**cambios):
    # Ejemplo de su documentación.
    return {**{
        "id": "r-1", "from_me": False, "type": "reply", "chat_id": f"{NUMERO}@s.whatsapp.net",
        "timestamp": 1726126124, "from": NUMERO, "from_name": "Ana",
        "reply": {"type": "buttons_reply",
                  "buttons_reply": {"id": "ButtonsV3:15", "title": "Recordar en 15 min"}},
        "context": {"quoted_id": "ABC-1"},
    }, **cambios}


def _texto(id_, **cambios):
    return _boton(id=id_, type="text", text={"body": "hola"}, reply=None, context=None, **cambios)


def _callback(datos, secreto="secreto"):
    with patch.object(whatsapp_webhook_service, "_resolver_cliente", return_value="guid") as resolver, \
            patch.object(whatsapp_webhook_service, "sesion_tenant"), \
            patch.object(whatsapp_webhook_service, "EstadoDiarioService") as Servicio:
        Servicio.return_value.webhook_whatsapp.return_value = {"exito": True, "mensaje": "hecho"}
        respuesta = whapi_webhook_service.procesar_callback(MagicMock(), _whapi(), datos, secreto)
    return respuesta, Servicio.return_value.webhook_whatsapp, resolver


def _enviado(numero=NUMERO, mensaje_id="ABC-1", cliente_id=1):
    whatsapp_log_service.registrar_envio(
        proveedor="whapi", cliente_id=cliente_id, agenda_id=10, numero=numero, contacto="Ana Pérez",
        rol="C-1-2026", texto="Recordatorio", mensaje_id=mensaje_id,
    )


def _recibidos(db):
    db.expire_all()
    return db.query(WhatsappLog).filter(WhatsappLog.tipo == "recibido").order_by(WhatsappLog.id).all()


@pytest.mark.parametrize("secreto", [None, "", "otro", "ñandú"])
def test_whapi_sin_la_cabecera_correcta_no_hace_nada(db, secreto):
    _enviado()
    with pytest.raises(ForbiddenException):
        _callback({"messages": [_boton()]}, secreto)
    assert _recibidos(db) == []


def test_whapi_un_boton_llega_a_la_base_del_estudio(db):
    _enviado()
    respuesta, aplicar, resolver = _callback({"messages": [_boton()]})
    assert respuesta == {"exito": True, "mensaje": "hecho"}
    assert resolver.call_args.args[1:] == (1, "ABC-1")
    assert aplicar.call_args.args[:3] == ("ABC-1", "Recordar en 15 min", "15")
    [fila] = _recibidos(db)
    assert (fila.texto, fila.rol, fila.contacto) == ("Recordar en 15 min", "C-1-2026", "Ana Pérez")


def test_whapi_no_guarda_los_chats_ajenos_al_sistema(db):
    """El número es un WhatsApp común: lo privado de su dueño no se registra."""
    _enviado()
    _enviado(numero="56933333333", mensaje_id="ABC-2", cliente_id=2)  # de otro estudio
    _, aplicar, _ = _callback({"messages": [
        _texto("si"),
        _texto("desconocido", **{"from": "56922222222"}),
        _texto("de-otro-estudio", **{"from": "56933333333"}),
        _texto("grupo", chat_id="123@g.us"),
        _boton(id="propio", from_me=True),
    ]})
    assert [f.mensaje_id for f in _recibidos(db)] == ["si"]
    aplicar.assert_not_called()


def test_whapi_una_respuesta_con_remitente_oculto_queda_en_su_conversacion(db):
    _enviado()
    _callback({"messages": [_boton(**{"from": "998877665544@lid"})]})
    assert _recibidos(db)[0].numero == NUMERO


def test_whapi_avisos_de_entrega(db):
    _enviado()
    _enviado(mensaje_id="ABC-2")
    _callback({"statuses": [
        {"id": "ABC-1", "code": 4, "status": "read"},
        {"id": "ABC-2", "code": 0, "status": "failed", "errors": [{"code": 463, "message": "bloqueado"}]},
    ]})
    db.expire_all()
    uno, dos = db.query(WhatsappLog).order_by(WhatsappLog.id)
    assert uno.estado == "leido"
    assert (dos.tipo, dos.error_codigo, dos.error_motivo) == ("erroneo", "463", "bloqueado")


@pytest.mark.parametrize("datos", [
    {}, {"messages": None}, {"messages": [None, {}]}, {"statuses": "x"},
    {"messages": [{"type": "reply", "reply": None, "context": "x"}]},
])
def test_whapi_un_callback_deforme_no_bota_el_webhook(db, datos):
    assert _callback(datos)[0]["exito"] is True
