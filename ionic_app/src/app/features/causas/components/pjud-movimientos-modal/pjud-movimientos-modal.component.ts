import { Subscription } from 'rxjs';
import { Component, EventEmitter, Input, OnDestroy, Output, inject, signal } from '@angular/core';
import { CommonModule, NgTemplateOutlet } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { DomSanitizer, SafeResourceUrl } from '@angular/platform-browser';

import {
  Causa,
  PjudCausaOrigen,
  PjudCuaderno,
  PjudExhortoRolDestinoItem,
  PjudGeoreferencia,
  PjudHistoriaAnexoItem,
  PjudMovimientosResponse,
} from '@core/models/causa.model';
import { CausaService } from '../../services/causa.service';
import { conservarDatosEnError } from '@core/utils/pjud-estado';

type TabPjud = 'historia' | 'litigantes' | 'notificaciones' | 'escritos' | 'exhortos' | 'piezas_exhorto';

/** Cada cuánto se pregunta, mientras el PJUD sincroniza, si ya terminó (mismo
 *  intervalo que usa `PjudBotonComponent` para su propio polling). */
const INTERVALO_POLL_MS = 5000;

/**
 * "Detalle Causa Civil": la ficha del PJUD de una causa Civil, consultada EN
 * VIVO a api-pjud.codifica.cl (no al Excel de Movimientos que sube el estudio).
 *
 * El layout replica la ventana "Detalle Causa Civil" de la Oficina Judicial
 * Virtual: panel gris con los datos de la causa, fila de documentos, selector de
 * cuaderno y las cinco pestañas (Historia, Litigantes, Notificaciones, Escritos
 * por Resolver, Exhortos) con tablas con borde y filas alternadas.
 *
 * Solo aplica a causas Civiles: es lo único que esa API expone hoy. El padre
 * controla la apertura pasando la causa; null = cerrado.
 *
 * El scrape del proveedor es asíncrono: la primera consulta de una causa (o un
 * Actualizar/Reintentar) puede volver con `estado: 'sincronizando'`. Mientras
 * el popup siga abierto en ese estado, se pregunta solo por Ajax cada
 * `INTERVALO_POLL_MS` si ya terminó, y el popup se refresca solo con el
 * resultado —sin que el usuario tenga que volver a apretar nada— hasta que
 * quede `listo` o `error`.
 */
