import { HttpClient } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable } from 'rxjs';

import { environment } from '@env/environment';
import {
  ConfiguracionWhatsapp,
  ConfiguracionWhatsappUpdate,
  EstadoWhatsapp,
  OperacionResponse,
} from '@core/models/configuracion-whatsapp.model';

/** La cuenta de WhatsApp del estudio de la sesión. Salvo `estado`, exige el permiso. */
@Injectable({ providedIn: 'root' })
export class ConfiguracionWhatsappService {
  private readonly apiUrl = `${environment.apiUrl}/configuracion-whatsapp`;
  private http = inject(HttpClient);

  estado(): Observable<EstadoWhatsapp> {
    return this.http.get<EstadoWhatsapp>(`${environment.apiUrl}/whatsapp/estado`);
  }

  get(): Observable<ConfiguracionWhatsapp> {
    return this.http.get<ConfiguracionWhatsapp>(this.apiUrl);
  }

  save(datos: ConfiguracionWhatsappUpdate): Observable<ConfiguracionWhatsapp> {
    return this.http.put<ConfiguracionWhatsapp>(this.apiUrl, datos);
  }

  probarConexion(): Observable<OperacionResponse> {
    return this.http.post<OperacionResponse>(`${this.apiUrl}/probar-conexion`, {});
  }

  configurarWebhook(): Observable<OperacionResponse> {
    return this.http.post<OperacionResponse>(`${this.apiUrl}/configurar-webhook`, {});
  }
}
