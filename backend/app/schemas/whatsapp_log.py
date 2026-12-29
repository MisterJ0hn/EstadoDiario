"""Contrato de la pantalla de WhatsApp. Es el mismo en la API de los estudios y en
la de administración: las tres aplicaciones dibujan con el mismo componente."""

from datetime import date, datetime

from pydantic import BaseModel


class WhatsappCitaResponse(BaseModel):
    """El mensaje al que contesta una respuesta de botón."""

    id: int
    texto: str | None = None


class WhatsappMensajeResponse(BaseModel):
    id: int
    fecha_hora: datetime
    proveedor: str
    # 'enviado' | 'recibido' | 'erroneo'.
    tipo: str
    rol: str | None = None
    texto: str | None = None
    # Los tics: 'enviado' | 'entregado' | 'leido' | 'fallido'. Nulo en recibidos.
    estado: str | None = None
    error_codigo: str | None = None
    error_motivo: str | None = None
    intentos: int = 1
    fecha_actualizacion: datetime | None = None
    cita: WhatsappCitaResponse | None = None


class WhatsappConversacionResponse(BaseModel):
    # Junto con `numero` identifica la conversación. Nulo = sin estudio.
    cliente_id: int | None = None
    # Solo lo llena la consola de administración.
    cliente_nombre: str | None = None
    # Solo dígitos. Vacío = el recordatorio no tenía un número utilizable.
    numero: str
    contacto: str | None = None
    total: int
    errores: int
    ultimo: WhatsappMensajeResponse


class WhatsappConversacionesResponse(BaseModel):
    exito: bool = True
    total: int
    page: int
    total_pages: int
    conversaciones: list[WhatsappConversacionResponse]


class WhatsappMensajesResponse(BaseModel):
    exito: bool = True
    # Del más nuevo al más viejo.
    mensajes: list[WhatsappMensajeResponse]
    # Quedan más antiguos: se piden con `antes=<id del último>`.
    hay_mas: bool


class WhatsappDiaResponse(BaseModel):
    dia: date
    enviados: int = 0
    recibidos: int = 0
    erroneos: int = 0


class WhatsappResumenResponse(BaseModel):
    exito: bool = True
    desde: date
    hasta: date
    enviados: int
    recibidos: int
    erroneos: int
    # Un punto por día del rango, también los que no tienen mensajes.
    dias: list[WhatsappDiaResponse]
