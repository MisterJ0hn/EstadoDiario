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
    plantilla_nombre: str | None
    plantilla_idioma: str | None
    plantilla_botones: str | None
    validar_firma_webhook: bool
    # URL pública que hay que pegar en el panel de Meta como "URL de devolución de llamada".
    url_webhook: str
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
    plantilla_nombre: Optional[str] = Field(default=None, max_length=100)
    plantilla_idioma: Optional[str] = Field(default=None, max_length=10)
    # Payloads de los botones en orden, separados por coma: "0,60,1440"
    plantilla_botones: Optional[str] = Field(default=None, max_length=100, pattern=r"^\s*\d+(\s*,\s*\d+)*\s*$|^\s*$")
    validar_firma_webhook: bool = True


class OperacionResponse(BaseModel):
    exito: bool
    mensaje: str