@Component({
  selector: 'app-pjud-movimientos-modal',
  standalone: true,
  // Se importa a sí mismo: el popup de la Causa Origen reutiliza este mismo
  // componente (recursivo), ver el bloque "Detalle de la Causa Origen" abajo.
  imports: [CommonModule, NgTemplateOutlet, FormsModule, RouterLink, PjudMovimientosModalComponent],
  template: `
    <!-- Ícono reutilizable: abre un PDF del PJUD en una pestaña nueva, en el
         visor del navegador (sin descargarlo). El backend lo baja del proveedor
         (http, adjunto, sin CORS) y lo reenvía https/inline; acá se pide como
         blob para que el visor lo muestre. Rojo para el documento principal,
         azul para el certificado: lo marca el backend (tipo 'certificado') o,
         donde no viene ese dato, la URL del proveedor con el sufijo _doc2. -->
    <ng-template #enlacePdf let-url let-tipo="tipo" let-color="color">
      <button type="button" (click)="abrirDocumento(url)"
         class="inline-flex align-middle transition-opacity hover:opacity-60"
         [class.text-danger-600]="!esCertificado(url, tipo)"
         [class.text-blue-500]="esCertificado(url, tipo)"
         [style.color]="color || null"
         [title]="(esCertificado(url, tipo) ? 'Ver certificado' : 'Ver documento') + ' (PDF)'">
        <svg viewBox="0 0 1920 1920" fill="currentColor" class="h-5 w-5" aria-hidden="true">
          <g fill-rule="evenodd">
            <path d="M1251.654 0c44.499 0 88.207 18.07 119.718 49.581l329.223 329.224c31.963 31.962 49.581 74.54 49.581 119.717V1920H169V0Zm-66.183 112.941H281.94V1807.06h1355.294V564.706H1185.47V112.94Zm112.94 23.379v315.445h315.445L1298.412 136.32Z" />
            <path d="M900.497 677.67c26.767 0 50.372 12.65 67.991 37.835 41.901 59.068 38.965 121.976 23.492 206.682-5.308 29.14.113 58.617 16.263 83.125 22.814 34.786 55.68 82.673 87.981 123.219 23.718 29.93 60.198 45.854 97.13 40.885 23.718-3.276 52.292-5.986 81.656-5.986 131.012 0 121.186 46.757 133.045 89.675 6.55 25.976 3.275 48.678-10.165 65.506-16.715 22.701-51.162 34.447-101.534 34.447-55.793 0-74.202-9.487-122.767-24.96-27.445-8.81-55.906-10.617-83.69-3.275-55.453 14.456-146.936 36.48-223.284 46.983-40.772 5.647-77.816 26.654-102.438 60.875-55.454 76.8-106.842 148.518-188.273 148.518-21.007 0-40.32-7.567-56.244-22.701-23.492-23.492-33.544-49.581-28.574-79.85 13.778-92.95 128.075-144.79 196.066-182.625 16.037-8.923 28.687-22.589 36.592-39.53l107.86-233.223c7.68-16.377 10.051-34.56 7.228-52.518-12.537-79.059-31.06-211.99 18.748-272.075 10.955-13.44 26.09-21.007 42.917-21.007Zm20.556 339.953c-43.257 126.607-119.718 264.282-129.996 280.32 92.273-43.37 275.916-65.28 275.916-65.28-92.386-88.998-145.92-215.04-145.92-215.04Z" />
          </g>
        </svg>
        <span class="sr-only">PDF</span>
      </button>
    </ng-template>

    <!-- Ícono reutilizable: carpeta (secciones desplegables). -->
    <ng-template #iconoCarpeta>
      <svg viewBox="0 0 24 24" fill="currentColor" class="h-5 w-5" aria-hidden="true">
        <path d="M3 6a2 2 0 0 1 2-2h3.5l2 2H19a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6Z" />
      </svg>
    </ng-template>

    <!-- Ícono reutilizable: mundo (abre el popup de georeferencia). -->
    <ng-template #iconoGlobo>
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" class="h-5 w-5" aria-hidden="true">
        <circle cx="12" cy="12" r="9" />
        <path stroke-linecap="round" d="M3 12h18M12 3c2.5 2.7 4 6.2 4 9s-1.5 6.3-4 9c-2.5-2.7-4-6.2-4-9s1.5-6.3 4-9Z" />
      </svg>
    </ng-template>

    @if (causa !== null) {
      <div class="modal-backdrop" (click)="cerrar()">
        <div class="modal-content !max-w-7xl" (click)="$event.stopPropagation()">
          <div class="modal-header">
            <div>
              <h3 class="text-lg font-semibold text-primary-700">Detalle Causa Civil</h3>
              <p class="text-sm text-neutral-500">{{ causa.rol }} — {{ causa.tribunal }}</p>
            </div>
            <button (click)="cerrar()" class="text-neutral-400 hover:text-neutral-600 text-xl leading-none">&times;</button>
          </div>

          <div class="modal-body space-y-4">
            @if (cargando() && !datos()) {
              <div class="flex items-center justify-center py-16">
                <svg class="animate-spin h-8 w-8 text-primary-600" viewBox="0 0 24 24">
                  <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" fill="none" />
                  <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
                </svg>
              </div>
            } @else if (error()) {
              <div class="alert-danger">{{ error() }}</div>
            } @else if (datos()) {
             @if (datos(); as d) {

              @if (d.estado === 'sincronizando') {
                <div class="alert-info flex-col items-start gap-2">
                  <p class="font-medium">El Poder Judicial está sincronizando esta causa</p>
                  <p>
                    {{ d.mensaje || 'Puede tardar varios minutos. Esta ventana se actualiza sola en cuanto el Poder Judicial responda.' }}
                  </p>
                  @if (d.detalle_estado) {
                    <p class="inline-flex items-center gap-2 rounded-md bg-primary-100 px-2.5 py-1 text-sm font-medium text-primary-800">
                      <svg class="h-4 w-4 animate-spin" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                        <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
                        <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
                      </svg>
                      {{ d.detalle_estado }}
                    </p>
                  }
                  
                </div>
              }

              @if (d.estado === 'error') {
                <div class="flex flex-col items-start gap-2 rounded-lg bg-danger-600 px-4 py-3 text-white">
                  <p class="font-semibold">Upss!! algo salió mal</p>
                  @if (d.ultimo_error) {
                    <p class="text-sm text-white/90">{{ d.ultimo_error }}</p>
                  } @else if (d.detalle_estado) {
                    <p class="text-sm text-white/90">{{ d.detalle_estado }}</p>
                  } @else if (d.mensaje) {
                    <p class="text-sm text-white/90">{{ d.mensaje }}</p>
                  } 
                  
                  <button (click)="actualizar()" [disabled]="cargando()"
                          class="mt-1 rounded-md bg-white/15 px-3 py-1.5 text-sm font-medium hover:bg-white/25 disabled:opacity-50">
                    {{ cargando() ? 'Reintentando...' : 'Reintentar' }}
                  </button>
                </div>
              }

              @if (d.estado === 'sin_credenciales') {
                <div class="alert-warning flex-col items-start gap-2">
                  <p class="font-medium">Falta tu clave del Poder Judicial</p>
                  <p>
                    {{ d.mensaje || 'Para consultar esta causa por primera vez hay que iniciar sesión en el Poder Judicial con tu clave. Configúrala en Mi Perfil.' }}
                  </p>
                  <a routerLink="/perfil" (click)="cerrar()" class="btn-primary btn-sm mt-1">Ir a Mi Perfil</a>
                </div>
              }

              @if ((d.estado === 'listo' || d.estado === 'sincronizando' || d.estado === 'error') && d.causa; as c) {

                <!-- ── Panel de datos de la causa (gris, como el OJV) ──── -->
                <!-- Se pinta también en 'sincronizando': el proveedor puede
                     traer la cabecera y parte de la historia antes de terminar,
                     y el aviso de sincronización queda arriba. -->

                <div class="rounded-lg border border-neutral-200 bg-neutral-50">
                  <div class="grid grid-cols-1 md:grid-cols-3 gap-x-6 gap-y-1.5 px-4 py-3 text-sm">
                    <p><span class="pjud-k">ROL:</span> {{ c.rol || causa.rol }}</p>
                    <p><span class="pjud-k">F. Ing.:</span> {{ c.fecha_ingreso || '-' }}</p>
                    <p class="md:col-span-1 font-medium text-neutral-800">{{ c.caratula || '-' }}</p>

                    <p><span class="pjud-k">Est. Adm.:</span> {{ c.est_adm || '-' }}</p>
                    <p><span class="pjud-k">Proc.:</span> {{ c.proceso || '-' }}</p>
                    <p><span class="pjud-k">Ubicación:</span> {{ c.ubicacion || '-' }}</p>

                    <p><span class="pjud-k">Estado Proc.:</span> {{ cuadernoActual(c.cuadernos)?.estado_proceso || c.estado_proceso || '-' }}</p>
                    <p><span class="pjud-k">Etapa:</span> {{ cuadernoActual(c.cuadernos)?.etapa || c.etapa || '-' }}</p>
                    <p><span class="pjud-k">Tribunal:</span> {{ c.tribunal || causa.tribunal }}</p>

                    
                  </div>
                  @if (c.causa_origen?.rol || c.causa_origen?.tribunal) {
                  <div class="flex flex-wrap items-center gap-x-6 gap-y-2 border-t border-neutral-200 px-4 py-2.5 text-sm">
                    <span class="inline-flex items-center gap-1.5">
                        <span class="pjud-k">Causa Origen:</span>
                        {{ c.causa_origen?.rol || '-' }}
                    </span>
                    <button type="button" (click)="abrirCausaOrigen(c.causa_origen!)"
                            [disabled]="resolviendoOrigen()"
                            class="inline-flex items-center text-amber-500 hover:text-amber-600 disabled:opacity-50"
                            title="Ver detalle de la causa origen">
                      @if (resolviendoOrigen()) {
                        <svg class="h-5 w-5 animate-spin" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                          <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
                          <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
                        </svg>
                      } @else {
                        <ng-container *ngTemplateOutlet="iconoCarpeta" />
                      }
                    </button>
                    <span class="inline-flex items-center gap-1.5">
                      <span class="pjud-k">Tribunal Origen:</span> {{ c.causa_origen?.tribunal || '-' }}
                    </span>
                    
                  </div>
                  @if (origenError()) {
                    <p class="px-4 pb-2 text-sm text-danger-600">{{ origenError() }}</p>
                  }
                  }
                  

                  <!-- Documentos de la causa -->
                  @if (c.texto_demanda?.url || c.certificado_envio?.url || c.ebook?.url || c.anexos_causa.length > 0) {
                    <div class="flex flex-wrap items-center gap-x-6 gap-y-2 border-t border-neutral-200 px-4 py-2.5 text-sm">
                      @if (c.texto_demanda?.url) {
                        <span class="inline-flex items-center gap-1.5"><span class="pjud-k">Texto Demanda:</span>
                          <ng-container *ngTemplateOutlet="enlacePdf; context: { $implicit: c.texto_demanda!.url }" />
                        </span>
                      }
                      @if (c.anexos_causa.length > 0) {
                        <span class="inline-flex items-center gap-1.5"><span class="pjud-k">Anexos de la causa:</span>
                          <button type="button" (click)="verAnexos.set(!verAnexos())"
                                  class="inline-flex items-center gap-1 text-amber-500 hover:text-amber-600"
                                  [title]="verAnexos() ? 'Ocultar anexos' : 'Ver anexos de la causa'">
                            <ng-container *ngTemplateOutlet="iconoCarpeta" />
                            <span class="text-xs font-semibold text-neutral-500">{{ c.anexos_causa.length }}</span>
                          </button>
                        </span>
                      }
                      @if (c.certificado_envio?.url) {
                        <span class="inline-flex items-center gap-1.5"><span class="pjud-k">Certificado de Envío:</span>
                          <ng-container *ngTemplateOutlet="enlacePdf; context: { $implicit: c.certificado_envio!.url }" />
                        </span>
                      }
                      @if (c.ebook?.url) {
                        <span class="inline-flex items-center gap-1.5"><span class="pjud-k">Ebook:</span>
                          <ng-container *ngTemplateOutlet="enlacePdf; context: { $implicit: c.ebook!.url }" />
                        </span>
                      }
                    </div>
                  }

                  <!-- Anexos de la causa (desplegable) -->
                  @if (verAnexos() && c.anexos_causa.length > 0) {
                    <div class="border-t border-neutral-200 px-4 py-2">
                      <div class="overflow-x-auto rounded border border-neutral-200">
                        <table class="pjud-table">
                          <thead><tr><th>Doc.</th><th>Fecha</th><th>Referencia</th></tr></thead>
                          <tbody>
                            @for (a of c.anexos_causa; track $index) {
                              <tr>
                                <td class="text-center">
                                  @if (a.doc) {
                                    <ng-container *ngTemplateOutlet="enlacePdf; context: { $implicit: a.doc }" />
                                  } @else { <span>-</span> }
                                </td>
                                <td>{{ a.fecha || '-' }}</td>
                                <td class="whitespace-normal">{{ a.referencia || a.nombre_doc || '-' }}</td>
                              </tr>
                            }
                          </tbody>
                        </table>
                      </div>
                    </div>
                  }
                </div>

                <!-- ── Cuaderno + info receptor ─────────────────────────── -->
                <div class="flex flex-wrap items-end gap-x-8 gap-y-3">
                  @if (c.cuadernos.length >= 1) {
                    <div>
                      <label class="pjud-k block mb-1" for="pjud-cuaderno">Historia Causa Cuaderno</label>
                      <select id="pjud-cuaderno" class="form-select !w-auto"
                              [ngModel]="cuadernoSel()" (ngModelChange)="cambiarCuaderno($event)"
                              [disabled]="c.cuadernos.length === 1">
                        @for (cu of c.cuadernos; track cu.id) {
                          <option [ngValue]="cu.id">{{ cu.nombre }}</option>
                        }
                      </select>
                    </div>
                  }
                  @if (c.informacion_receptor.length > 0) {
                    <div>
                      <span class="pjud-k block mb-1">Información notificaciones receptor</span>
                      <button type="button" (click)="verReceptor.set(!verReceptor())"
                              class="inline-flex items-center gap-1 text-amber-500 hover:text-amber-600"
                              [title]="verReceptor() ? 'Ocultar' : 'Ver información del receptor'">
                        <ng-container *ngTemplateOutlet="iconoCarpeta" />
                        <span class="text-xs font-semibold text-neutral-500">{{ c.informacion_receptor.length }}</span>
                      </button>
                    </div>
                  }
                </div>

                @if (verReceptor() && c.informacion_receptor.length > 0) {
                  <div class="overflow-x-auto rounded-lg border border-neutral-200">
                    <table class="pjud-table">
                      <thead><tr><th>Cuaderno</th><th>Datos de retiro</th><th>Fecha retiro</th><th>Estado</th></tr></thead>
                      <tbody>
                        @for (r of c.informacion_receptor; track $index) {
                          <tr>
                            <td>{{ r.cuaderno || '-' }}</td>
                            <td class="whitespace-normal">{{ r.datos_retiro || '-' }}</td>
                            <td>{{ r.fecha_retiro || '-' }}</td>
                            <td>{{ r.estado || '-' }}</td>
                          </tr>
                        }
                      </tbody>
                    </table>
                  </div>
                }

                @if (d.escritos_resolver.length > 0) {
                  <div class="alert-warning">
                    {{ d.escritos_resolver.length }} escrito(s) por resolver — ver la pestaña.
                  </div>
                }

                <!-- ── Pestañas ─────────────────────────── -->
                <div class="border-b border-neutral-200">
                  <nav class="tabs-nav">
                    <button class="tab-link" [class.tab-link-activo]="tab() === 'historia'" (click)="tab.set('historia')">
                      Historia <span class="tab-contador">{{ d.historia.length }}</span>
                    </button>
                    <button class="tab-link" [class.tab-link-activo]="tab() === 'litigantes'" (click)="tab.set('litigantes')">
                      Litigantes <span class="tab-contador">{{ d.litigantes.length }}</span>
                    </button>
                    <button class="tab-link" [class.tab-link-activo]="tab() === 'notificaciones'" (click)="tab.set('notificaciones')">
                      Notificaciones <span class="tab-contador">{{ d.notificaciones.length }}</span>
                    </button>
                    <button class="tab-link" [class.tab-link-activo]="tab() === 'escritos'" (click)="tab.set('escritos')">
                      Escritos por Resolver <span class="tab-contador">{{ d.escritos_resolver.length }}</span>
                    </button>
                    <button class="tab-link" [class.tab-link-activo]="tab() === 'exhortos'" (click)="tab.set('exhortos')">
                      Exhortos <span class="tab-contador">{{ d.exhortos.length }}</span>
                    </button>
                    @if (d.piezas_exhorto.length > 0) {
                      <button class="tab-link" [class.tab-link-activo]="tab() === 'piezas_exhorto'" (click)="tab.set('piezas_exhorto')">
                        Piezas Exhorto <span class="tab-contador">{{ d.piezas_exhorto.length }}</span>
                      </button>
                    }
                  </nav>
                </div>

                <div class="pt-1">
                  <!-- Historia -->
                  @if (tab() === 'historia') {
                    @if (d.historia.length === 0) {
                      <p class="text-sm text-neutral-500">
                        {{ d.estado === 'sincronizando' ? 'El Poder Judicial todavía no entrega estos datos.' : 'El PJUD no registra trámites en este cuaderno.' }}
                      </p>
                    } @else {
                      <div class="overflow-x-auto rounded-lg border border-neutral-200">
                        <table class="pjud-table">
                          <thead>
                            <tr>
                              <th>Folio</th><th>Doc.</th><th>Anexo</th><th>Etapa</th>
                              <th>Trámite</th><th>Desc. Trámite</th><th>Fec. Trámite</th><th>Foja</th><th>Georref.</th>
                            </tr>
                          </thead>
                          <tbody>
                            @for (h of d.historia; track $index) {
                              <tr>
                                <td class="text-center">{{ h.folio_texto ?? '-' }}</td>
                                <td class="text-center">
                                  @if (h.documentos.length > 0) {
                                    <span class="inline-flex items-center justify-center gap-2">
                                      @for (doc of h.documentos; track $index) {
                                        <ng-container *ngTemplateOutlet="enlacePdf; context: { $implicit: doc.url, tipo: ($index === 1 ? 'certificado' : doc.tipo), color: doc.color }" />
                                      }
                                    </span>
                                  } @else { <span>-</span> }
                                </td>
                                <td class="text-center">
                                  @if (h.anexo.length > 0) {
                                    <button type="button" (click)="abrirAnexosTramite(h.anexo)"
                                            class="inline-flex items-center gap-1 text-amber-500 hover:text-amber-600"
                                            title="Ver anexos del trámite">
                                      <ng-container *ngTemplateOutlet="iconoCarpeta" />
                                      <span class="text-xs font-semibold text-neutral-500">{{ h.anexo.length }}</span>
                                    </button>
                                  } @else { <span>-</span> }
                                </td>
                                <td class="whitespace-normal">{{ h.etapa || '-' }}</td>
                                <td class="whitespace-normal">{{ h.tramite || '-' }}</td>
                                <td class="whitespace-normal">{{ h.descripcion_tramite || '-' }}</td>
                                <td>{{ h.fecha_tramite || '-' }}</td>
                                <td class="text-center">{{ h.foja ?? '-' }}</td>
                                <td class="text-center">
                                  @if (h.georeferencia) {
                                    <button type="button" (click)="abrirGeoreferencia(h.georeferencia)"
                                            class="inline-flex items-center text-sky-500 hover:text-sky-600"
                                            title="Ver georeferencia">
                                      <ng-container *ngTemplateOutlet="iconoGlobo" />
                                    </button>
                                  } @else { <span>-</span> }
                                </td>
                              </tr>
                            }
                          </tbody>
                        </table>
                      </div>
                    }
                  }

                  <!-- Litigantes -->
                  @if (tab() === 'litigantes') {
                    @if (d.litigantes.length === 0) {
                      <p class="text-sm text-neutral-500">Sin litigantes registrados.</p>
                    } @else {
                      <div class="overflow-x-auto rounded-lg border border-neutral-200">
                        <table class="pjud-table">
                          <thead><tr><th>Participante</th><th>Rut</th><th>Persona</th><th>Nombre o Razón Social</th></tr></thead>
                          <tbody>
                            @for (l of d.litigantes; track $index) {
                              <tr>
                                <td>{{ l.participante || '-' }}</td>
                                <td>{{ l.rut || '-' }}</td>
                                <td>{{ l.persona || '-' }}</td>
                                <td class="whitespace-normal">{{ l.razon_social || '-' }}</td>
                              </tr>
                            }
                          </tbody>
                        </table>
                      </div>
                    }
                  }

                  <!-- Notificaciones -->
                  @if (tab() === 'notificaciones') {
                    @if (d.notificaciones.length === 0) {
                      <p class="text-sm text-neutral-500">Sin notificaciones registradas.</p>
                    } @else {
                      <div class="overflow-x-auto rounded-lg border border-neutral-200">
                        <table class="pjud-table">
                          <thead><tr><th>ROL</th><th>Est. Notif.</th><th>Tipo Notif.</th><th>Fecha Trámite</th><th>Tipo Part.</th><th>Nombre</th><th>Trámite</th><th>Obs. Fallida</th></tr></thead>
                          <tbody>
                            @for (n of d.notificaciones; track $index) {
                              <tr>
                                <td>{{ n.rol || '-' }}</td>
                                <td>
                                  @if (n.estado_notificacion) {
                                    <span class="badge-neutral">{{ n.estado_notificacion }}</span>
                                  } @else { <span>-</span> }
                                </td>
                                <td>{{ n.tipo_notificacion || '-' }}</td>
                                <td>{{ n.fecha_tramite || '-' }}</td>
                                <td>{{ n.tipo_part || '-' }}</td>
                                <td class="whitespace-normal">{{ n.nombre || '-' }}</td>
                                <td>{{ n.tramite || '-' }}</td>
                                <td class="whitespace-normal">{{ n.observacion_fallida || '-' }}</td>
                              </tr>
                            }
                          </tbody>
                        </table>
                      </div>
                    }
                  }

                  <!-- Escritos por Resolver -->
                  @if (tab() === 'escritos') {
                    @if (d.escritos_resolver.length === 0) {
                      <p class="text-sm text-neutral-500">No hay escritos pendientes de resolución.</p>
                    } @else {
                      <div class="overflow-x-auto rounded-lg border border-neutral-200">
                        <table class="pjud-table">
                          <thead><tr><th>Doc.</th><th>Anexo</th><th>Fecha de Ingreso</th><th>Tipo Escrito</th><th>Solicitante</th></tr></thead>
                          <tbody>
                            @for (e of d.escritos_resolver; track $index) {
                              <tr>
                                <td class="text-center">
                                  @if (e.doc) {
                                    <ng-container *ngTemplateOutlet="enlacePdf; context: { $implicit: e.doc }" />
                                  } @else { <span>-</span> }
                                </td>
                                <td class="text-center">
                                  @if (e.anexo.length > 0) {
                                    <button type="button" (click)="abrirAnexosTramite(e.anexo)"
                                            class="inline-flex items-center gap-1 text-amber-500 hover:text-amber-600"
                                            title="Ver anexos del escrito">
                                      <ng-container *ngTemplateOutlet="iconoCarpeta" />
                                      <span class="text-xs font-semibold text-neutral-500">{{ e.anexo.length }}</span>
                                    </button>
                                  } @else { <span>-</span> }
                                </td>
                                <td>{{ e.fecha_ingreso || '-' }}</td>
                                <td class="whitespace-normal">{{ e.tipo_escrito || '-' }}</td>
                                <td>{{ e.solicitante || '-' }}</td>
                              </tr>
                            }
                          </tbody>
                        </table>
                      </div>
                    }
                  }

                  <!-- Exhortos -->
                  @if (tab() === 'exhortos') {
                    @if (d.exhortos.length === 0) {
                      <p class="text-sm text-neutral-500">Sin exhortos registrados.</p>
                    } @else {
                      <div class="overflow-x-auto rounded-lg border border-neutral-200">
                        <table class="pjud-table">
                          <thead><tr><th>Rol Origen</th><th>Tipo Exhorto</th><th>Rol Destino</th><th>Fecha Ordena Exhorto</th><th>Fecha Ingreso Exhorto</th><th>Tribunal Destino</th><th>Estado Exhorto</th></tr></thead>
                          <tbody>
                            @for (x of d.exhortos; track $index) {
                              <tr>
                                <td>{{ x.rol_origen || '-' }}</td>
                                <td>{{ x.tipo_exhorto || 'Exhorto' }}</td>
                                <td class="text-center">
                                  @if (x.rol_destino.length > 0) {
                                    <button type="button" (click)="abrirRolDestino(x.rol_destino)"
                                            class="inline-flex items-center gap-1 text-amber-500 hover:text-amber-600"
                                            title="Ver rol destino">
                                      {{ nombresRolDestino(x.rol_destino) || 'Rol destino' }}
                                      
                                    </button>
                                  } @else { <span>-</span> }
                                </td>
                                <td>{{ x.fecha_ordena_exhorto || '-' }}</td>
                                <td>{{ x.fecha_ingreso_exhorto || '-' }}</td>
                                <td class="whitespace-normal">{{ x.tribunal_destino || '-' }}</td>
                                <td>
                                  @if (x.estado_exhorto) {
                                    <span class="badge-neutral">{{ x.estado_exhorto }}</span>
                                  } @else { <span>-</span> }
                                </td>
                              </tr>
                            }
                          </tbody>
                        </table>
                      </div>
                    }
                  }

                  <!-- Piezas Exhorto: solo cuando la causa ES un exhorto -->
                  @if (tab() === 'piezas_exhorto') {
                    <div class="overflow-x-auto rounded-lg border border-neutral-200">
                      <table class="pjud-table">
                        <thead>
                          <tr>
                            <th>Folio</th><th>Doc.</th><th>Cuaderno</th><th>Anexo</th>
                            <th>Etapa</th><th>Trámite</th><th>Desc. Trámite</th><th>Fec. Trámite</th><th>Foja</th>
                          </tr>
                        </thead>
                        <tbody>
                          @for (p of d.piezas_exhorto; track $index) {
                            <tr>
                              <td class="text-center">{{ p.folio || '-' }}</td>
                              <td class="text-center">
                                @if (p.doc) {
                                  <ng-container *ngTemplateOutlet="enlacePdf; context: { $implicit: p.doc }" />
                                } @else { <span>-</span> }
                              </td>
                              <td class="text-center">{{ p.cuaderno || '-' }}</td>
                              <td class="text-center">
                                @if (p.anexo.length > 0) {
                                  <span class="inline-flex items-center gap-1 text-amber-500">
                                    <ng-container *ngTemplateOutlet="iconoCarpeta" />
                                    <span class="text-xs font-semibold text-neutral-500">{{ p.anexo.length }}</span>
                                  </span>
                                } @else { <span>-</span> }
                              </td>
                              <td class="whitespace-normal">{{ p.etapa || '-' }}</td>
                              <td class="whitespace-normal">{{ p.tramite || '-' }}</td>
                              <td class="whitespace-normal">{{ p.descripcion_tramite || '-' }}</td>
                              <td>{{ p.fecha_tramite || '-' }}</td>
                              <td class="text-center">{{ p.foja || '-' }}</td>
                            </tr>
                          }
                        </tbody>
                      </table>
                    </div>
                  }
                </div>

                <p class="text-xs text-neutral-400">
                  Consultado directo al Poder Judicial.
                  @if (c.fecha_ultima_sincronizacion) {
                    <span>Última sincronización del PJUD: {{ c.fecha_ultima_sincronizacion }}.</span>
                  }
                </p>
              }
             }
            }
          </div>

          @if (docError()) {
            <p class="px-4 pb-2 text-sm text-danger-600">{{ docError() }}</p>
          }

          <div class="modal-footer">
            @if (datos()?.estado === 'listo') {
              <button (click)="actualizar()" class="btn-secondary" [disabled]="cargando()">
                {{ cargando() ? 'Actualizando...' : 'Actualizar desde el PJUD' }}
              </button>
            }
            <button (click)="cerrar()" class="btn-primary">Cerrar</button>
          </div>
        </div>
      </div>

      <!-- ── Anexos de un trámite de la Historia ──────────────────
           El endpoint entrega la columna "Anexo" como un array; la celda
           muestra una carpeta y este modal (por encima del principal) despliega
           el detalle (Doc., Fecha, Referencia). El "Doc." se abre en el visor
           del navegador con el mismo mecanismo que el resto de los PDF. -->
      @if (anexosTramite(); as anexos) {
        <div class="modal-backdrop !z-[60]" (click)="anexosTramite.set(null)">
          <div class="modal-content !z-[70] !max-w-2xl" (click)="$event.stopPropagation()">
            <div class="modal-header">
              <h3 class="text-lg font-semibold text-primary-700">Anexos del trámite</h3>
              <button (click)="anexosTramite.set(null)"
                      class="text-neutral-400 hover:text-neutral-600 text-xl leading-none">&times;</button>
            </div>
            <div class="modal-body">
              <div class="overflow-x-auto rounded-lg border border-neutral-200">
                <table class="pjud-table">
                  <thead><tr><th>Doc.</th><th>Fecha</th><th>Referencia</th></tr></thead>
                  <tbody>
                    @for (a of anexos; track $index) {
                      <tr>
                        <td class="text-center">
                          @if (a.doc) {
                            <ng-container *ngTemplateOutlet="enlacePdf; context: { $implicit: a.doc }" />
                          } @else { <span>-</span> }
                        </td>
                        <td>{{ a.fecha || '-' }}</td>
                        <td class="whitespace-normal">{{ a.referencia || '-' }}</td>
                      </tr>
                    }
                  </tbody>
                </table>
              </div>
              @if (docError()) {
                <p class="mt-2 text-sm text-danger-600">{{ docError() }}</p>
              }
            </div>
            <div class="modal-footer">
              <button (click)="anexosTramite.set(null)" class="btn-primary">Cerrar</button>
            </div>
          </div>
        </div>
      }

      <!-- ── Rol Destino de un Exhorto ──────────────────────────────
           Mismo mecanismo que "Anexos del trámite": la celda "Rol Destino"
           muestra una carpeta con el conteo y este modal (por encima del
           principal) despliega el detalle agrupado por rol destino, con sus
           trámites (Trámite, Referencia, Fecha, Doc.). -->
      @if (rolDestinoAbierto(); as destinos) {
        <div class="modal-backdrop !z-[60]" (click)="cerrarRolDestino()">
          <div class="modal-content !z-[70] !max-w-2xl" (click)="$event.stopPropagation()">
            <div class="modal-header">
              <h3 class="text-lg font-semibold text-primary-700">Rol Destino</h3>
              <button (click)="cerrarRolDestino()"
                      class="text-neutral-400 hover:text-neutral-600 text-xl leading-none">&times;</button>
            </div>
            <div class="modal-body">
              <table class="pjud-table">
                <thead><tr><th>Doc.</th><th>Fecha</th><th>Referencia</th><th>Trámite</th></tr></thead>
                <tbody>
                  @for (rd of destinos; track $index) {
                    @for (rol of rd.roles; track $index) {
                    
                      <tr>
                        <td class="text-center">
                          @if (rol.doc) {
                            <ng-container *ngTemplateOutlet="enlacePdf; context: { $implicit: rol.doc }" />
                          } @else { <span>-</span> }
                        </td>
                        <td>{{ rol.fecha || '-' }}</td>
                        <td class="whitespace-normal">{{ rol.referencia || '-' }}</td>
                        <td> {{ rol.tramite || 'Trámite' }}</td>
                      </tr>
                    }
                  }
                </tbody>
              </table>
              @if (docError()) {
                <p class="mt-2 text-sm text-danger-600">{{ docError() }}</p>
              }
            </div>
            <div class="modal-footer">
              <button (click)="cerrarRolDestino()" class="btn-primary">Cerrar</button>
            </div>
          </div>
        </div>
      }

      <!-- ── Georeferencia de un movimiento de la Historia ─────────
           Igual que en el modal de Familia: popup con tres pestañas: mapa
           (situado según latitud/longitud), imágenes (carrusel si hay más de
           una) y videos (por ahora siempre vacío). -->
      @if (georef(); as g) {
        <div class="modal-backdrop !z-[60]" (click)="cerrarGeoreferencia()">
          <div class="modal-content !z-[70] !max-w-2xl" (click)="$event.stopPropagation()">
            <div class="modal-header">
              <h3 class="text-lg font-semibold text-primary-700">Georeferencia</h3>
              <button (click)="cerrarGeoreferencia()"
                      class="text-neutral-400 hover:text-neutral-600 text-xl leading-none">&times;</button>
            </div>
            <div class="modal-body space-y-3">
              <div class="border-b border-neutral-200">
                <nav class="tabs-nav">
                  <button class="tab-link" [class.tab-link-activo]="georefTab() === 'mapa'" (click)="georefTab.set('mapa')">
                    Mapa
                  </button>
                  <button class="tab-link" [class.tab-link-activo]="georefTab() === 'imagenes'" (click)="georefTab.set('imagenes')">
                    Imágenes <span class="tab-contador">{{ g.imagenes.length }}</span>
                  </button>
                  <button class="tab-link" [class.tab-link-activo]="georefTab() === 'videos'" (click)="georefTab.set('videos')">
                    Videos <span class="tab-contador">{{ g.videos.length }}</span>
                  </button>
                </nav>
              </div>

              @if (georefTab() === 'mapa') {
                @if (g.mapa?.latitud && g.mapa?.longitud) {
                  <div class="overflow-hidden rounded-lg border border-neutral-200">
                    <iframe class="h-80 w-full" style="border:0" [src]="mapaSrc(g.mapa!.latitud!, g.mapa!.longitud!)"
                            loading="lazy" referrerpolicy="no-referrer-when-downgrade"></iframe>
                  </div>
                  <p class="text-xs text-neutral-500 space-x-2">
                    <span id="latitud"><span class="pjud-k">Latitud:</span> {{ g.mapa?.latitud }}</span>
                    <span id="longitud"><span class="pjud-k">Longitud:</span> {{ g.mapa?.longitud }}</span>
                    @if (g.mapa?.corrector) {
                      <span id="corrector"><span class="pjud-k">Corrector:</span> {{ g.mapa?.corrector }}</span>
                    }
                  </p>
                } @else {
                  <p class="text-sm text-neutral-500">Sin coordenadas registradas.</p>
                }
              }

              @if (georefTab() === 'imagenes') {
                @if (g.imagenes.length === 0) {
                  <p class="text-sm text-neutral-500">Sin imágenes registradas.</p>
                } @else {
                  <div class="flex flex-col items-center gap-2">
                    <img [src]="g.imagenes[imagenIdx()].img" alt="Imagen de georeferencia"
                         class="max-h-80 w-full rounded-lg border border-neutral-200 object-contain" />
                    @if (g.imagenes.length > 1) {
                      <div class="flex items-center gap-3">
                        <button type="button" class="btn-secondary btn-sm" (click)="imagenAnterior(g.imagenes.length)">‹ Anterior</button>
                        <span class="text-xs text-neutral-500">{{ imagenIdx() + 1 }} / {{ g.imagenes.length }}</span>
                        <button type="button" class="btn-secondary btn-sm" (click)="imagenSiguiente(g.imagenes.length)">Siguiente ›</button>
                      </div>
                    }
                  </div>
                }
              }

              @if (georefTab() === 'videos') {
                <p class="text-sm text-neutral-500">Sin videos registrados.</p>
              }
            </div>
            <div class="modal-footer">
              <button (click)="cerrarGeoreferencia()" class="btn-primary">Cerrar</button>
            </div>
          </div>
        </div>
      }

      <!-- ── Detalle de la Causa Origen (modal anidado) ─────────────
           De la causa origen solo tenemos rol/tribunal (no su id): se resuelve
           contra la cartera cargada, mismo mecanismo que el botón "Detalle
           PJUD" de Estado Diario/Movimientos (@see CausaService.pjudPorRol).
           Reutiliza este mismo componente para mostrarla, lo que de paso deja
           seguir bajando si esa causa también tiene su propia causa origen. -->
      @if (causaOrigenAbierta(); as origenCausa) {
        <app-pjud-movimientos-modal [causa]="origenCausa" (cerrado)="cerrarCausaOrigen()" />
      }
    }
  `,
  styles: [`
    .pjud-k { @apply font-semibold text-neutral-500; }
    .pjud-link { @apply text-primary-600 hover:underline font-medium cursor-pointer; }
    .pjud-doc { @apply text-danger-600 hover:underline font-medium; }

    .pjud-table { @apply min-w-full text-sm border-collapse; }
    .pjud-table th {
      @apply border border-neutral-200 bg-neutral-100 px-3 py-2 text-left
             text-xs font-semibold uppercase tracking-wide text-neutral-600 whitespace-nowrap;
    }
    .pjud-table td { @apply border border-neutral-200 px-3 py-1.5 align-top text-neutral-700 whitespace-nowrap; }
    .pjud-table tbody tr:nth-child(odd) { @apply bg-neutral-50/70; }
    .pjud-table tbody tr:hover { @apply bg-primary-50/40; }
  `],
})
export class PjudMovimientosModalComponent implements OnDestroy {
  private service = inject(CausaService);
  private sanitizer = inject(DomSanitizer);

