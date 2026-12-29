import { HttpClient, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable } from 'rxjs';

import { environment } from '@env/environment';
import {
  ConversacionWhatsapp,
  ConversacionesWhatsappResponse,
  FiltroWhatsapp,
  FuenteWhatsapp,
  MensajesWhatsappResponse,
  ResumenWhatsappResponse,
} from '@core/models/whatsapp-log.model';

/**
 * Mensajes de WhatsApp de todos los estudios.
 *
 * Al revés que en las apps de los estudios, acá el cliente es un filtro más y es
 * parte de la conversación: un mismo número puede estar en varios.
 */
@Injectable({ providedIn: 'root' })
export class AdminWhatsappService implements FuenteWhatsapp {
  private readonly apiUrl = `${environment.apiUrl}/admin/whatsapp`;
  private http = inject(HttpClient);

  conversaciones(filtro: FiltroWhatsapp, page: number): Observable<ConversacionesWhatsappResponse> {
    return this.http.get<ConversacionesWhatsappResponse>(`${this.apiUrl}/conversaciones`, {
      params: this.params(filtro).set('page', page),
    });
  }

  mensajes(
    filtro: FiltroWhatsapp,
    conversacion: Pick<ConversacionWhatsapp, 'numero' | 'cliente_id'>,
    antes: number | null
  ): Observable<MensajesWhatsappResponse> {
    let params = this.params(filtro).set('conversacion', conversacion.numero);
    // Sin él, el backend entiende "los que no son de ningún estudio".
    if (conversacion.cliente_id !== null) {
      params = params.set('conversacion_cliente_id', conversacion.cliente_id);
    }
    if (antes !== null) params = params.set('antes', antes);
    return this.http.get<MensajesWhatsappResponse>(`${this.apiUrl}/mensajes`, { params });
  }

  resumen(filtro: FiltroWhatsapp): Observable<ResumenWhatsappResponse> {
    return this.http.get<ResumenWhatsappResponse>(`${this.apiUrl}/resumen`, {
      params: this.params(filtro),
    });
  }

  private params(filtro: FiltroWhatsapp): HttpParams {
    let params = new HttpParams();
    for (const [clave, valor] of Object.entries(filtro)) {
      if (valor !== '') params = params.set(clave, String(valor));
    }
    return params;
  }
}
