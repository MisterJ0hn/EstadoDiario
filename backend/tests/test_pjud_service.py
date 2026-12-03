"""Lógica pura del cliente de api-pjud.codifica.cl, sin red.

`parsear_rol_civil` y `resolver_tribunal` son lo único que puede fallar por un
dato mal formado del Excel (rol raro, nombre de tribunal que no calza con el
catálogo) en vez de por la API misma, así que son lo que vale la pena probar
sin depender de que el servicio externo esté arriba.
"""

import types

import pytest

from app.services.pjud_service import (
    PjudApiError,
    PjudNoEncontrado,
    PjudService,
    _normalizar,
)


class TestParsearRolCivil:
    def test_formato_estandar(self):
        assert PjudService.parsear_rol_civil("C-10825-2026") == ("C", 10825, 2026)

    def test_tipo_de_varias_letras(self):
        # No medido en la cartera real, pero el schema de la API permite hasta
        # 4 caracteres de tipo.
        assert PjudService.parsear_rol_civil("EXH-17-2021") == ("EXH", 17, 2021)

    def test_espacios_de_sobra_no_rompen_el_parseo(self):
        assert PjudService.parsear_rol_civil("  C-17-2021  ") == ("C", 17, 2021)

    def test_tipo_queda_en_mayusculas(self):
        assert PjudService.parsear_rol_civil("c-17-2021") == ("C", 17, 2021)

    @pytest.mark.parametrize(
        "rol",
        [None, "", "17-2021", "C-17", "C--2021", "C-17-21", "T-720-2020-1"],
    )
    def test_formato_invalido_se_rechaza(self, rol):
        with pytest.raises(PjudApiError):
            PjudService.parsear_rol_civil(rol)


class TestNormalizar:
    def test_ignora_acentos_mayusculas_y_espacios_de_sobra(self):
        assert _normalizar("  23° Juzgado Civil de Santiago  ") == _normalizar(
            "23º JUZGADO CIVIL DE SANTIAGO"
        )

    def test_nombres_distintos_no_calzan(self):
        assert _normalizar("1° Juzgado Civil de Santiago") != _normalizar(
            "2° Juzgado Civil de Santiago"
        )


class TestResolverTribunal:
    """`resolver_tribunal` no llama a la red directamente: usa
    `_obtener_catalogo`, que sí lo hace. Se reemplaza por un catálogo fijo para
    probar solo el calce de nombres."""

    CATALOGO = [
        {
            "id": 5,
            "nombre": "C.A. de Santiago",
            "tribunales": [
                {"id": 101, "nombre": "23° Juzgado Civil de Santiago"},
                {"id": 102, "nombre": "1° Juzgado Civil de Santiago"},
            ],
        },
    ]

    def _servicio(self, monkeypatch) -> PjudService:
        monkeypatch.setattr(
            "app.services.pjud_service.settings.PJUD_API_EMAIL", "bot@codifica.cl"
        )
        monkeypatch.setattr(
            "app.services.pjud_service.settings.PJUD_API_PASSWORD", "x"
        )
        servicio = PjudService()
        monkeypatch.setattr(
            servicio, "_obtener_catalogo", lambda competencia="civil": self.CATALOGO
        )
        return servicio

    def test_calza_por_nombre_exacto(self, monkeypatch):
        servicio = self._servicio(monkeypatch)
        assert servicio.resolver_tribunal("23° Juzgado Civil de Santiago") == (5, 101)

    def test_calza_ignorando_acentos_y_simbolo_de_grado(self, monkeypatch):
        servicio = self._servicio(monkeypatch)
        # "º" en vez de "°", como puede llegar de una fuente distinta al Excel.
        assert servicio.resolver_tribunal("23º Juzgado Civil de Santiago") == (5, 101)

    def test_tribunal_desconocido_da_error_claro(self, monkeypatch):
        servicio = self._servicio(monkeypatch)
        with pytest.raises(PjudApiError, match="no está en el catálogo"):
            servicio.resolver_tribunal("Tribunal Que No Existe")