  private _causa: Causa | null = null;
  private pollTimer: ReturnType<typeof setInterval> | null = null;

  @Input()
  set causa(c: Causa | null) {
    this.detenerPolling();
    this._causa = c;
    if (c !== null) {
      this.datos.set(null);
      this.tab.set('historia');
      this.cuadernoSel.set(null);
      this.verAnexos.set(false);
      this.verReceptor.set(false);
      this.anexosTramite.set(null);
      this.rolDestinoAbierto.set(null);
      this.docError.set(null);
      this.georef.set(null);
      this.georefTab.set('mapa');
      this.imagenIdx.set(0);
      this.causaOrigenAbierta.set(null);
      this.resolviendoOrigen.set(false);
      this.origenError.set(null);
      // Si ya estaba "listo" (sincronizada antes), reabrir el modal la vuelve
      // a consultar al PJUD por si hubo cambios, en vez de mostrar la foto
      // vieja; si nunca sincronizó o quedó en error, forzar no cambia nada
      // porque el backend igual dispara el scrape la primera vez.
      this.cargar(c.id, c.pjud_estado === 'listo');
    }
  }
  get causa(): Causa | null {
    return this._causa;
  }

  ngOnDestroy(): void {
    this.detenerPolling();
  }

  @Output() cerrado = new EventEmitter<void>();
  /** Cada vez que se consulta al PJUD (abrir, Reintentar, Actualizar, cambiar
   *  cuaderno) se avisa el estado resultante: el botón que abrió este modal
   *  vive en otra pantalla y no se entera solo de que acá se disparó un
   *  scrape nuevo. Así su ícono y la columna "Ult. Sync. Pjud" se actualizan
   *  sin esperar a que se recargue toda la lista. */
  @Output() estadoPjud = new EventEmitter<{ causaId: number; estado: PjudMovimientosResponse['estado'] }>();

