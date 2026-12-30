import {
  Component,
  ElementRef,
  Injector,
  OnDestroy,
  OnInit,
  TemplateRef,
  afterNextRender,
  computed,
  contentChild,
  inject,
  input,
  signal,
  viewChild,
} from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import type { EChartsCoreOption } from 'echarts/core';
import { Subscription } from 'rxjs';

import {
  ConversacionWhatsapp,
  FiltroWhatsapp,
  FuenteWhatsapp,
  MensajeWhatsapp,
  ResumenWhatsappResponse,
} from '@core/models/whatsapp-log.model';
import { ChipFiltro, FiltrosPanelComponent } from '../filtros-panel/filtros-panel.component';

/** Colores de las series, validados para daltonismo sobre fondo blanco. Van
 *  pegados al tipo de mensaje: filtrar no los reparte de nuevo. */
const SERIES = [
  { campo: 'enviados', nombre: 'Enviados', color: '#16a34a' },
  { campo: 'recibidos', nombre: 'Recibidos', color: '#2563eb' },
  { campo: 'erroneos', nombre: 'Erróneos', color: '#dc2626' },
] as const;

const FUENTE = 'Inter, system-ui, -apple-system, sans-serif';

/** Los mensajes de un mismo día, bajo su separador. */
interface DiaDeChat {
  clave: string;
  etiqueta: string;
  mensajes: MensajeWhatsapp[];
}

/**
 * Los mensajes de WhatsApp del sistema, dibujados como una conversación de
 * WhatsApp: la lista de números a la izquierda y el chat a la derecha.
 *
 * **Es solo lectura.** Los recordatorios los envía el sistema y las respuestas las
 * procesa el webhook; acá se mira qué pasó.
 *
 * Copia idéntica en `frontend`, `ionic_app` y `admin_app`. Lo que cambia entre
 * ellas entra desde afuera: los datos por `fuente`, los estudios por `clientes`
 * (solo la consola) y el gráfico como plantilla, porque el componente que envuelve
 * a ECharts vive en un lugar distinto en cada una:
 *
 *     <app-whatsapp-chat [fuente]="servicio">
 *       <ng-template #grafico let-opciones><app-grafico [opciones]="opciones" /></ng-template>
 *     </app-whatsapp-chat>
 */
