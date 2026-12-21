export interface ConfiguracionWhatsapp {
  activo: boolean;
  tiene_token: boolean;
  meta_phone_number_id: string | null;
  tiene_verify_token: boolean;
  tiene_app_secret: boolean;
  meta_version_api: string | null;
  /** 'plantilla' (aprobada en Meta, con botones) o 'texto' (mensaje libre, sin botones). */
  modo_envio: 'plantilla' | 'texto';
  plantilla_nombre: string | null;
  plantilla_idioma: string | null;
  /** Payload de cada botón de la plantilla, en orden y separados por coma: "0,60,1440" */
  plantilla_botones: string | null;
  validar_firma_webhook: boolean;
  /** URL pública que se pega en el panel de Meta como "URL de devolución de llamada". */
  url_webhook: string;
  fecha_modificacion: string;
}

export interface ConfiguracionWhatsappUpdate {
  activo: boolean;
  /** Los tres secretos: vacío = conservar el ya guardado */
  meta_token?: string | null;
  meta_verify_token?: string | null;
  meta_app_secret?: string | null;
  meta_phone_number_id: string | null;
  meta_version_api: string | null;
  modo_envio: 'plantilla' | 'texto';
  plantilla_nombre: string | null;
  plantilla_idioma: string | null;
  plantilla_botones: string | null;
  validar_firma_webhook: boolean;
}

export interface OperacionResponse {
  exito: boolean;
  mensaje: string;
}