  cargando = signal(false);
  error = signal<string | null>(null);
  datos = signal<PjudMovimientosResponse | null>(null);
  tab = signal<TabPjud>('historia');
  cuadernoSel = signal<number | null>(null);
  verAnexos = signal(false);
  verReceptor = signal(false);
  /** Array `anexo` del trámite de la Historia que se está mirando en el modal
   *  secundario; `null` = cerrado. */
  anexosTramite = signal<PjudHistoriaAnexoItem[] | null>(null);
  /** Rol Destino de un exhorto que se está mirando en el modal secundario;
   *  `null` = cerrado. */
  rolDestinoAbierto = signal<PjudExhortoRolDestinoItem[] | null>(null);
  docError = signal<string | null>(null);

  /** Georeferencia del movimiento que se está mirando en el popup; `null` = cerrado. */
  georef = signal<PjudGeoreferencia | null>(null);
  georefTab = signal<'mapa' | 'imagenes' | 'videos'>('mapa');
  imagenIdx = signal(0);

  /** Causa Origen resuelta contra la cartera cargada, mostrada en el modal
   *  anidado; `null` = cerrado. */
  causaOrigenAbierta = signal<Causa | null>(null);
  resolviendoOrigen = signal(false);
  origenError = signal<string | null>(null);

  /** Petición en vuelo: se cancela al lanzar otra para que la respuesta
   *  tardía del cuaderno anterior no pise la del nuevo. */
  private peticion: Subscription | null = null;

