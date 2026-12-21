from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class ConfiguracionWhatsappResponse(BaseModel):
    """Los secretos (token, verify token, app secret) nunca se devuelven: solo si hay uno guardado."""

    activo: bool
    tiene_token: bool = False
    meta_phone_number_id: str | None
    tiene_verify_token: bool = False
    tiene_app_secret: bool = False
    meta_version_api: str | None
    modo_envio: str = "plantilla"
    proveedor: str = "meta"
    twilio_account_sid: str | None = None
    tiene_twilio_token: bool = False
    twilio_numero_whatsapp: str | None = None
    plantilla_content_sid: str | None = None
    plantilla_nombre: str | None
    plantilla_idioma: str | None
    plantilla_botones: str | None
    validar_firma_webhook: bool
    # URL pública que hay que pegar en el panel de Meta como "URL de devolución de llamada".
    url_webhook: str
    # Lo mismo para Twilio: se pega en su consola como "When a message comes in".
    url_webhook_twilio: str = ""
    fecha_modificacion: datetime

    class Config:
        from_attributes = True


class ConfiguracionWhatsappUpdate(BaseModel):
    activo: bool = False
    # Los tres secretos: vacío o ausente = conservar el que ya está guardado
    meta_token: Optional[str] = None
    meta_verify_token: Optional[str] = None
    meta_app_secret: Optional[str] = None
    meta_phone_number_id: Optional[str] = Field(default=None, max_length=40)
    meta_version_api: Optional[str] = Field(default=None, max_length=10, pattern=r"^v\d+\.\d+$")
    modo_envio: str = Field(default="plantilla", pattern=r"^(plantilla|texto)$")
    proveedor: str = Field(default="meta", pattern=r"^(meta|twilio)$")
    twilio_account_sid: Optional[str] = Field(default=None, max_length=64)
    # Vacío o ausente = conservar el ya guardado
    twilio_auth_token: Optional[str] = None
    twilio_numero_whatsapp: Optional[str] = Field(default=None, max_length=40)
    plantilla_content_sid: Optional[str] = Field(default=None, max_length=64)
    plantilla_nombre: Optional[str] = Field(default=None, max_length=100)
    plantilla_idioma: Optional[str] = Field(default=None, max_length=10)
    # Payloads de los botones en orden, separados por coma: "0,60,1440"
    plantilla_botones: Optional[str] = Field(default=None, max_length=100, pattern=r"^\s*\d+(\s*,\s*\d+)*\s*$|^\s*$")
    validar_firma_webhook: bool = True


class OperacionResponse(BaseModel):
    exito: bool
    mensaje: str