@Component({
  selector: 'app-whatsapp-chat',
  standalone: true,
  imports: [CommonModule, FormsModule, FiltrosPanelComponent],
  styles: `
    /* El fondo del chat: el beige de WhatsApp con una trama tenue. */
    .wa-fondo {
      background-color: #efeae2;
      background-image: radial-gradient(rgba(17, 27, 33, 0.05) 1px, transparent 1px);
      background-size: 18px 18px;
    }
    .wa-burbuja { box-shadow: 0 1px 0.5px rgba(11, 20, 26, 0.13); }
    /* La punta de la burbuja. */
    .wa-sale { border-top-right-radius: 0; }
    .wa-entra { border-top-left-radius: 0; }
  `,
  template: `
    <div class="space-y-4">
      <div class="flex items-start gap-3">
        <div class="min-w-0 flex-1">
          <h1 class="text-2xl font-bold text-neutral-800">WhatsApp</h1>
          <p class="mt-1 text-neutral-500">
            Los recordatorios enviados y sus respuestas
            @if (resumen(); as r) {
              <span class="whitespace-nowrap">· {{ legible(r.desde) }} al {{ legible(r.hasta) }}</span>
            }
          </p>
        </div>
        <button type="button" class="btn-secondary btn-sm shrink-0" (click)="recargar()"
                [disabled]="cargandoLista()">Actualizar</button>
      </div>

      <app-filtros-panel [chips]="chips()" titulo="Filtrar los mensajes"
                         (aplicar)="aplicar()" (limpiar)="limpiar()" (quitar)="quitarChip($event)">
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="form-label" for="wa-desde">Desde</label>
            <input id="wa-desde" type="date" class="form-input" [(ngModel)]="borrador.desde" />
          </div>
          <div>
            <label class="form-label" for="wa-hasta">Hasta</label>
            <input id="wa-hasta" type="date" class="form-input" [(ngModel)]="borrador.hasta" />
          </div>
        </div>
        @if (clientes(); as lista) {
          <div>
            <label class="form-label" for="wa-cliente">Cliente</label>
            <select id="wa-cliente" class="form-select" [(ngModel)]="borrador.cliente_id">
              <option [ngValue]="''">Todos</option>
              @for (c of lista; track c.id) {
                <option [ngValue]="c.id">{{ c.nombre }}</option>
              }
            </select>
          </div>
        }
        <div>
          <label class="form-label" for="wa-numero">Número o contacto</label>
          <input id="wa-numero" type="text" class="form-input" [(ngModel)]="borrador.numero"
                 placeholder="+56 9 1234 5678" />
        </div>
        <div>
          <label class="form-label" for="wa-rol">Causa (rol)</label>
          <input id="wa-rol" type="text" class="form-input" [(ngModel)]="borrador.rol"
                 placeholder="C-1234-2026" />
        </div>
        <div>
          <label class="form-label" for="wa-tipo">Tipo</label>
          <select id="wa-tipo" class="form-select" [(ngModel)]="borrador.tipo">
            <option value="">Todos</option>
            <option value="enviado">Enviados</option>
            <option value="recibido">Recibidos</option>
            <option value="erroneo">Erróneos</option>
          </select>
        </div>
        <div>
          <label class="form-label" for="wa-motivo">Motivo del error</label>
          <input id="wa-motivo" type="text" class="form-input" [(ngModel)]="borrador.motivo"
                 placeholder="Texto o código, p. ej. 131037" />
        </div>
        <div>
          <label class="form-label" for="wa-proveedor">Proveedor</label>
          <select id="wa-proveedor" class="form-select" [(ngModel)]="borrador.proveedor">
            <option value="">Todos</option>
            <option value="meta">Meta</option>
            <option value="twilio">Twilio</option>
            <option value="whapi">Whapi</option>
          </select>
        </div>
      </app-filtros-panel>

      <!-- Totales y gráfico -->
      <section class="card" aria-label="Mensajes por día">
        <div class="flex flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3">
          @for (s of series; track s.campo) {
            <p class="flex items-center gap-2 text-sm text-neutral-600">
              <span class="h-2.5 w-2.5 rounded-sm" [style.background]="s.color" aria-hidden="true"></span>
              {{ s.nombre }}
              <span class="text-lg font-semibold text-neutral-800">{{ resumen()?.[s.campo] ?? '—' }}</span>
            </p>
          }
          <div class="ml-auto flex gap-2">
            @if (verGrafico()) {
              <button type="button" class="btn-secondary btn-sm" (click)="verTabla.set(!verTabla())">
                {{ verTabla() ? 'Ver gráfico' : 'Ver tabla' }}
              </button>
            }
            <button type="button" class="btn-secondary btn-sm" (click)="verGrafico.set(!verGrafico())"
                    [attr.aria-expanded]="verGrafico()">
              {{ verGrafico() ? 'Ocultar' : 'Mostrar gráfico' }}
            </button>
          </div>
        </div>
        @if (verGrafico()) {
          <div class="border-t border-neutral-200 px-4 py-3">
            @if (errorResumen()) {
              <p class="py-10 text-center text-sm text-neutral-500">No se pudo cargar el gráfico.</p>
            } @else if (!resumen()) {
              <p class="py-10 text-center text-sm text-neutral-500">Cargando…</p>
            } @else if (diasConMensajes().length === 0) {
              <p class="py-10 text-center text-sm text-neutral-500">No hay mensajes en estas fechas.</p>
            } @else if (verTabla()) {
              <div class="table-wrapper max-h-56 overflow-y-auto">
                <table class="data-table">
                  <thead>
                    <tr>
                      <th scope="col">Día</th>
                      @for (s of series; track s.campo) { <th scope="col">{{ s.nombre }}</th> }
                    </tr>
                  </thead>
                  <tbody>
                    @for (d of diasConMensajes(); track d.dia) {
                      <tr>
                        <td>{{ legible(d.dia) }}</td>
                        @for (s of series; track s.campo) { <td class="tabular-nums">{{ d[s.campo] }}</td> }
                      </tr>
                    }
                  </tbody>
                </table>
              </div>
            } @else {
              <ng-container [ngTemplateOutlet]="plantillaGrafico() ?? null"
                            [ngTemplateOutletContext]="{ $implicit: opciones() }" />
            }
          </div>
        }
      </section>

      <!-- Las dos columnas de WhatsApp. En el celular se ve una a la vez. -->
      <div #marco class="flex h-[calc(100dvh-9rem)] min-h-[26rem] overflow-hidden rounded-xl border
                  border-neutral-200 bg-white shadow-sm">
        <!-- Conversaciones -->
        <section class="w-full flex-col border-r border-neutral-200 md:flex md:w-80 lg:w-96 shrink-0"
                 [class]="seleccion() ? 'hidden' : 'flex'" aria-label="Conversaciones">
          <div class="bg-[#f0f2f5] px-3 py-2.5">
            <input type="search" class="w-full rounded-lg border-0 bg-white px-3 py-2 text-sm
                          text-neutral-800 placeholder:text-neutral-500 focus:outline-none
                          focus:ring-2 focus:ring-[#00a884]"
                   [(ngModel)]="borrador.numero" (keyup.enter)="aplicar()"
                   (search)="borrador.numero || aplicar()"
                   aria-label="Buscar un número o contacto" placeholder="Buscar un número o contacto" />
          </div>

          <div class="flex-1 overflow-y-auto">
            @if (errorLista()) {
              <div class="p-6 text-center text-sm">
                <p class="font-medium text-danger-700">No se pudieron cargar los mensajes.</p>
                <p class="mt-1 text-neutral-500">{{ errorLista() }}</p>
                <button type="button" class="btn-secondary btn-sm mt-3" (click)="recargar()">Reintentar</button>
              </div>
            } @else if (conversaciones().length === 0) {
              <div class="p-6 text-center text-sm text-neutral-500">
                @if (cargandoLista()) {
                  Cargando…
                } @else if (chips().length) {
                  <p class="font-medium text-neutral-700">Ningún mensaje con estos filtros</p>
                  <button type="button" class="mt-1 text-primary-700 hover:underline"
                          (click)="limpiar()">Quitar los filtros</button>
                } @else {
                  <p class="font-medium text-neutral-700">Todavía no hay mensajes</p>
                  <p class="mt-1">Aparecerán acá desde el próximo recordatorio que se envíe por WhatsApp.</p>
                }
              </div>
            }

            @for (c of conversaciones(); track clave(c)) {
              <button type="button" (click)="elegir(c)" [attr.aria-current]="esActual(c)"
                      class="flex w-full items-center gap-3 border-b border-neutral-100 px-3 py-3 text-left
                             focus:outline-none focus-visible:bg-[#f0f2f5]"
                      [class]="esActual(c) ? 'bg-[#f0f2f5]' : 'hover:bg-[#f5f6f6]'">
                <ng-container [ngTemplateOutlet]="avatar" [ngTemplateOutletContext]="{ $implicit: c }" />
                <span class="min-w-0 flex-1">
                  <span class="flex items-baseline gap-2">
                    <span class="flex-1 truncate text-[15px] text-[#111b21]">{{ nombre(c) }}</span>
                    <span class="shrink-0 text-xs text-[#667781]">{{ fechaCorta(c.ultimo.fecha_hora) }}</span>
                  </span>
                  @if (subtitulo(c)) {
                    <span class="block truncate text-xs text-[#667781]">{{ subtitulo(c) }}</span>
                  }
                  <span class="mt-0.5 flex items-center gap-1 text-sm text-[#667781]">
                    <ng-container [ngTemplateOutlet]="tics" [ngTemplateOutletContext]="{ $implicit: c.ultimo }" />
                    <span class="flex-1 truncate">{{ c.ultimo.texto }}</span>
                    @if (c.errores) {
                      <span class="shrink-0 rounded-full bg-danger-600 px-1.5 text-xs font-semibold leading-5 text-white"
                            [title]="c.errores + ' con error'">
                        {{ c.errores }}<span class="sr-only"> con error</span>
                      </span>
                    }
                  </span>
                </span>
              </button>
            }

            @if (pagina() < totalPaginas()) {
              <button type="button" class="w-full py-3 text-sm text-[#008069] hover:underline"
                      (click)="masConversaciones()" [disabled]="cargandoLista()">
                {{ cargandoLista() ? 'Cargando…' : 'Ver más conversaciones' }}
              </button>
            }
          </div>
        </section>

        <!-- Chat -->
        <section class="min-w-0 flex-1 flex-col md:flex" [class]="seleccion() ? 'flex' : 'hidden'"
                 aria-label="Mensajes">
          @if (seleccion(); as c) {
            <header class="flex items-center gap-3 bg-[#f0f2f5] px-3 py-2.5">
              <button type="button" class="rounded-full p-1 text-[#54656f] hover:bg-black/5 md:hidden"
                      (click)="cerrar()" aria-label="Volver a las conversaciones">
                <svg class="h-6 w-6" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 19l-7-7 7-7" />
                </svg>
              </button>
              <ng-container [ngTemplateOutlet]="avatar" [ngTemplateOutletContext]="{ $implicit: c }" />
              <div class="min-w-0">
                <p class="truncate text-[15px] font-medium text-[#111b21]">{{ nombre(c) }}</p>
                @if (subtitulo(c)) {
                  <p class="truncate text-xs text-[#667781]">{{ subtitulo(c) }}</p>
                }
              </div>
            </header>

            <div #hilo class="wa-fondo flex-1 overflow-y-auto px-3 py-3 md:px-10">
              @if (errorChat()) {
                <div class="mx-auto max-w-xs rounded-lg bg-white p-4 text-center text-sm">
                  <p class="text-danger-700">No se pudo cargar la conversación.</p>
                  <button type="button" class="btn-secondary btn-sm mt-3"
                          (click)="cargarMensajes()">Reintentar</button>
                </div>
              } @else if (cargandoChat() && mensajes().length === 0) {
                <p class="py-10 text-center text-sm text-[#54656f]">Cargando…</p>
              }
              @if (hayMas()) {
                <div class="mb-2 text-center">
                  <button type="button" (click)="anteriores()" [disabled]="cargandoChat()"
                          class="wa-burbuja rounded-full bg-white px-3 py-1 text-xs text-[#008069] hover:underline">
                    {{ cargandoChat() ? 'Cargando…' : 'Ver mensajes anteriores' }}
                  </button>
                </div>
              }

              @for (dia of dias(); track dia.clave) {
                <!-- El contenedor hace que el separador fijo se vaya con su día. -->
                <div>
                  <div class="pointer-events-none sticky top-0 z-10 my-2 text-center">
                    <span class="wa-burbuja inline-block rounded-lg bg-white px-3 py-1 text-xs text-[#54656f]">
                      {{ dia.etiqueta }}
                    </span>
                  </div>
                  @for (m of dia.mensajes; track m.id) {
                    <div class="mb-1.5 flex" [class.justify-end]="m.tipo !== 'recibido'" [id]="'wa-' + m.id">
                      <article class="wa-burbuja max-w-[85%] rounded-lg px-2.5 py-1.5 text-sm text-[#111b21] md:max-w-[65%]"
                               [class]="claseBurbuja(m)">
                        @if (m.cita; as cita) {
                          <button type="button" (click)="irA(cita.id)"
                                  class="mb-1 block w-full rounded border-l-4 border-[#06cf9c] bg-black/5 px-2 py-1 text-left">
                            <span class="block text-xs font-medium text-[#008069]">En respuesta a</span>
                            <span class="line-clamp-2 whitespace-pre-line break-words text-xs text-[#667781]">{{ cita.texto }}</span>
                          </button>
                        }
                        <p class="whitespace-pre-wrap break-words">{{ m.texto }}</p>
                        @if (m.tipo === 'erroneo') {
                          <div class="mt-1.5 border-t border-danger-200 pt-1.5 text-xs text-danger-700">
                            <p class="break-words"><span class="font-semibold">No se entregó.</span> {{ m.error_motivo }}</p>
                            <p class="mt-0.5 text-[#667781]">
                              @if (m.error_codigo && !m.error_motivo?.includes(m.error_codigo)) {
                                Código {{ m.error_codigo }}.
                              }
                              @if (m.intentos > 1) {
                                {{ m.intentos }} intentos, el último a las {{ m.fecha_actualizacion | date: 'HH:mm' }}
                              }
                            </p>
                          </div>
                        }
                        <p class="mt-0.5 flex items-center justify-end gap-1 text-[11px] text-[#667781]">
                          <span>{{ proveedores[m.proveedor] }} ·</span>
                          <time [attr.datetime]="m.fecha_hora"
                                [title]="m.fecha_hora | date: 'dd-MM-yyyy HH:mm:ss'">{{ m.fecha_hora | date: 'HH:mm' }}</time>
                          <ng-container [ngTemplateOutlet]="tics" [ngTemplateOutletContext]="{ $implicit: m }" />
                        </p>
                      </article>
                    </div>
                  }
                </div>
              }
            </div>

            <footer class="bg-[#f0f2f5] px-4 py-3 text-center text-xs text-[#54656f]">
              Solo lectura: los recordatorios los envía el sistema.
            </footer>
          } @else {
            <div class="flex flex-1 flex-col items-center justify-center bg-[#f0f2f5] p-8 text-center">
              <svg class="h-16 w-16 text-[#a8b3ba]" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1"
                      d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z" />
              </svg>
              <p class="mt-3 text-[#54656f]">Elige una conversación para ver sus mensajes</p>
            </div>
          }
        </section>
      </div>
    </div>

    <ng-template #avatar let-c>
      <span class="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-[#dfe5e7]
                   text-base font-medium text-[#54656f]" aria-hidden="true">
        @if (c.contacto) {
          {{ c.contacto[0] | uppercase }}
        } @else {
          <svg class="h-6 w-6" fill="currentColor" viewBox="0 0 24 24">
            <path d="M12 12a4.5 4.5 0 100-9 4.5 4.5 0 000 9zm0 2c-4 0-8 2-8 5.2V21h16v-1.8C20 16 16 14 12 14z" />
          </svg>
        }
      </span>
    </ng-template>

    <!-- Los tics: uno enviado, dos entregado, dos azules leído. -->
    <ng-template #tics let-m>
      @if (m.tipo !== 'recibido') {
        @if (m.estado === 'fallido') {
          <svg class="h-4 w-4 shrink-0 text-danger-600" viewBox="0 0 20 20" fill="currentColor"
               role="img" aria-label="Con error">
            <path fill-rule="evenodd" clip-rule="evenodd"
                  d="M18 10a8 8 0 11-16 0 8 8 0 0116 0zM10 5a1 1 0 00-1 1v4a1 1 0 102 0V6a1 1 0 00-1-1zm0 10a1.2 1.2 0 100-2.4 1.2 1.2 0 000 2.4z" />
          </svg>
        } @else {
          <svg class="h-4 w-4 shrink-0" viewBox="0 0 18 12" fill="none" stroke="currentColor" stroke-width="1.5"
               stroke-linecap="round" stroke-linejoin="round" role="img" [attr.aria-label]="etiquetaEstado(m)"
               [ngClass]="m.estado === 'leido' ? 'text-[#53bdeb]' : 'text-[#667781]'">
            <path d="M1.5 6.5l3 3 6-7" />
            @if (m.estado !== 'enviado') { <path d="M8.5 9l.5.5 6-7" /> }
          </svg>
        }
      }
    </ng-template>
  `,
})
export class WhatsappChatComponent implements OnInit, OnDestroy {
  fuente = input.required<FuenteWhatsapp>();
  /** Los estudios, para filtrar. Sin ellos (las apps de los estudios) no se muestra. */
  clientes = input<{ id: number; nombre: string }[] | null>(null);
  /** Estudio ya elegido al entrar, si se llega desde su ficha. */
  clienteInicial = input<number | null>(null);