  /** Una respuesta del cuaderno recién elegido NO pasa por
   *  `conservarDatosEnError` (que mientras sincroniza descarta todo lo nuevo y
   *  dejaba Historia/Litigantes/etc. del cuaderno anterior). Con `causa` se
   *  usa tal cual; sin ella se conserva la cabecera previa y se vacían las
   *  listas, que eran del otro cuaderno. */
  private aplicar(res: PjudMovimientosResponse, cambioCuaderno: boolean): void {
    const previo = this.datos();
    if (!cambioCuaderno || res.estado === 'sin_credenciales' || !previo?.causa) {
      this.datos.set(conservarDatosEnError(res, previo));
    } else if (res.causa) {
      this.datos.set(res);
    } else {
      this.datos.set({
        ...conservarDatosEnError(res, previo),
        historia: [], litigantes: [], notificaciones: [],
        escritos_resolver: [], exhortos: [], piezas_exhorto: [],
      });
    }
  }

  private cargar(causaId: number, forzar: boolean, cuaderno?: number, cambioCuaderno = false): void {
    this.detenerPolling();
    this.cargando.set(true);
    this.error.set(null);
    this.peticion = this.service.pjudMovimientos(causaId, forzar, cuaderno).subscribe({
      next: (res) => {
        this.aplicar(res, cambioCuaderno);
        // Lo elegido por el usuario manda sobre lo que informe la respuesta.
        if (cuaderno == null && res.estado === 'listo' && res.cuaderno_consultado_id != null) {
          this.cuadernoSel.set(res.cuaderno_consultado_id);
        }
        this.cargando.set(false);
        this.estadoPjud.emit({ causaId, estado: res.estado });
        if (res.estado === 'sincronizando') {
          this.iniciarPolling(causaId, cuaderno);
        }
      },
      error: (err) => {
        this.cargando.set(false);
        this.datos.set(null);
        this.error.set(
          err.error?.detail || 'No se pudo obtener el detalle desde el PJUD',
        );
      },
    });
  }

