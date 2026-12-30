export type ProveedorConfigurable = 'meta' | 'twilio' | 'whapi';
/** 'plantilla' = con botones (en Whapi no hay plantilla que aprobar); 'texto' = sin botones. */
export type ModoEnvio = 'plantilla' | 'texto';

interface DatosWhatsapp {
  activo: boolean;
  proveedor: ProveedorConfigurable;
  modo_envio: ModoEnvio;
  meta_phone_number_id: string | null;
  meta_version_api: string | null;
  twilio_account_sid: string | null;
  twilio_numero_whatsapp: string | null;
  plantilla_content_sid: string | null;
  plantilla_nombre: string | null;
  plantilla_idioma: string | null;
  /** Payload de cada botón de la plantilla, en orden y separados por coma: "0,60,1440" */
  plantilla_botones: string | null;
  validar_firma_webhook: boolean;
}

/** La cuenta de WhatsApp del estudio. Los secretos no vuelven: solo si hay uno guardado. */
export interface ConfiguracionWhatsapp extends DatosWhatsapp {
  tiene_token: boolean;
  tiene_verify_token: boolean;
  tiene_app_secret: boolean;
  tiene_twilio_token: boolean;
  tiene_whapi_token: boolean;
  /** Vacías hasta guardar por primera vez: recién ahí se genera la clave que llevan. */
  url_webhook: string;
  url_webhook_twilio: string;
  url_webhook_whapi: string;
  fecha_modificacion: string | null;
}

/** Los secretos vacíos conservan el ya guardado. */
export interface ConfiguracionWhatsappUpdate extends DatosWhatsapp {
  meta_token: string | null;
  meta_verify_token: string | null;
  meta_app_secret: string | null;
  twilio_auth_token: string | null;
  whapi_token: string | null;
}

/** Si los recordatorios van a salir por WhatsApp. Lo puede consultar cualquiera. */
export interface EstadoWhatsapp {
  disponible: boolean;
  puede_configurar: boolean;
  proveedor: ProveedorConfigurable | null;
  motivo: string | null;
}

export interface OperacionResponse {
  exito: boolean;
  mensaje: string;
}
