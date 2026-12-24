import { Injectable, inject } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable } from 'rxjs';
import { environment } from '@env/environment';
import {
  CargarCausasResponse,
  CausaCorteListResponse,
  CausaFiltros,
  CausaListResponse,
  CausaResumenResponse,
  PjudCobranzaMovimientosResponse,
  PjudPenalMovimientosResponse,
  PjudApelacionesMovimientosResponse,
  PjudFamiliaMovimientosResponse,
  PjudLaboralMovimientosResponse,
  PjudMovimientosResponse,
  PjudPorIngresoResponse,
  PjudPorRolResponse,
} from '@core/models/causa.model';

/** Dentro de un estudio todos ven todo, así que nunca se manda un id de usuario. */
@Injectable({ providedIn: 'root' })
export class CausaService {
  private readonly apiUrl = `${environment.apiUrl}/causas`;
  private http = inject(HttpClient);

  getCausas(filtros: CausaFiltros = {}): Observable<CausaListResponse> {
    return this.http.get<CausaListResponse>(this.apiUrl, {
      params: this.toParams(filtros),
    });
  }

  /** Conteo por materia (pestañas) y estados disponibles (combo). */
  getResumen(filtros: CausaFiltros = {}): Observable<CausaResumenResponse> {
    // Sin `materia` ni paginación: el resumen es justamente el que cuenta cada
    // materia sobre el universo de los demás filtros.
    return this.http.get<CausaResumenResponse>(`${this.apiUrl}/resumen`, {
      params: this.toParams({
        estado_causa: filtros.estado_causa,
        tribunal: filtros.tribunal,
        busqueda: filtros.busqueda,
        origen_id: filtros.origen_id,
        // La vigencia SÍ va: es un interruptor de toda la pantalla, no una
        // pestaña. Sin esto los contadores de cada materia contarían la
        // cartera completa y no cuadrarían con las filas de la tabla.
        vigencia: filtros.vigencia,
      }),
    });
  }

  /** Causas de corte: viven en otra tabla y se muestran en el submenú Corte. */
  getCortes(
    params: {
      tipo?: 'suprema' | 'apelaciones';
      busqueda?: string;
      corte?: string;
      vigencia?: string;
      page?: number;
      limit?: number;
    } = {}
  ): Observable<CausaCorteListResponse> {
    return this.http.get<CausaCorteListResponse>(`${this.apiUrl}/cortes`, {
      params: this.toParams(params),
    });
  }

  /**
   * Sube el Excel de causas.
   *
   * `rut` y `fecha` van vacíos salvo que el usuario los indique: el RUT sale
   * del nombre del archivo y la fecha, si no viene, la pone el backend en hoy
   * — este reporte no trae fecha, es una foto de la cartera.
   */
  cargar(archivo: File, rut?: string, fecha?: string): Observable<CargarCausasResponse> {
    const datos = new FormData();
    datos.append('file', archivo);
    if (rut) datos.append('rut', rut);
    if (fecha) datos.append('fecha', fecha);
    return this.http.post<CargarCausasResponse>(`${this.apiUrl}/upload`, datos);
  }

  /** Si api-pjud.codifica.cl está configurada. Se pide una sola vez para
   *  decidir si se muestra el botón "Detalle PJUD". */
  pjudDisponible(): Observable<{ disponible: boolean }> {
    return this.http.get<{ disponible: boolean }>(`${this.apiUrl}/pjud/disponible`);
  }

  /** Resuelve la Causa Civil o de Familia de la cartera por rol y tribunal,
   *  para ofrecer el botón "Detalle PJUD" en pantallas que no tienen el id de
   *  la Causa (Estado Diario, Movimientos). `causa: null` si no calza o no es
   *  Civil ni de Familia. */
  pjudPorRol(rol: string, tribunal: string): Observable<PjudPorRolResponse> {
    const params = new HttpParams().set('rol', rol).set('tribunal', tribunal);
    return this.http.get<PjudPorRolResponse>(`${this.apiUrl}/pjud/por-rol`, { params });
  }

  /** Lo mismo para Corte de Apelaciones: resuelve la causa de la cartera por
   *  número de ingreso ("Civil-2786-2026") y corte. */
  pjudPorIngreso(
    numeroIngreso: string,
    corte: string,
    tipoLibro?: string | null,
  ): Observable<PjudPorIngresoResponse> {
    let params = new HttpParams().set('numero_ingreso', numeroIngreso).set('corte', corte);
    if (tipoLibro) params = params.set('tipo_libro', tipoLibro);
    return this.http.get<PjudPorIngresoResponse>(`${this.apiUrl}/cortes/pjud/por-ingreso`, { params });
  }

  /** Detalle EN VIVO de una causa Civil, consultado directo al PJUD.
   *  `forzar` pide además que el PJUD sincronice antes de responder.
   *  `cuaderno` elige qué cuaderno traer en Historia (por defecto el primero).
   *  Puede volver con `estado: 'sincronizando'` si el PJUD aún está scrapeando. */
  pjudMovimientos(
    causaId: number,
    forzar = false,
    cuaderno?: number,
  ): Observable<PjudMovimientosResponse> {
    let params = new HttpParams();
    if (forzar) params = params.set('forzar', 'true');
    if (cuaderno != null) params = params.set('cuaderno', String(cuaderno));
    return this.http.get<PjudMovimientosResponse>(
      `${this.apiUrl}/${causaId}/pjud/movimientos`,
      { params },
    );
  }