  /** Mientras el popup siga abierto y el PJUD siga sincronizando, pregunta
   *  cada `INTERVALO_POLL_MS` (sin `forzar`, solo consulta el estado) y
   *  refresca el popup solo con lo que vuelva; se detiene sola al salir de
   *  'sincronizando', o antes si el usuario cierra el modal, cambia de
   *  cuaderno o dispara otra consulta (Actualizar/Reintentar). */
  private iniciarPolling(causaId: number, cuaderno?: number): void {
    this.detenerPolling();
    this.pollTimer = setInterval(() => {
      this.peticion?.unsubscribe();
      this.peticion = this.service.pjudEstado(causaId).subscribe({
        next: (est) => {
          if (est.estado === 'sincronizando') return;
          // Terminó: recién ahora se pide el detalle (una sola vez). Mientras
          // tanto la pantalla no se toca: solo se pregunta el estado, liviano.
          this.detenerPolling();
          this.cargar(causaId, false, cuaderno, cuaderno != null);
        },
        // Error de red en un tick: se sigue preguntando en el próximo.
        error: () => {},
      });
    }, INTERVALO_POLL_MS);
  }

  private detenerPolling(): void {
    if (this.pollTimer) clearInterval(this.pollTimer);
    this.pollTimer = null;
    this.peticion?.unsubscribe();
    this.peticion = null;
  }