  plantillaGrafico = contentChild<TemplateRef<{ $implicit: EChartsCoreOption }>>('grafico');
  private hilo = viewChild<ElementRef<HTMLElement>>('hilo');
  private marco = viewChild.required<ElementRef<HTMLElement>>('marco');
  private injector = inject(Injector);

  readonly series = SERIES;
  readonly proveedores = { meta: 'Meta', twilio: 'Twilio', whapi: 'Whapi' };

  conversaciones = signal<ConversacionWhatsapp[]>([]);
  pagina = signal(1);
  totalPaginas = signal(1);
  cargandoLista = signal(false);
  errorLista = signal<string | null>(null);

  resumen = signal<ResumenWhatsappResponse | null>(null);
  errorResumen = signal(false);
  /** En el celular parte cerrado: si no, las conversaciones quedan fuera de la vista. */
  verGrafico = signal(window.innerWidth >= 768);
  verTabla = signal(false);

  seleccion = signal<ConversacionWhatsapp | null>(null);
  mensajes = signal<MensajeWhatsapp[]>([]);
  hayMas = signal(false);
  cargandoChat = signal(false);
  errorChat = signal(false);

  /** Lo que se está escribiendo; `aplicado` es con lo que se consultó. */
  borrador: FiltroWhatsapp = vacio();
  private aplicado = signal<FiltroWhatsapp>(vacio());

