import { Component, OnInit, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { Observable } from 'rxjs';

import {
  ConfiguracionWhatsapp,
  ConfiguracionWhatsappUpdate,
  OperacionResponse,
} from '@core/models/configuracion-whatsapp.model';
import { NotificationService } from '@core/services/notification.service';
import { ConfiguracionWhatsappService } from './configuracion-whatsapp.service';

/**
 * La cuenta de WhatsApp del estudio: con qué proveedor y desde qué número se envían sus
 * recordatorios. La ve solo quien tiene el permiso (lo asigna la plataforma); a los demás
 * el backend les responde 403.
 *
 * "Probar conexión" y "Configurar webhook" trabajan con lo GUARDADO, así que con cambios
 * pendientes se pide guardar primero: probar la credencial vieja sería engañoso.
 *
 * Copia idéntica en `frontend` y `ionic_app`.
 */
@Component({
  selector: 'app-whatsapp-config',
  standalone: true,
  imports: [FormsModule, RouterLink],
  template: `
    <div class="max-w-3xl mx-auto space-y-6">
      <div>
        <a routerLink="/whatsapp" class="text-sm text-primary-600 hover:underline">&larr; Mensajes</a>
        <h1 class="text-2xl font-bold text-neutral-800 mt-1">Configuración de WhatsApp</h1>
        <p class="text-neutral-500 mt-1">
          Los recordatorios del estudio salen desde el número que configure acá. Sin esto no se
          envía ninguno.
        </p>
      </div>

      @if (cargando()) {
        <div class="card"><div class="card-body text-neutral-500">Cargando configuración...</div></div>
      } @else if (errorCarga()) {
        <div class="alert-danger">{{ errorCarga() }}</div>
      } @else {
        <div class="card">
          <div class="card-body space-y-5">
            <label class="flex items-start gap-3 cursor-pointer">
              <input type="checkbox" class="mt-1" [(ngModel)]="modelo.activo" />
              <span>
                <span class="font-medium text-neutral-800">Activar envío de WhatsApp</span>
                <span class="block text-sm text-neutral-500">
                  Se envían los recordatorios que venzan desde que lo active; los atrasados, no.
                </span>
              </span>
            </label>

            <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label class="form-label" for="wc-proveedor">Proveedor</label>
                <select id="wc-proveedor" class="form-select" [(ngModel)]="modelo.proveedor">
                  <option value="meta">Meta (API oficial de WhatsApp)</option>
                  <option value="twilio">Twilio</option>
                  <option value="whapi">Whapi</option>
                </select>
              </div>
              <div>
                <label class="form-label" for="wc-modo">Tipo de mensaje</label>
                <select id="wc-modo" class="form-select" [(ngModel)]="modelo.modo_envio">
                  <option value="plantilla">
                    {{ modelo.proveedor === 'whapi' ? 'Con botones' : 'Plantilla aprobada (con botones)' }}
                  </option>
                  <option value="texto">Solo texto</option>
                </select>
              </div>
            </div>

            @if (modelo.modo_envio === 'texto') {
              <div class="alert-warning text-sm">
                <span>
                  Sin botones no se puede responder «Resuelto» ni postergar desde WhatsApp.
                  @if (modelo.proveedor !== 'whapi') {
                    Además, WhatsApp solo entrega texto libre a quien escribió a este número en las
                    últimas 24 horas.
                  }
                </span>
              </div>
            }

            <hr class="border-neutral-200" />

            @if (modelo.proveedor === 'whapi') {
              <div class="alert-warning text-sm">
                <span>
                  Whapi no es la API oficial: funciona como un dispositivo vinculado, igual que
                  WhatsApp Web, y WhatsApp puede restringir el número. Use uno dedicado a los
                  avisos, no el principal del estudio.
                </span>
              </div>
              <div>
                <label class="form-label" for="wc-whapi">
                  Token del canal <span class="text-danger-600">*</span>
                  @if (guardada()?.tiene_whapi_token) {
                    <span class="ml-1 text-xs font-normal text-accent-600">(hay uno guardado)</span>
                  }
                </label>
                <input id="wc-whapi" type="password" class="form-input" [(ngModel)]="modelo.whapi_token"
                       [placeholder]="guardada()?.tiene_whapi_token ? 'Dejar vacío para no cambiarlo' : 'Token del canal en el panel de Whapi'"
                       autocomplete="new-password" />
                <p class="text-xs text-neutral-500 mt-1">
                  En el panel de Whapi cree un canal, vincule el número escaneando el código QR y copie su token.
                </p>
              </div>
            }

            @if (modelo.proveedor === 'twilio') {
              <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label class="form-label" for="wc-sid">Account SID <span class="text-danger-600">*</span></label>
                <input id="wc-sid" type="text" class="form-input" [(ngModel)]="modelo.twilio_account_sid"
                       placeholder="AC..." autocomplete="off" />
              </div>
              <div>
                <label class="form-label" for="wc-auth">
                  Auth Token <span class="text-danger-600">*</span>
                  @if (guardada()?.tiene_twilio_token) {
                    <span class="ml-1 text-xs font-normal text-accent-600">(hay uno guardado)</span>
                  }
                </label>
                <input id="wc-auth" type="password" class="form-input" [(ngModel)]="modelo.twilio_auth_token"
                       [placeholder]="guardada()?.tiene_twilio_token ? 'Dejar vacío para no cambiarlo' : 'Auth Token de la cuenta'"
                       autocomplete="new-password" />
              </div>
              <div>
                <label class="form-label" for="wc-numero">Número de WhatsApp emisor <span class="text-danger-600">*</span></label>
                <input id="wc-numero" type="text" class="form-input" [(ngModel)]="modelo.twilio_numero_whatsapp"
                       placeholder="+14155238886" autocomplete="off" />
              </div>
              @if (modelo.modo_envio !== 'texto') {
              <div>
                <label class="form-label" for="wc-content">Content SID de la plantilla <span class="text-danger-600">*</span></label>
                <input id="wc-content" type="text" class="form-input" [(ngModel)]="modelo.plantilla_content_sid"
                       placeholder="HX..." autocomplete="off" />
                <p class="text-xs text-neutral-500 mt-1">
                  Variables: <code>{{ '{{1}}' }}</code> rol, <code>{{ '{{2}}' }}</code> detalle y <code>{{ '{{3}}' }}</code> id del movimiento.
                </p>
              </div>
              }
              </div>
            }

            @if (modelo.proveedor === 'meta') {
              <div>
                <label class="form-label" for="wc-meta">
                  Token de acceso <span class="text-danger-600">*</span>
                  @if (guardada()?.tiene_token) {
                    <span class="ml-1 text-xs font-normal text-accent-600">(hay uno guardado)</span>
                  }
                </label>
                <input id="wc-meta" type="password" class="form-input" [(ngModel)]="modelo.meta_token"
                       [placeholder]="guardada()?.tiene_token ? 'Dejar vacío para no cambiarlo' : 'Token permanente de usuario del sistema'"
                       autocomplete="new-password" />
              </div>
              <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label class="form-label" for="wc-phone">Phone Number ID <span class="text-danger-600">*</span></label>
                <input id="wc-phone" type="text" class="form-input" [(ngModel)]="modelo.meta_phone_number_id"
                       placeholder="123456789012345" autocomplete="off" />
                <p class="text-xs text-neutral-500 mt-1">
                  El identificador del número en Meta, no el número de teléfono.
                </p>
              </div>
              <div>
                <label class="form-label" for="wc-version">Versión de la API</label>
                <input id="wc-version" type="text" class="form-input" [(ngModel)]="modelo.meta_version_api"
                       placeholder="v21.0" autocomplete="off" />
              </div>
              </div>
              @if (modelo.modo_envio !== 'texto') {
                <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label class="form-label" for="wc-plantilla">Nombre de la plantilla aprobada <span class="text-danger-600">*</span></label>
                <input id="wc-plantilla" type="text" class="form-input" [(ngModel)]="modelo.plantilla_nombre"
                       placeholder="recordatorio_estado_diario" autocomplete="off" />
                <p class="text-xs text-neutral-500 mt-1">
                  Variables: <code>{{ '{{1}}' }}</code> rol y <code>{{ '{{2}}' }}</code> detalle.
                </p>
              </div>
              <div>
                <label class="form-label" for="wc-idioma">Idioma de la plantilla</label>
                <input id="wc-idioma" type="text" class="form-input" [(ngModel)]="modelo.plantilla_idioma"
                       placeholder="es" autocomplete="off" />
              </div>
                </div>
              <div>
                <label class="form-label" for="wc-botones">Minutos de cada botón (opcional)</label>
                <input id="wc-botones" type="text" class="form-input" [(ngModel)]="modelo.plantilla_botones"
                       placeholder="0,60,1440" autocomplete="off" />
                <p class="text-xs text-neutral-500 mt-1">
                  «Resuelto» marca el movimiento como leído y los demás postergan lo que diga su texto («Recordar en 5 min»). Úselo solo si el texto no indica la duración: un número por botón, en el orden de la plantilla.
                </p>
              </div>
              }
            }

            <div class="rounded-lg bg-neutral-50 border border-neutral-200 p-4 space-y-3">
              <p class="text-sm font-medium text-neutral-800">Respuestas de los botones</p>
              @if (modelo.proveedor === 'whapi') {
                <p class="text-sm text-neutral-600">
                  Conecte el canal para que «Resuelto» y «Recordar en…» lleguen al sistema. Solo se
                  guardan los mensajes de personas a las que ya se envió un recordatorio; el resto
                  de los chats del número se ignora.
                </p>
                <button type="button" class="btn-secondary" (click)="configurarWebhook()"
                        [disabled]="!!ocupado()">
                  {{ ocupado() === 'webhook' ? 'Configurando...' : 'Configurar webhook' }}
                </button>
              }
              @if (modelo.proveedor === 'twilio') {
              <div>
                <label class="form-label" for="wc-url-tw">URL para «When a message comes in»</label>
                <input id="wc-url-tw" type="text" class="form-input" [value]="guardada()?.url_webhook_twilio || ''" readonly
                       placeholder="Guarde la configuración para obtenerla"
                       (focus)="$any($event.target).select()" />
                <p class="text-xs text-neutral-500 mt-1">
                  Péguela en la consola de Twilio.
                </p>
              </div>
              <label class="flex items-start gap-3 cursor-pointer">
                <input type="checkbox" class="mt-1" [(ngModel)]="modelo.validar_firma_webhook" />
                <span>
                  <span class="font-medium text-neutral-800">Validar la firma de los avisos</span>
                  <span class="block text-sm text-neutral-500">
                    Acepta solo los avisos firmados por Twilio con el Auth Token.
                  </span>
                </span>
              </label>
              }
              @if (modelo.proveedor === 'meta') {
              <div>
                <label class="form-label" for="wc-url-meta">URL de devolución de llamada</label>
                <input id="wc-url-meta" type="text" class="form-input" [value]="guardada()?.url_webhook || ''" readonly
                       placeholder="Guarde la configuración para obtenerla"
                       (focus)="$any($event.target).select()" />
                <p class="text-xs text-neutral-500 mt-1">
                  Péguela en Meta (WhatsApp → Configuración → Webhook) y suscriba el campo <code>messages</code>.
                </p>
              </div>
              <div>
                <label class="form-label" for="wc-verify">
                  Token de verificación
                  @if (guardada()?.tiene_verify_token) {
                    <span class="ml-1 text-xs font-normal text-accent-600">(hay uno guardado)</span>
                  }
                </label>
                <input id="wc-verify" type="password" class="form-input" [(ngModel)]="modelo.meta_verify_token"
                       [placeholder]="guardada()?.tiene_verify_token ? 'Dejar vacío para no cambiarlo' : 'El mismo texto que escribirá en Meta'"
                       autocomplete="new-password" />
                <p class="text-xs text-neutral-500 mt-1">
                  Guarde antes de pulsar «Verificar y guardar» en Meta: en ese momento se compara este texto.
                </p>
              </div>
              <div>
                <label class="form-label" for="wc-app">
                  App Secret
                  @if (guardada()?.tiene_app_secret) {
                    <span class="ml-1 text-xs font-normal text-accent-600">(hay uno guardado)</span>
                  }
                </label>
                <input id="wc-app" type="password" class="form-input" [(ngModel)]="modelo.meta_app_secret"
                       [placeholder]="guardada()?.tiene_app_secret ? 'Dejar vacío para no cambiarlo' : 'Opcional, pero recomendado'"
                       autocomplete="new-password" />
              </div>
              <label class="flex items-start gap-3 cursor-pointer">
                <input type="checkbox" class="mt-1" [(ngModel)]="modelo.validar_firma_webhook" />
                <span>
                  <span class="font-medium text-neutral-800">Validar la firma de los avisos</span>
                  <span class="block text-sm text-neutral-500">
                    Acepta solo los avisos firmados por Meta. Necesita el App Secret.
                  </span>
                </span>
              </label>
              }
            </div>

            @if (mensaje(); as m) {
              <div [class]="m.exito ? 'alert-success' : 'alert-danger'" role="status">{{ m.mensaje }}</div>
            }

            <div class="flex flex-wrap justify-end gap-3 pt-2">
              <button type="button" (click)="probar()" class="btn-secondary" [disabled]="!!ocupado()">
                {{ ocupado() === 'prueba' ? 'Probando...' : 'Probar conexión' }}
              </button>
              <button type="button" (click)="guardar()" class="btn-primary" [disabled]="!!ocupado()">
                {{ ocupado() === 'guardar' ? 'Guardando...' : 'Guardar' }}
              </button>
            </div>
          </div>
        </div>
      }
    </div>
  `,
})
export class WhatsappConfigComponent implements OnInit {
  private service = inject(ConfiguracionWhatsappService);
  private notification = inject(NotificationService);

  modelo = this.aModelo(null);
  /** Lo que hay en el servidor. */
  guardada = signal<ConfiguracionWhatsapp | null>(null);
  private original = '';

  cargando = signal(true);
  errorCarga = signal('');
  ocupado = signal<'guardar' | 'prueba' | 'webhook' | null>(null);
  mensaje = signal<OperacionResponse | null>(null);

  ngOnInit(): void {
    this.service.get().subscribe({
      next: (config) => {
        this.recibir(config);
        this.cargando.set(false);
      },
      error: (err) => {
        this.errorCarga.set(err.error?.detail || 'No se pudo cargar la configuración');
        this.cargando.set(false);
      },
    });
  }

  guardar(): void {
    this.ocupado.set('guardar');
    this.mensaje.set(null);
    this.service.save(this.modelo).subscribe({
      next: (config) => {
        this.recibir(config);
        this.ocupado.set(null);
        this.notification.success('Configuración guardada');
      },
      error: (err) => {
        const detalle = err.error?.detail;
        this.fallo(
          Array.isArray(detalle) ? 'Revise los datos: hay un campo con un formato inválido' : detalle,
          'No se pudo guardar la configuración'
        );
      },
    });
  }

  probar(): void {
    this.conLoGuardado('prueba', () => this.service.probarConexion());
  }

  configurarWebhook(): void {
    this.conLoGuardado('webhook', () => this.service.configurarWebhook());
  }

  private conLoGuardado(que: 'prueba' | 'webhook', pedir: () => Observable<OperacionResponse>): void {
    if (JSON.stringify(this.modelo) !== this.original) {
      this.mensaje.set({ exito: false, mensaje: 'Guarde los cambios antes de continuar' });
      return;
    }
    this.ocupado.set(que);
    this.mensaje.set(null);
    pedir().subscribe({
      next: (res) => {
        this.ocupado.set(null);
        this.mensaje.set(res);
      },
      error: (err) => this.fallo(err.error?.detail, 'No se pudo completar la operación'),
    });
  }

  private fallo(detalle: string | undefined, porDefecto: string): void {
    this.ocupado.set(null);
    this.mensaje.set({ exito: false, mensaje: detalle || porDefecto });
  }

  private recibir(config: ConfiguracionWhatsapp): void {
    this.guardada.set(config);
    this.modelo = this.aModelo(config);
    this.original = JSON.stringify(this.modelo);
  }

  private aModelo(c: ConfiguracionWhatsapp | null): ConfiguracionWhatsappUpdate {
    return {
      activo: c?.activo ?? false,
      proveedor: c?.proveedor ?? 'meta',
      modo_envio: c?.modo_envio ?? 'plantilla',
      meta_token: '',
      meta_verify_token: '',
      meta_app_secret: '',
      twilio_auth_token: '',
      whapi_token: '',
      meta_phone_number_id: c?.meta_phone_number_id ?? '',
      meta_version_api: c?.meta_version_api || 'v21.0',
      twilio_account_sid: c?.twilio_account_sid ?? '',
      twilio_numero_whatsapp: c?.twilio_numero_whatsapp ?? '',
      plantilla_content_sid: c?.plantilla_content_sid ?? '',
      plantilla_nombre: c?.plantilla_nombre ?? '',
      plantilla_idioma: c?.plantilla_idioma ?? 'es',
      plantilla_botones: c?.plantilla_botones ?? '',
      validar_firma_webhook: c?.validar_firma_webhook ?? true,
    };
  }
}