  reintentar(): void {
    if (this.causa) this.cargar(this.causa.id, false, this.cuadernoSel() ?? undefined);
  }

  actualizar(): void {
    if (this.causa) this.cargar(this.causa.id, true, this.cuadernoSel() ?? undefined);
  }

  cambiarCuaderno(id: number): void {
    if (!this.causa) return;
    // El selector refleja de inmediato lo elegido, sin esperar al PJUD.
    this.cuadernoSel.set(id);
    this.cargar(this.causa.id, false, id, true);
  }

  /** Estado Proc. y Etapa cambian por cuaderno (no son fijos de la causa):
   *  se pinta el del cuaderno seleccionado, con el primero como respaldo
   *  mientras no haya selección (p.ej. la primera carga). */
  cuadernoActual(cuadernos: PjudCuaderno[]): PjudCuaderno | undefined {
    return cuadernos.find((cu) => cu.id === this.cuadernoSel()) ?? cuadernos[0];
  }

  /** Nombre(s) de los roles destino de un exhorto para mostrar en la fila
   *  (p.ej. "E-2417-2025"); si son varios (un mismo exhorto puede tener más
   *  de un rol destino) los junta en vez de mostrar solo el primero. */
  nombresRolDestino(destinos: PjudExhortoRolDestinoItem[]): string {
    return destinos.map((d) => d.nombre).filter((n): n is string => !!n).join(', ');
  }

