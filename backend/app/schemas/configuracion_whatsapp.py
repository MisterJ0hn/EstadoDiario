from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class ConfiguracionWhatsappResponse(BaseModel):
    """Los secretos nunca se devuelven: solo si hay uno guardado."""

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
    tiene_whapi_token: bool = False
    plantilla_nombre: str | None
    plantilla_idioma: str | None
    plantilla_botones: str | None
    validar_firma_webhook: bool
    # Las URL del estudio; vacías mientras no haya guardado nada, porque la clave que
    # llevan se genera al guardar por primera vez.
    # La de Meta se pega en su panel como "URL de devolución de llamada".
    url_webhook: str = ""
    # Lo mismo para Twilio: se pega en su consola como "When a message comes in".
    url_webhook_twilio: str = ""
    # La de Whapi la registra el sistema (`/configurar-webhook`).
    url_webhook_whapi: str = ""
    fecha_modificacion: datetime | None = None

    class Config:
        from_attributes = True


class ConfiguracionWhatsappUpdate(BaseModel):
    activo: bool = False
    # Los secretos: vacío o ausente = conservar el que ya está guardado
    meta_token: Optional[str] = None
    meta_verify_token: Optional[str] = None
    meta_app_secret: Optional[str] = None
    meta_phone_number_id: Optional[str] = Field(default=None, max_length=40)
    meta_version_api: Optional[str] = Field(default=None, max_length=10, pattern=r"^v\d+\.\d+$")
    modo_envio: str = Field(default="plantilla", pattern=r"^(plantilla|texto)$")
    proveedor: str = Field(default="meta", pattern=r"^(meta|twilio|whapi)$")
    twilio_account_sid: Optional[str] = Field(default=None, max_length=64)
    # Vacío o ausente = conservar el ya guardado
    twilio_auth_token: Optional[str] = None
    whapi_token: Optional[str] = None
    twilio_numero_whatsapp: Optional[str] = Field(default=None, max_length=40)
    plantilla_content_sid: Optional[str] = Field(default=None, max_length=64)
    plantilla_nombre: Optional[str] = Field(default=None, max_length=100)
    plantilla_idioma: Optional[str] = Field(default=None, max_length=10)
    # Payloads de los botones en orden, separados por coma: "0,60,1440"
    plantilla_botones: Optional[str] = Field(default=None, max_length=100, pattern=r"^\s*\d+(\s*,\s*\d+)*\s*$|^\s*$")
    validar_firma_webhook: bool = True


class EstadoWhatsappResponse(BaseModel):
    """Si los recordatorios van a salir por WhatsApp. Sin nada de la cuenta: esto lo ve
    cualquier usuario del estudio, no solo quien la configura."""

    disponible: bool
    # Si QUIEN PREGUNTA puede entrar a configurarlo; el backend lo exige igual después.
    puede_configurar: bool = False
    proveedor: str | None = None
    motivo: str | None = None


class OperacionResponse(BaseModel):
    exito: bool
    mensaje: str
