from typing import Optional

from sqlalchemy.orm import Session

from app.models.maestra.configuracion_whatsapp import ConfiguracionWhatsapp


class ConfiguracionWhatsappRepository:
    """La cuenta de WhatsApp de cada estudio. Vive en la base PRINCIPAL.

    Ningún método cae en la cuenta de otro: si el estudio no tiene la suya la respuesta
    es None, y quien llama decide qué hacer con eso.
    """

    def __init__(self, db: Session):
        self.db = db

    def find_by_cliente(self, cliente_id: int) -> Optional[ConfiguracionWhatsapp]:
        return (
            self.db.query(ConfiguracionWhatsapp)
            .filter(ConfiguracionWhatsapp.cliente_id == cliente_id)
            .first()
        )

    def find_by_clave(self, clave: str) -> Optional[ConfiguracionWhatsapp]:
        """La del estudio dueño de esa URL de webhook."""
        return (
            self.db.query(ConfiguracionWhatsapp)
            .filter(
                ConfiguracionWhatsapp.webhook_clave == clave,
                ConfiguracionWhatsapp.cliente_id.isnot(None),
            )
            .first()
        )

    def find_antigua_plataforma(self) -> Optional[ConfiguracionWhatsapp]:
        """La cuenta que usaban todos antes. Solo para validar los callbacks de los
        mensajes que salieron con ella: no se envía con esto."""
        return (
            self.db.query(ConfiguracionWhatsapp)
            .filter(ConfiguracionWhatsapp.cliente_id.is_(None))
            .order_by(ConfiguracionWhatsapp.id)
            .first()
        )

    def save(self, config: ConfiguracionWhatsapp) -> ConfiguracionWhatsapp:
        self.db.add(config)
        self.db.commit()
        self.db.refresh(config)
        return config