  /** Abre el modal secundario con el detalle del Rol Destino de un exhorto
   *  (agrupado por rol destino, cada uno con sus trámites). */
  abrirRolDestino(destinos: PjudExhortoRolDestinoItem[]): void {
    this.docError.set(null);
    this.rolDestinoAbierto.set(destinos);
  }

  cerrarRolDestino(): void {
    this.rolDestinoAbierto.set(null);
  }

  /** Un documento se pinta azul (certificado) si el backend lo marcó así
   *  (`tipo === 'certificado'`) o si la URL del proveedor trae el sufijo
   *  `_doc2`, que es como el OJV nombra el certificado de un escrito. */
  esCertificado(url: string | null | undefined, tipo?: string): boolean {
    return tipo === 'certificado' || (url ?? '').includes('_doc2');
  }

  /** Abre el modal secundario con el detalle del array de anexos de un trámite
   *  de la Historia (Doc., Fecha, Referencia). */
  abrirAnexosTramite(anexos: PjudHistoriaAnexoItem[]): void {
    this.docError.set(null);
    this.anexosTramite.set(anexos);
  }

  abrirGeoreferencia(g: PjudGeoreferencia): void {
    this.georefTab.set('mapa');
    this.imagenIdx.set(0);
    this.georef.set(g);
  }

  cerrarGeoreferencia(): void {
    this.georef.set(null);
  }

  /** Resuelve la Causa Origen (solo tenemos su rol/tribunal) contra la
   *  cartera cargada —mismo mecanismo que el botón "Detalle PJUD" de Estado
   *  Diario/Movimientos— y, si calza, abre el modal anidado con su detalle. */
  abrirCausaOrigen(origen: PjudCausaOrigen): void {
    if (!origen.rol || !origen.tribunal) return;
    this.origenError.set(null);
    this.resolviendoOrigen.set(true);
    this.service.pjudPorRol(origen.rol, origen.tribunal).subscribe({
      next: (res) => {
        this.resolviendoOrigen.set(false);
        if (res.causa) {
          this.causaOrigenAbierta.set(res.causa);
        } else {
          this.origenError.set('La causa origen no está en la cartera cargada.');
        }
      },
      error: () => {
        this.resolviendoOrigen.set(false);
        this.origenError.set('No se pudo resolver la causa origen.');
      },
    });
  }

  cerrarCausaOrigen(): void {
    this.causaOrigenAbierta.set(null);
  }

  /** Embed de Google Maps sin API key, situado en la latitud/longitud del
   *  movimiento. Se marca como segura porque la arma este mismo componente. */
  mapaSrc(latitud: string, longitud: string): SafeResourceUrl {
    const url = `https://www.google.com/maps?q=${encodeURIComponent(latitud)},${encodeURIComponent(longitud)}&z=15&output=embed`;
    return this.sanitizer.bypassSecurityTrustResourceUrl(url);
  }

  imagenSiguiente(total: number): void {
    this.imagenIdx.set((this.imagenIdx() + 1) % total);
  }

  imagenAnterior(total: number): void {
    this.imagenIdx.set((this.imagenIdx() - 1 + total) % total);
  }

  /**
   * Abre un documento del detalle en el visor del navegador, sin descargarlo.
   *
   * El backend (`/causas/pjud/documento`) baja el PDF del proveedor —que va por
   * `http`, como adjunto y sin CORS— y lo reenvía `https`/inline. Se pide como
   * blob (el interceptor le pone el token) y se navega la pestaña al
   * `objectURL`: la pestaña se abre YA, en el gesto del clic, para que el
   * bloqueador de pop-ups no la mate mientras llega la respuesta.
   */
  abrirDocumento(url: string | null | undefined): void {
    if (!url) return;
    this.docError.set(null);
    const win = window.open('', '_blank');
    this.service.pjudDocumento(url).subscribe({
      next: (blob) => {
        const obj = URL.createObjectURL(blob);
        if (win) win.location.href = obj;
        else window.open(obj, '_blank');
        // Para entonces el visor ya cargó el PDF; revocar libera la memoria
        // sin afectar la pestaña abierta.
        setTimeout(() => URL.revokeObjectURL(obj), 60_000);
      },
      error: () => {
        win?.close();
        this.docError.set('No se pudo abrir el documento desde el PJUD.');
      },
    });
  }

  cerrar(): void {
    this.cerrado.emit();
  }
}