  // Se cancela la anterior antes de pedir otra: una respuesta atrasada pondría los
  // mensajes de un número bajo el nombre de otro.
  private pedidoLista?: Subscription;
  private pedidoResumen?: Subscription;
  private pedidoChat?: Subscription;

  chips = computed<ChipFiltro[]>(() => {
    const f = this.aplicado();
    const lista: ChipFiltro[] = [];
    const agregar = (clave: keyof FiltroWhatsapp, etiqueta: string, valor: string) => {
      if (valor) lista.push({ clave, etiqueta, valor });
    };
    agregar('desde', 'Desde', this.legible(f.desde));
    agregar('hasta', 'Hasta', this.legible(f.hasta));
    if (f.cliente_id !== '') {
      const nombre = this.clientes()?.find((c) => c.id === f.cliente_id)?.nombre;
      agregar('cliente_id', 'Cliente', nombre ?? String(f.cliente_id));
    }
    agregar('numero', 'Número', f.numero);
    agregar('rol', 'Causa', f.rol);
    agregar('tipo', 'Tipo', { '': '', enviado: 'Enviados', recibido: 'Recibidos', erroneo: 'Erróneos' }[f.tipo]);
    agregar('motivo', 'Motivo', f.motivo);
    agregar('proveedor', 'Proveedor', f.proveedor ? this.proveedores[f.proveedor] : '');
    return lista;
  });