  /** Detalle EN VIVO de una causa de **Familia**, consultado directo al PJUD.
   *  Misma semántica que `pjudMovimientos` (Civil) pero la respuesta tiene otra
   *  forma (`movimientos`, `materias`, `plazos`, `diligencias`; sin cuadernos).
   *  `forzar` pide además que el PJUD sincronice antes de responder. */
  pjudFamilia(causaId: number, forzar = false): Observable<PjudFamiliaMovimientosResponse> {
    let params = new HttpParams();
    if (forzar) params = params.set('forzar', 'true');
    return this.http.get<PjudFamiliaMovimientosResponse>(
      `${this.apiUrl}/${causaId}/pjud/familia`,
      { params },
    );
  }

  /** Detalle EN VIVO de una causa **Laboral**, consultado directo al PJUD.
   *  Misma semántica que `pjudMovimientos`/`pjudFamilia` pero la respuesta
   *  trae otra forma (`movimiento` singular, `diligencias`, `liquidacion`,
   *  `materias`, `escritos_pendientes`; sin cuadernos).
   *  `forzar` pide además que el PJUD sincronice antes de responder. */
  pjudLaboral(causaId: number, forzar = false): Observable<PjudLaboralMovimientosResponse> {
    let params = new HttpParams();
    if (forzar) params = params.set('forzar', 'true');
    return this.http.get<PjudLaboralMovimientosResponse>(
      `${this.apiUrl}/${causaId}/pjud/laboral`,
      { params },
    );
  }

  /** Detalle EN VIVO de una causa **Cobranza**, consultado directo al PJUD.
   *  Misma semántica que `pjudMovimientos` (Civil): Cobranza también expone
   *  cuadernos, así que acepta el mismo parámetro `cuaderno`.
   *  `forzar` pide además que el PJUD sincronice antes de responder. */
  pjudCobranza(
    causaId: number,
    forzar = false,
    cuaderno?: number,
  ): Observable<PjudCobranzaMovimientosResponse> {
    let params = new HttpParams();
    if (forzar) params = params.set('forzar', 'true');
    if (cuaderno != null) params = params.set('cuaderno', String(cuaderno));
    return this.http.get<PjudCobranzaMovimientosResponse>(
      `${this.apiUrl}/${causaId}/pjud/cobranza`,
      { params },
    );
  }

  /** Detalle EN VIVO de una causa **Penal**, consultado directo al PJUD.
   *  Misma semántica que `pjudCobranza`: Penal expone cuadernos, así que
   *  acepta `cuaderno`. `forzar` pide además que el PJUD sincronice antes de
   *  responder. */
  pjudPenal(
    causaId: number,
    forzar = false,
    cuaderno?: number,
  ): Observable<PjudPenalMovimientosResponse> {
    let params = new HttpParams();
    if (forzar) params = params.set('forzar', 'true');
    if (cuaderno != null) params = params.set('cuaderno', String(cuaderno));
    return this.http.get<PjudPenalMovimientosResponse>(
      `${this.apiUrl}/${causaId}/pjud/penal`,
      { params },
    );
  }

  /** Detalle EN VIVO de una causa de **Corte de Apelaciones** (`causa_corte`,
   *  no `Causa`), consultado directo al PJUD. Sin cuadernos. `forzar` pide
   *  además que el PJUD sincronice antes de responder. */
  /** Estado liviano de la última sincronización PJUD (lee la base, no trae datos
   *  de la causa): es lo que se sondea mientras sincroniza, para no mezclar el
   *  aviso de avance con el detalle. `corte` = causa de Corte de Apelaciones. */
  pjudEstado(
    id: number,
    corte = false,
  ): Observable<{ estado: 'sin_sincronizar' | 'sincronizando' | 'listo' | 'error' }> {
    const base = corte ? `${this.apiUrl}/cortes/${id}` : `${this.apiUrl}/${id}`;
    return this.http.get<{ estado: 'sin_sincronizar' | 'sincronizando' | 'listo' | 'error' }>(
      `${base}/pjud/estado`,
    );
  }

  pjudApelaciones(
    corteId: number,
    forzar = false,
  ): Observable<PjudApelacionesMovimientosResponse> {
    let params = new HttpParams();
    if (forzar) params = params.set('forzar', 'true');
    return this.http.get<PjudApelacionesMovimientosResponse>(
      `${this.apiUrl}/cortes/${corteId}/pjud/apelaciones`,
      { params },
    );
  }

  /** Un PDF de documento del detalle PJUD, traído por el backend (que lo baja
   *  del proveedor y lo reenvía por `https` como `application/pdf` inline).
   *  Se pide como Blob para abrirlo en el visor del navegador sin descargarlo;
   *  `url` es la que vino en el detalle. */
  pjudDocumento(url: string): Observable<Blob> {
    return this.http.get(`${this.apiUrl}/pjud/documento`, {
      params: new HttpParams().set('url', url),
      responseType: 'blob',
    });
  }

  private toParams(filtros: object): HttpParams {
    let params = new HttpParams();
    for (const [clave, valor] of Object.entries(filtros)) {
      if (valor !== undefined && valor !== null && valor !== '') {
        params = params.set(clave, valor as string | number);
      }
    }
    return params;
  }
}