class TestPjudServiceApagado:
    def test_sin_credenciales_no_se_puede_instanciar(self, monkeypatch):
        monkeypatch.setattr("app.services.pjud_service.settings.PJUD_API_EMAIL", "")
        monkeypatch.setattr("app.services.pjud_service.settings.PJUD_API_PASSWORD", "")
        with pytest.raises(PjudApiError):
            PjudService()


def _causa_civil(rol="C-6181-2026", tribunal="1° Juzgado Civil de Puente Alto"):
    return types.SimpleNamespace(id=1, materia="Civil", rol=rol, tribunal=tribunal)


_CREDS = {"rut": "17314741", "clave": "secreta", "metodo_login": 1}


class TestObtenerDetalle:
    """`obtener_detalle` orquesta 2-3 llamadas a `_request`. Se reemplaza
    `_request` por un doble que responde según la ruta, para probar el manejo
    del scrape asíncrono del proveedor sin tocar la red."""

    def _servicio(self, monkeypatch, respuestas: dict) -> PjudService:
        monkeypatch.setattr("app.services.pjud_service.settings.PJUD_API_EMAIL", "bot@x.cl")
        monkeypatch.setattr("app.services.pjud_service.settings.PJUD_API_PASSWORD", "x")
        servicio = PjudService()
        monkeypatch.setattr(servicio, "_obtener_catalogo", lambda competencia="civil": [
            {"id": 91, "nombre": "C.A. de San Miguel", "tribunales": [
                {"id": 364, "nombre": "1° Juzgado Civil de Puente Alto"},
            ]},
        ])
        self.llamadas: list[str] = []

        def fake_request(metodo, ruta, **kwargs):
            self.llamadas.append(ruta)
            valor = respuestas[ruta]
            if isinstance(valor, Exception):
                raise valor
            return valor

        monkeypatch.setattr(servicio, "_request", fake_request)
        return servicio

    def test_causa_nunca_vista_encola_y_devuelve_sincronizando(self, monkeypatch):
        servicio = self._servicio(monkeypatch, {
            "/consultar_civil": PjudNoEncontrado("no está"),
            "/sincronizar_civil": {"exito": True},
        })
        resultado = servicio.obtener_detalle(_causa_civil(), credenciales_dueno=_CREDS)
        assert resultado["estado"] == "sincronizando"
        assert "/sincronizar_civil" in self.llamadas
        # El diagnóstico explica el 404 y el resultado del sync, para la consola.
        assert "consultar_civil: 404" in resultado["diagnostico"]
        assert "sincronizar_civil: 200" in resultado["diagnostico"]

    def test_sin_credenciales_del_dueno_sincroniza_igual(self, monkeypatch):
        """api-pjud sincroniza sin login: sin clave NO se corta el flujo."""
        servicio = self._servicio(monkeypatch, {
            "/consultar_civil": PjudNoEncontrado("no está"),
            "/sincronizar_civil": {"exito": True},
        })
        resultado = servicio.obtener_detalle(_causa_civil(), credenciales_dueno=None)
        assert resultado["estado"] == "sincronizando"
        assert "/sincronizar_civil" in self.llamadas

    def test_sincronizar_manda_rut_clave_y_metodo(self, monkeypatch):
        cuerpos: list[dict] = []
        servicio = self._servicio(monkeypatch, {
            "/consultar_civil": {"causa": {"estado": "Sincronizando", "cuadernos": []}},
            "/sincronizar_civil": {"exito": True},
        })
        original = servicio._request

        def espia(metodo, ruta, **kwargs):
            if ruta == "/sincronizar_civil":
                cuerpos.append(kwargs.get("json"))
            return original(metodo, ruta, **kwargs)

        monkeypatch.setattr(servicio, "_request", espia)
        servicio.obtener_detalle(_causa_civil(), credenciales_dueno=_CREDS)
        assert cuerpos and cuerpos[0]["rut"] == "17314741"
        assert cuerpos[0]["clave"] == "secreta"
        assert cuerpos[0]["metodo_login"] == 1

    def test_sincronizar_manda_callback_url_y_guarda_job_id(self, monkeypatch):
        monkeypatch.setattr(
            "app.services.pjud_service.settings.PUBLIC_BASE_URL", "https://ed.temposoft.cl/"
        )
        cuerpos: list[dict] = []
        servicio = self._servicio(monkeypatch, {
            "/consultar_civil": PjudNoEncontrado("no está"),
            "/sincronizar_civil": {"exito": True, "job_id": "xxssw2232"},
        })
        original = servicio._request

        def espia(metodo, ruta, **kwargs):
            if ruta == "/sincronizar_civil":
                cuerpos.append(kwargs.get("json"))
            return original(metodo, ruta, **kwargs)

        monkeypatch.setattr(servicio, "_request", espia)
        resultado = servicio.obtener_detalle(_causa_civil(), credenciales_dueno=_CREDS)
        assert cuerpos[0]["callback_url"] == "https://ed.temposoft.cl/api/v1/causas/pjud/callback"
        assert servicio.job_id == "xxssw2232"
        assert "job_id=xxssw2232" in resultado["diagnostico"]
        # La clave sigue tapada en el diagnóstico.
        assert "secreta" not in resultado["diagnostico"]

    def test_sincronizar_sin_job_id_no_rompe(self, monkeypatch):
        servicio = self._servicio(monkeypatch, {
            "/consultar_civil": PjudNoEncontrado("no está"),
            "/sincronizar_civil": {"exito": True},
        })
        resultado = servicio.obtener_detalle(_causa_civil(), credenciales_dueno=None)
        assert servicio.job_id is None
        assert resultado["estado"] == "sincronizando"

    def test_causa_en_proceso_devuelve_sincronizando(self, monkeypatch):
        servicio = self._servicio(monkeypatch, {
            "/consultar_civil": {"causa": {
                "estado": "Sincronizando", "cuadernos": [],
                "detalle_estado": "Procesando cuaderno 2 de 3",
            }},
            "/sincronizar_civil": {"exito": True},
        })
        resultado = servicio.obtener_detalle(_causa_civil(), credenciales_dueno=_CREDS)
        assert resultado["estado"] == "sincronizando"
        assert resultado["detalle_estado"] == "Procesando cuaderno 2 de 3"

    def test_sincronizando_con_cabecera_devuelve_datos_parciales(self, monkeypatch):
        # El proveedor ya expuso la cabecera y un cuaderno, pero sigue en
        # "Sincronizando": se devuelve la causa y la historia que ya haya, con
        # el estado sincronizando para que el aviso quede arriba.
        servicio = self._servicio(monkeypatch, {
            "/consultar_civil": {"causa": {
                "identificador": "abc", "estado": "Sincronizando",
                "detalle_estado": "Procesando cuaderno 1 de 2",
                "cuadernos": [{"id": 1, "nombre": "Principal"}],
            }},
            "/sincronizar_civil": {"exito": True},
            "/consultar_movimientos_civil": {
                "historia": [{"folio": 1, "doc": [], "anexo": []}],
                "litigantes": [], "notificaciones": [],
                "escritos_resolver": [], "exhortos": [],
            },
        })
        resultado = servicio.obtener_detalle(_causa_civil(), credenciales_dueno=_CREDS)
        assert resultado["estado"] == "sincronizando"
        assert resultado["causa"]["identificador"] == "abc"
        assert resultado["cuaderno_consultado_id"] == 1
        assert len(resultado["historia"]) == 1

    def test_sincronizando_sin_movimientos_aun_no_falla(self, monkeypatch):
        servicio = self._servicio(monkeypatch, {
            "/consultar_civil": {"causa": {
                "identificador": "abc", "estado": "Sincronizando",
                "cuadernos": [{"id": 1, "nombre": "Principal"}],
            }},
            "/sincronizar_civil": {"exito": True},
            "/consultar_movimientos_civil": PjudNoEncontrado("aún no"),
        })
        resultado = servicio.obtener_detalle(_causa_civil(), credenciales_dueno=_CREDS)
        assert resultado["estado"] == "sincronizando"
        assert resultado["causa"]["identificador"] == "abc"
        assert resultado["historia"] == []

    def test_sync_con_error_devuelve_estado_error_y_detalle(self, monkeypatch):
        servicio = self._servicio(monkeypatch, {
            "/consultar_civil": {"causa": {
                "estado": "Error", "cuadernos": [],
                "detalle_estado": "No se pudo iniciar sesión en el OJV: clave incorrecta",
            }},
        })
        resultado = servicio.obtener_detalle(_causa_civil(), credenciales_dueno=_CREDS)
        assert resultado["estado"] == "error"
        assert "clave incorrecta" in resultado["detalle_estado"]
        # No reintenta solo: no llama a /sincronizar_civil.
        assert "/sincronizar_civil" not in self.llamadas

    def test_causa_lista_trae_las_secciones(self, monkeypatch):
        servicio = self._servicio(monkeypatch, {
            "/consultar_civil": {"causa": {
                "identificador": "abc", "estado": "Completo",
                "cuadernos": [{"id": 1, "nombre": "Principal"}],
            }},
            "/consultar_movimientos_civil": {
                "historia": [{
                    "folio": 1,
                    "doc": [{"doc": "https://x/f1.pdf"}, {"doc2": "https://x/cert.pdf"}],
                    "anexo": [],
                }],
                "litigantes": [{"participante": "DTE"}],
                "notificaciones": [],
                "escritos_resolver": [],
                "exhortos": [{"rol_origen": "C-1-2020"}],
            },
        })
        # Una causa lista NO necesita credenciales: no se sincroniza.
        resultado = servicio.obtener_detalle(_causa_civil(), credenciales_dueno=None)
        assert resultado["estado"] == "listo"
        assert resultado["cuaderno_consultado_id"] == 1
        assert resultado["historia"][0]["documentos"] == [
            {"url": "https://x/f1.pdf", "tipo": "principal", "color": None},
            {"url": "https://x/cert.pdf", "tipo": "certificado", "color": None},
        ]
        assert resultado["exhortos"][0]["rol_origen"] == "C-1-2020"

    def test_url_de_documento_se_arma_si_viene_solo_el_nombre(self, monkeypatch):
        servicio = self._servicio(monkeypatch, {})
        url = servicio._url_documento("folio1.pdf", "abc-123", 2)
        assert url.endswith("/public/abc-123/2/folio1.pdf")

    @pytest.mark.parametrize(
        "doc, esperado",
        [
            (None, []),
            ("", []),
            ([], []),
            ("f1.pdf", [("f1.pdf", "principal")]),
            (
                [{"doc": "a.pdf"}, {"doc2": "cert.pdf"}],
                [("a.pdf", "principal"), ("cert.pdf", "certificado")],
            ),
            ([{"doc2": "cert.pdf"}], [("cert.pdf", "certificado")]),
            ([{"doc": "a.pdf"}, {"doc": ""}], [("a.pdf", "principal")]),
            (
                ["a.pdf", "b.pdf"],
                [("a.pdf", "principal"), ("b.pdf", "certificado")],
            ),
        ],
    )
    def test_docs_de_tramite_normaliza_las_formas_del_proveedor(self, doc, esperado):
        assert [(c, t) for c, t, _ in PjudService._docs_de_tramite(doc)] == esperado

    def test_docs_de_tramite_conserva_el_color_del_proveedor(self):
        doc = [{"doc": "a.pdf", "color": "#ffddee"}, {"doc": "b.pdf"}]
        assert PjudService._docs_de_tramite(doc) == [
            ("a.pdf", "principal", "#ffddee"), ("b.pdf", "principal", None),
        ]

    def test_materia_no_civil_se_rechaza(self, monkeypatch):
        servicio = self._servicio(monkeypatch, {})
        causa = types.SimpleNamespace(id=1, materia="Laboral", rol="C-1-2020", tribunal="x")
        with pytest.raises(PjudApiError, match="Civiles"):
            servicio.obtener_detalle(causa)


