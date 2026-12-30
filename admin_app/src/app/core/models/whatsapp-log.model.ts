import { Observable } from 'rxjs';

/** Qué le pasó al mensaje: es lo que cuenta el gráfico. */
export type TipoWhatsapp = 'enviado' | 'recibido' | 'erroneo';
/** Hasta dónde llegó un mensaje nuestro: los tics. */
export type EstadoWhatsapp = 'enviado' | 'entregado' | 'leido' | 'fallido';
export type ProveedorWhatsapp = 'meta' | 'twilio' | 'whapi';

export interface MensajeWhatsapp {
  id: number;
  fecha_hora: string;
  proveedor: ProveedorWhatsapp;
  tipo: TipoWhatsapp;
  rol: string | null;
  texto: string | null;
  /** Nulo en los recibidos. */
  estado: EstadoWhatsapp | null;
  error_codigo: string | null;
  error_motivo: string | null;
  /** Cuántas veces se intentó enviar ese día. */
  intentos: number;
  fecha_actualizacion: string | null;
  /** El mensaje al que contesta una respuesta de botón. */
  cita: { id: number; texto: string | null } | null;
}

export interface ConversacionWhatsapp {
  /** Con `numero` identifica la conversación. Nulo = no se sabe de qué estudio es. */
  cliente_id: number | null;
  /** Solo llega en la consola de administración. */
  cliente_nombre: string | null;
  /** Solo dígitos; vacío si el recordatorio no tenía un número utilizable. */
  numero: string;
  contacto: string | null;
  total: number;
  errores: number;
  ultimo: MensajeWhatsapp;
}

export interface ConversacionesWhatsappResponse {
  exito: boolean;
  total: number;
  page: number;
  total_pages: number;
  conversaciones: ConversacionWhatsapp[];
}

export interface MensajesWhatsappResponse {
  exito: boolean;
  /** Del más nuevo al más viejo. */
  mensajes: MensajeWhatsapp[];
  hay_mas: boolean;
}

export interface DiaWhatsapp {
  dia: string;
  enviados: number;
  recibidos: number;
  erroneos: number;
}

export interface ResumenWhatsappResponse {
  exito: boolean;
  desde: string;
  hasta: string;
  enviados: number;
  recibidos: number;
  erroneos: number;
  dias: DiaWhatsapp[];
}

/** Los mismos para la lista, el chat y el gráfico. Vacío = sin filtrar. */
export interface FiltroWhatsapp {
  desde: string;
  hasta: string;
  numero: string;
  rol: string;
  motivo: string;
  tipo: TipoWhatsapp | '';
  proveedor: ProveedorWhatsapp | '';
  /** Solo lo usa la consola de administración. */
  cliente_id: number | '';
}

/**
 * De dónde saca los datos la pantalla. La implementa el servicio de cada
 * aplicación: el componente es el mismo y lo que cambia es la API.
 */
export interface FuenteWhatsapp {
  conversaciones(filtro: FiltroWhatsapp, page: number): Observable<ConversacionesWhatsappResponse>;
  mensajes(
    filtro: FiltroWhatsapp,
    conversacion: Pick<ConversacionWhatsapp, 'numero' | 'cliente_id'>,
    antes: number | null
  ): Observable<MensajesWhatsappResponse>;
  resumen(filtro: FiltroWhatsapp): Observable<ResumenWhatsappResponse>;
}