  /** Los mensajes en orden de lectura, agrupados por día. */
  dias = computed<DiaDeChat[]>(() => {
    const ordenados = [...this.mensajes()].sort(
      (a, b) => Date.parse(a.fecha_hora) - Date.parse(b.fecha_hora) || a.id - b.id
    );
    const dias: DiaDeChat[] = [];
    for (const m of ordenados) {
      const fecha = new Date(m.fecha_hora);
      const clave = fecha.toDateString();
      if (dias.at(-1)?.clave !== clave) {
        dias.push({ clave, etiqueta: this.etiquetaDia(fecha), mensajes: [] });
      }
      dias.at(-1)!.mensajes.push(m);
    }
    return dias;
  });

  diasConMensajes = computed(() =>
    (this.resumen()?.dias ?? []).filter((d) => d.enviados + d.recibidos + d.erroneos > 0)
  );

  opciones = computed<EChartsCoreOption>(() => {
    const dias = this.resumen()?.dias ?? [];
    // Con muchos días las barras son de un par de píxeles: el borde que separa los
    // segmentos se las comería.
    const borde = dias.length <= 62 ? 1 : 0;
    const texto = { color: '#737373', fontSize: 11, fontFamily: FUENTE };
    return {
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        textStyle: { color: '#404040', fontSize: 12, fontFamily: FUENTE },
      },
      // Sin leyenda propia: los totales de arriba ya nombran cada color.
      grid: { left: 8, right: 8, top: 12, bottom: 8, containLabel: true },
      xAxis: {
        type: 'category',
        data: dias.map((d) => this.legible(d.dia).slice(0, 5)),
        axisLine: { lineStyle: { color: '#e5e5e5' } },
        axisTick: { show: false },
        axisLabel: { ...texto, hideOverlap: true },
      },
      yAxis: {
        type: 'value',
        // Sin esto ECharts inventa medios mensajes cuando hay pocos.
        minInterval: 1,
        axisLabel: texto,
        splitLine: { lineStyle: { color: '#e5e5e5' } },
      },
      series: SERIES.map((s) => ({
        name: s.nombre,
        type: 'bar',
        stack: 'mensajes',
        barMaxWidth: 24,
        itemStyle: { color: s.color, borderColor: '#fff', borderWidth: borde },
        data: dias.map((d) => d[s.campo]),
      })),
    };
  });

  ngOnInit(): void {
    this.borrador.cliente_id = this.clienteInicial() ?? '';
    this.aplicar();
  }

  ngOnDestroy(): void {
    this.pedidoLista?.unsubscribe();
    this.pedidoResumen?.unsubscribe();
    this.pedidoChat?.unsubscribe();
  }

  // ── Filtros ──

  aplicar(): void {
    this.aplicado.set({ ...this.borrador });
    this.recargar();
  }

  limpiar(): void {
    this.borrador = vacio();
    this.aplicar();
  }

  quitarChip(clave: string): void {
    // Sobre lo aplicado y no sobre el borrador: quitar un filtro no debe activar
    // de paso otro que quedó a medio escribir.
    this.borrador = { ...this.aplicado(), [clave]: '' };
    this.aplicar();
  }

  // ── Carga ──

  /** Todo de nuevo con los filtros aplicados. La conversación abierta sigue
   *  abierta si todavía tiene mensajes que calcen. */
  recargar(): void {
    this.cargarResumen();
    this.cargarLista(1);
  }

  masConversaciones(): void {
    this.cargarLista(this.pagina() + 1);
  }

  private cargarLista(pagina: number): void {
    this.pedidoLista?.unsubscribe();
    this.cargandoLista.set(true);
    this.errorLista.set(null);
    this.pedidoLista = this.fuente().conversaciones(this.aplicado(), pagina).subscribe({
      next: (r) => {
        this.cargandoLista.set(false);
        this.pagina.set(r.page);
        this.totalPaginas.set(r.total_pages);
        if (pagina > 1) {
          // Si entró un mensaje entre medio, las páginas se corren y una
          // conversación puede venir repetida.
          const vistas = new Set(this.conversaciones().map((c) => this.clave(c)));
          this.conversaciones.update((lista) => [
            ...lista,
            ...r.conversaciones.filter((c) => !vistas.has(this.clave(c))),
          ]);
          return;
        }
        this.conversaciones.set(r.conversaciones);
        const actual = r.conversaciones.find((c) => this.esActual(c));
        if (actual) this.abrir(actual);
        else this.cerrar();
      },
      error: (e: { error?: { detail?: unknown } }) => {
        this.cargandoLista.set(false);
        if (pagina === 1) {
          this.conversaciones.set([]);
          this.totalPaginas.set(1);
          this.cerrar();
        }
        const detalle = e?.error?.detail;
        this.errorLista.set(typeof detalle === 'string' ? detalle : 'Intenta de nuevo en unos momentos.');
      },
    });
  }

  private cargarResumen(): void {
    this.pedidoResumen?.unsubscribe();
    this.errorResumen.set(false);
    this.pedidoResumen = this.fuente().resumen(this.aplicado()).subscribe({
      next: (r) => this.resumen.set(r),
      error: () => {
        this.resumen.set(null);
        this.errorResumen.set(true);
      },
    });
  }

  /** Abre la conversación y la deja entera a la vista. */
  elegir(c: ConversacionWhatsapp): void {
    this.abrir(c);
    this.marco().nativeElement.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  private abrir(c: ConversacionWhatsapp): void {
    if (!this.esActual(c)) this.mensajes.set([]);
    this.seleccion.set(c);
    this.cargarMensajes();
  }

  cerrar(): void {
    this.pedidoChat?.unsubscribe();
    this.cargandoChat.set(false);
    this.seleccion.set(null);
    this.mensajes.set([]);
    this.hayMas.set(false);
  }

  /** Los últimos mensajes de la conversación abierta, con la vista al final. */
  cargarMensajes(): void {
    this.pedirMensajes(null);
  }

  anteriores(): void {
    // Vienen del más nuevo al más viejo: se sigue desde el último.
    this.pedirMensajes(this.mensajes().at(-1)?.id ?? null);
  }

  private pedirMensajes(antes: number | null): void {
    const c = this.seleccion();
    if (!c) return;
    this.pedidoChat?.unsubscribe();
    this.cargandoChat.set(true);
    this.errorChat.set(false);
    this.pedidoChat = this.fuente().mensajes(this.aplicado(), c, antes).subscribe({
      next: (r) => {
        this.cargandoChat.set(false);
        this.hayMas.set(r.hay_mas);
        const hilo = this.hilo()?.nativeElement;
        const desdeElFinal = antes === null || !hilo ? 0 : hilo.scrollHeight - hilo.scrollTop;
        this.mensajes.update((previos) => (antes === null ? r.mensajes : [...previos, ...r.mensajes]));
        // Al abrir se parte abajo; al traer anteriores, lo que se leía no se mueve.
        afterNextRender(
          () => {
            const el = this.hilo()?.nativeElement;
            if (el) el.scrollTop = el.scrollHeight - desdeElFinal;
          },
          { injector: this.injector }
        );
      },
      error: () => {
        this.cargandoChat.set(false);
        this.errorChat.set(true);
      },
    });
  }

  /** Lleva al mensaje citado, si ya está cargado. */
  irA(id: number): void {
    document.getElementById(`wa-${id}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  // ── Presentación ──

  clave(c: ConversacionWhatsapp): string {
    return `${c.cliente_id}|${c.numero}`;
  }

  esActual(c: ConversacionWhatsapp): boolean {
    const s = this.seleccion();
    return !!s && this.clave(s) === this.clave(c);
  }

  nombre(c: ConversacionWhatsapp): string {
    return c.contacto || telefono(c.numero);
  }

  subtitulo(c: ConversacionWhatsapp): string {
    const partes = c.contacto ? [telefono(c.numero)] : [];
    // En la consola el mismo número puede estar en varios estudios.
    if (this.clientes()) partes.push(c.cliente_nombre ?? (c.cliente_id ? `Cliente ${c.cliente_id}` : 'Sin estudio'));
    return partes.join(' · ');
  }

  claseBurbuja(m: MensajeWhatsapp): string {
    if (m.tipo === 'recibido') return 'wa-entra bg-white';
    return m.tipo === 'erroneo' ? 'wa-sale bg-danger-50 ring-1 ring-danger-200' : 'wa-sale bg-[#d9fdd3]';
  }

  etiquetaEstado(m: MensajeWhatsapp): string {
    return m.estado === 'leido' ? 'Leído' : m.estado === 'entregado' ? 'Entregado' : 'Enviado';
  }

  /** `2026-08-12` → `12-08-2026`, sin pasar por Date (que desplaza el día). */
  legible(iso: string): string {
    const [a, m, d] = iso.split('-');
    return d ? `${d}-${m}-${a}` : iso;
  }

  /** Como en la lista de WhatsApp: la hora si es de hoy, "Ayer" o la fecha. */
  fechaCorta(iso: string): string {
    const fecha = new Date(iso);
    const hace = diasAtras(fecha);
    if (hace === 0) return fecha.toLocaleTimeString('es-CL', { hour: '2-digit', minute: '2-digit', hour12: false });
    if (hace === 1) return 'Ayer';
    return fecha.toLocaleDateString('es-CL', { day: '2-digit', month: '2-digit', year: 'numeric' });
  }

  private etiquetaDia(fecha: Date): string {
    const hace = diasAtras(fecha);
    if (hace === 0) return 'Hoy';
    if (hace === 1) return 'Ayer';
    return fecha.toLocaleDateString('es-CL', { day: 'numeric', month: 'long', year: 'numeric' });
  }
}

/** Cuántos días de calendario atrás fue: 0 = hoy. */
function diasAtras(fecha: Date): number {
  const medianoche = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  // round y no floor: el día del cambio de hora dura 23 o 25 horas.
  return Math.round((medianoche(new Date()) - medianoche(fecha)) / 86_400_000);
}

/** "56911111111" → "+56 9 1111 1111". */
function telefono(numero: string): string {
  if (!numero) return 'Sin número';
  const celular = /^56(9)(\d{4})(\d{4})$/.exec(numero);
  return celular ? `+56 ${celular[1]} ${celular[2]} ${celular[3]}` : `+${numero}`;
}

function vacio(): FiltroWhatsapp {
  return { desde: '', hasta: '', numero: '', rol: '', motivo: '', tipo: '', proveedor: '', cliente_id: '' };
}
