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
 * Mensajes de WhatsApp del propio estudio.
 *
 * No manda `cliente_id`: el backend lo saca del token, igual que en `FacturaService`.
 */
@Injectable({ providedIn: 'root' })
export class WhatsappService implements FuenteWhatsapp {
  private readonly apiUrl = `${environment.apiUrl}/whatsapp`;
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
      if (clave !== 'cliente_id' && valor !== '') params = params.set(clave, String(valor));
    }
    return params;
  }
}