class TestAbrirDocumento:
    """El endpoint que reenvía el PDF al navegador confía en que
    `abrir_documento` no deje pedir cualquier URL: solo `/public/...` del
    proveedor, mismo esquema y host que `PJUD_API_BASE_URL`."""

    def _servicio(self, monkeypatch) -> PjudService:
        monkeypatch.setattr(
            "app.services.pjud_service.settings.PJUD_API_EMAIL", "bot@codifica.cl"
        )
        monkeypatch.setattr("app.services.pjud_service.settings.PJUD_API_PASSWORD", "x")
        return PjudService()

    @pytest.mark.parametrize(
        "url",
        [
            None,
            "",
            "http://evil.com/public/x.pdf",
            "ftp://api-pjud.codifica.cl/public/x.pdf",
            "http://api-pjud.codifica.cl/privado/x.pdf",
            "http://api-pjud.codifica.cl/public/../secreto",
        ],
    )
    def test_rechaza_lo_que_no_es_public_del_proveedor(self, monkeypatch, url):
        servicio = self._servicio(monkeypatch)
        with pytest.raises(PjudApiError):
            servicio.abrir_documento(url)

    def test_https_del_detalle_se_rehace_contra_la_base_http(self, monkeypatch):
        # El detalle trae los documentos con `https://` y un certificado que no
        # valida; la petición debe rehacerse contra PJUD_API_BASE_URL (`http`).
        servicio = self._servicio(monkeypatch)
        capturado: dict = {}

        class _Resp:
            status_code = 200
            headers: dict = {}

            def iter_content(self, chunk_size=0):
                yield b"pdf"

            def close(self):
                pass

        def _fake_get(url, **kw):
            capturado["url"] = url
            return _Resp()

        monkeypatch.setattr("app.services.pjud_service.requests.get", _fake_get)
        resp = servicio.abrir_documento(
            "https://api-pjud.codifica.cl/public/abc/2/f1.pdf"
        )
        assert capturado["url"] == "http://api-pjud.codifica.cl/public/abc/2/f1.pdf"
        assert b"".join(resp.iter_content()) == b"pdf"

    def test_documento_con_el_host_anterior_se_pide_al_host_nuevo(self, monkeypatch):
        # Detalles ya guardados traen URLs del dominio viejo (codifica.cl): se
        # aceptan y se piden contra PJUD_API_BASE_URL (temposoft.cl).
        servicio = self._servicio(monkeypatch)
        monkeypatch.setattr(servicio, "_base_url", "https://api-pjud.temposoft.cl")
        monkeypatch.setattr(
            "app.services.pjud_service.settings.PJUD_API_BASE_URL", "https://api-pjud.temposoft.cl"
        )
        monkeypatch.setattr(
            "app.services.pjud_service.settings.PJUD_API_HOSTS_ANTERIORES", "api-pjud.codifica.cl"
        )
        capturado: dict = {}

        class _Resp:
            status_code = 200
            headers: dict = {}

            def close(self):
                pass

        def _fake_get(url, **kw):
            capturado["url"] = url
            return _Resp()

        monkeypatch.setattr("app.services.pjud_service.requests.get", _fake_get)
        servicio.abrir_documento("https://api-pjud.codifica.cl/public/abc/certificado_envio.pdf")
        assert capturado["url"] == "https://api-pjud.temposoft.cl/public/abc/certificado_envio.pdf"
        with pytest.raises(PjudApiError):
            servicio.abrir_documento("https://otro-host.cl/public/abc/x.pdf")

    def test_reenvia_un_public_del_proveedor(self, monkeypatch):
        servicio = self._servicio(monkeypatch)
        capturado: dict = {}

        class _Resp:
            status_code = 200
            headers = {"Content-Length": "3"}

            def iter_content(self, chunk_size=0):
                yield b"pdf"

            def close(self):
                capturado["cerrado"] = True

        def _fake_get(url, **kw):
            capturado["url"] = url
            return _Resp()

        monkeypatch.setattr("app.services.pjud_service.requests.get", _fake_get)
        resp = servicio.abrir_documento(
            "http://api-pjud.codifica.cl/public/abc/2/f1.pdf"
        )
        assert capturado["url"] == "http://api-pjud.codifica.cl/public/abc/2/f1.pdf"
        assert b"".join(resp.iter_content()) == b"pdf"

    def test_404_del_proveedor_es_no_encontrado(self, monkeypatch):
        servicio = self._servicio(monkeypatch)

        class _Resp:
            status_code = 404
            headers: dict = {}

            def close(self):
                pass

        monkeypatch.setattr(
            "app.services.pjud_service.requests.get", lambda *a, **k: _Resp()
        )
        with pytest.raises(PjudNoEncontrado):
            servicio.abrir_documento("http://api-pjud.codifica.cl/public/abc/2/f1.pdf")
