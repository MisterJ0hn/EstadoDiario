import { Component, OnInit, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { ConfiguracionWhatsappService } from '../../services/configuracion-whatsapp.service';
import { NotificationService } from '@core/services/notification.service';
import { ConfiguracionWhatsapp, ConfiguracionWhatsappUpdate } from '@core/models/configuracion-whatsapp.model';

@Component({
  selector: 'app-whatsapp-config',
  standalone: true,
  imports: [CommonModule, FormsModule],
  template: `
    <div class="max-w-3xl mx-auto space-y-6">
      <div>
        <h1 class="text-2xl font-bold text-neutral-800">WhatsApp (Meta)</h1>
        <p class="text-neutral-500 mt-1">
          Envío de recordatorios por la WhatsApp Cloud API de Meta, usando una plantilla ya aprobada.
          El mismo webhook recibe las respuestas de los botones ("Resuelto" o postergar).
        </p>
      </div>

      @if (cargando()) {
        <div class="card"><div class="card-body text-neutral-500">Cargando configuración...</div></div>
      } @else {
        <div class="card">
          <div class="card-body space-y-5">
            <label class="flex items-start gap-3 cursor-pointer">
              <input type="checkbox" class="mt-1" [(ngModel)]="modelo.activo" />
              <span>
                <span class="font-medium text-neutral-800">Activar envío de WhatsApp</span>
                <span class="block text-sm text-neutral-500">
                  Mientras esté desactivado, el job programado no envía nada.
                </span>
              </span>
            </label>

            <hr class="border-neutral-200" />

            <div>
              <label class="form-label" for="proveedor">Proveedor de WhatsApp</label>
              <select id="proveedor" class="form-input" [(ngModel)]="modelo.proveedor">
                <option value="meta">Meta (WhatsApp Cloud API)</option>
                <option value="twilio">Twilio</option>
              </select>
              <p class="text-xs text-neutral-400 mt-1">
                Se pueden dejar ambos configurados y alternar con este selector.
              </p>
            </div>

            @if (modelo.proveedor === 'twilio') {
            <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label class="form-label">Account SID <span class="text-danger-600">*</span></label>
                <input type="text" class="form-input" [(ngModel)]="modelo.twilio_account_sid"
                       placeholder="AC..." autocomplete="off" />
              </div>
              <div>
                <label class="form-label">
                  Auth Token <span class="text-danger-600">*</span>
                  @if (tieneTwilioToken()) {
                    <span class="text-xs font-normal text-accent-600">(hay uno guardado)</span>
                  }
                </label>
                <input type="password" class="form-input" [(ngModel)]="modelo.twilio_auth_token"
                       [placeholder]="tieneTwilioToken() ? 'Dejar vacío para no cambiarlo' : 'Auth Token de la cuenta'"
                       autocomplete="new-password" />
              </div>
              <div>
                <label class="form-label">Número de WhatsApp emisor <span class="text-danger-600">*</span></label>
                <input type="text" class="form-input" [(ngModel)]="modelo.twilio_numero_whatsapp"
                       placeholder="+14155238886" autocomplete="off" />
                <p class="text-xs text-neutral-400 mt-1">
                  Con o sin el prefijo <code>whatsapp:</code>. En el sandbox de Twilio, el número del sandbox.
                </p>
              </div>
              @if (modelo.modo_envio !== 'texto') {
              <div>
                <label class="form-label">Content SID de la plantilla <span class="text-danger-600">*</span></label>
                <input type="text" class="form-input" [(ngModel)]="modelo.plantilla_content_sid"
                       placeholder="HX..." autocomplete="off" />
              </div>
              }
            </div>
            <div class="rounded-lg bg-neutral-50 border border-neutral-200 p-4 space-y-3">
              <p class="text-sm font-medium text-neutral-800">Webhook en la consola de Twilio</p>
              <div>
                <label class="form-label">URL para «When a message comes in»</label>
                <input type="text" class="form-input" [value]="urlWebhookTwilio()" readonly />
                <p class="text-xs text-neutral-400 mt-1">
                  Es independiente del webhook de Meta. Recibe las respuestas de los botones
                  («Resuelto» / postergar) de las plantillas de Twilio.
                </p>
              </div>
              <label class="flex items-start gap-3 cursor-pointer">
                <input type="checkbox" class="mt-1" [(ngModel)]="modelo.validar_firma_webhook" />
                <span>
                  <span class="font-medium text-neutral-800">Validar la firma de los callbacks</span>
                  <span class="block text-sm text-neutral-500">
                    Solo se aceptan los requests firmados por Twilio (<code>X-Twilio-Signature</code>,
                    calculada con el Auth Token). Si la firma falla detrás de un proxy, revise que
                    <code>PUBLIC_BASE_URL</code> sea la URL que Twilio tiene configurada.
                  </span>
                </span>
              </label>
            </div>
            }

            @if (modelo.proveedor === 'meta') {
            <div>
              <label class="form-label">
                Token de acceso <span class="text-danger-600">*</span>
                @if (tieneToken()) {
                  <span class="text-xs font-normal text-accent-600">(hay uno guardado)</span>
                }
              </label>
              <input type="password" class="form-input" [(ngModel)]="modelo.meta_token"
                     [placeholder]="tieneToken() ? 'Dejar vacío para no cambiarlo' : 'Token permanente de usuario del sistema'"
                     autocomplete="new-password" />
            </div>

            <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label class="form-label">Phone Number ID <span class="text-danger-600">*</span></label>
                <input type="text" class="form-input" [(ngModel)]="modelo.meta_phone_number_id"
                       placeholder="123456789012345" autocomplete="off" />
                <p class="text-xs text-neutral-400 mt-1">
                  El identificador del número en Meta, no el número de teléfono.
                </p>
              </div>
              <div>
                <label class="form-label">Versión de la API</label>
                <input type="text" class="form-input" [(ngModel)]="modelo.meta_version_api"
                       placeholder="v21.0" autocomplete="off" />
              </div>
            </div>
            }

            <hr class="border-neutral-200" />

            <div>
              <label class="form-label" for="modo-envio">Modo de envío</label>
              <select id="modo-envio" class="form-input" [(ngModel)]="modelo.modo_envio">
                <option value="plantilla">Plantilla aprobada (con botones)</option>
                <option value="texto">Solo texto</option>
              </select>
              @if (modelo.modo_envio === 'texto') {
                <div class="alert-warning mt-2 text-sm">
                  Use «Solo texto» mientras las plantillas no estén habilitadas. WhatsApp solo entrega
                  texto libre a quien escribió a este número en las últimas 24 horas (en el sandbox de Twilio, a quien se unió con el código); a los demás
                  el envío se rechaza y queda el error en el recordatorio. Este modo no lleva
                  botones, así que no se puede responder «Resuelto» ni postergar desde WhatsApp.
                </div>
              }
            </div>

            @if (modelo.proveedor === 'meta' && modelo.modo_envio !== 'texto') {
            <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label class="form-label">Nombre de la plantilla aprobada <span class="text-danger-600">*</span></label>
                <input type="text" class="form-input" [(ngModel)]="modelo.plantilla_nombre"
                       placeholder="recordatorio_estado_diario" autocomplete="off" />
              </div>
              <div>
                <label class="form-label">Idioma de la plantilla</label>
                <input type="text" class="form-input" [(ngModel)]="modelo.plantilla_idioma"
                       placeholder="es" autocomplete="off" />
              </div>
            </div>
            <p class="text-xs text-neutral-400 -mt-3">
              La plantilla de Meta lleva 2 variables en el cuerpo: <code>{{ '{{1}}' }}</code> rol
              y <code>{{ '{{2}}' }}</code> detalle. La de Twilio recibe además
              <code>{{ '{{3}}' }}</code>, el id del movimiento.
            </p>

            <div>
              <label class="form-label">Payload de los botones (opcional)</label>
              <input type="text" class="form-input" [(ngModel)]="modelo.plantilla_botones"
                     placeholder="0,60,1440" autocomplete="off" />
              <p class="text-xs text-neutral-400 mt-1">
                El botón que se llame «Resuelto» marca el movimiento como leído; cualquier otro posterga
                lo que diga su texto («Recordar en 5 min»). Déjelo vacío si los textos ya indican la
                duración. Si no, un número de minutos por botón, en el orden de la plantilla y separados
                por coma (60 = una hora, 1440 = un día).
              </p>
            </div>
            }

            @if (modelo.proveedor === 'meta') {
            <hr class="border-neutral-200" />

            <div class="rounded-lg bg-neutral-50 border border-neutral-200 p-4 space-y-3">
              <p class="text-sm font-medium text-neutral-800">Webhook en el panel de Meta</p>
              <div>
                <label class="form-label">URL de devolución de llamada</label>
                <input type="text" class="form-input" [value]="urlWebhook()" readonly />
              </div>
              <div>
                <label class="form-label">
                  Token de verificación
                  @if (tieneVerifyToken()) {
                    <span class="text-xs font-normal text-accent-600">(hay uno guardado)</span>
                  }
                </label>
                <input type="password" class="form-input" [(ngModel)]="modelo.meta_verify_token"
                       [placeholder]="tieneVerifyToken() ? 'Dejar vacío para no cambiarlo' : 'El mismo texto que escribirá en Meta'"
                       autocomplete="new-password" />
                <p class="text-xs text-neutral-400 mt-1">
                  Guarde este formulario ANTES de pulsar «Verificar y guardar» en Meta: Meta consulta la URL
                  en ese momento y compara este token. Suscriba el campo <code>messages</code>.
                </p>
              </div>
              <div>
                <label class="form-label">
                  App Secret
                  @if (tieneAppSecret()) {
                    <span class="text-xs font-normal text-accent-600">(hay uno guardado)</span>
                  }
                </label>
                <input type="password" class="form-input" [(ngModel)]="modelo.meta_app_secret"
                       [placeholder]="tieneAppSecret() ? 'Dejar vacío para no cambiarlo' : 'Opcional, pero recomendado'"
                       autocomplete="new-password" />
              </div>
              <label class="flex items-start gap-3 cursor-pointer">
                <input type="checkbox" class="mt-1" [(ngModel)]="modelo.validar_firma_webhook" />
                <span>
                  <span class="font-medium text-neutral-800">Validar la firma de los callbacks</span>
                  <span class="block text-sm text-neutral-500">
                    El webhook es público. Con esto activo y el App Secret guardado, solo se aceptan los
                    requests firmados por Meta (<code>X-Hub-Signature-256</code>). Sin App Secret no se puede
                    validar y los callbacks se aceptan sin firma.
                  </span>
                </span>
              </label>
            </div>
            }

            @if (mensaje()) {
              <div [class]="mensajeEsError() ? 'alert-danger' : 'alert-info'">{{ mensaje() }}</div>
            }

            <div class="flex flex-wrap justify-end gap-3 pt-2">
              <button (click)="probar()" class="btn-secondary" [disabled]="ocupado()">
                {{ probando() ? 'Probando...' : 'Probar conexión' }}
              </button>
              <button (click)="guardar()" class="btn-primary" [disabled]="ocupado()">
                {{ guardando() ? 'Guardando...' : 'Guardar' }}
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

  modelo: ConfiguracionWhatsappUpdate = {
    activo: false,
    meta_token: '',
    meta_verify_token: '',
    meta_app_secret: '',
    meta_phone_number_id: '',
    meta_version_api: 'v21.0',
    modo_envio: 'plantilla',
    proveedor: 'meta',
    twilio_account_sid: '',
    twilio_auth_token: '',
    twilio_numero_whatsapp: '',
    plantilla_content_sid: '',
    plantilla_nombre: '',
    plantilla_idioma: 'es',
    plantilla_botones: '',
    validar_firma_webhook: true,
  };

  cargando = signal(true);
  guardando = signal(false);
  probando = signal(false);
  tieneToken = signal(false);
  tieneVerifyToken = signal(false);
  tieneAppSecret = signal(false);
  tieneTwilioToken = signal(false);
  urlWebhook = signal('');
  urlWebhookTwilio = signal('');
  mensaje = signal('');
  mensajeEsError = signal(false);

  ocupado = signal(false);

  ngOnInit(): void {
    this.service.get().subscribe({
      next: (config) => {
        this.aplicar(config);
        this.modelo = {
          activo: config.activo,
          meta_token: '',
          meta_verify_token: '',
          meta_app_secret: '',
          meta_phone_number_id: config.meta_phone_number_id ?? '',
          meta_version_api: config.meta_version_api ?? 'v21.0',
          modo_envio: config.modo_envio ?? 'plantilla',
          proveedor: config.proveedor ?? 'meta',
          twilio_account_sid: config.twilio_account_sid ?? '',
          twilio_auth_token: '',
          twilio_numero_whatsapp: config.twilio_numero_whatsapp ?? '',
          plantilla_content_sid: config.plantilla_content_sid ?? '',
          plantilla_nombre: config.plantilla_nombre ?? '',
          plantilla_idioma: config.plantilla_idioma ?? 'es',
          plantilla_botones: config.plantilla_botones ?? '',
          validar_firma_webhook: config.validar_firma_webhook,
        };
        this.cargando.set(false);
      },
      error: () => {
        this.cargando.set(false);
        this.notification.error('No se pudo cargar la configuración');
      },
    });
  }

  /** Qué secretos hay guardados y la URL del webhook, que vienen del servidor. */
  private aplicar(config: ConfiguracionWhatsapp): void {
    this.tieneToken.set(config.tiene_token);
    this.tieneVerifyToken.set(config.tiene_verify_token);
    this.tieneAppSecret.set(config.tiene_app_secret);
    this.tieneTwilioToken.set(config.tiene_twilio_token);
    this.urlWebhook.set(config.url_webhook);
    this.urlWebhookTwilio.set(config.url_webhook_twilio);
  }

  private payload(): ConfiguracionWhatsappUpdate {
    return {
      ...this.modelo,
      meta_token: this.modelo.meta_token || null,
      meta_verify_token: this.modelo.meta_verify_token || null,
      meta_app_secret: this.modelo.meta_app_secret || null,
      twilio_auth_token: this.modelo.twilio_auth_token || null,
    };
  }

  private validar(): string | null {
    if (this.modelo.activo) {
      if (this.modelo.proveedor === 'twilio') {
        if (!this.modelo.twilio_account_sid) return 'Indique el Account SID de Twilio';
        if (!this.modelo.twilio_auth_token && !this.tieneTwilioToken()) return 'Indique el Auth Token de Twilio';
        if (!this.modelo.twilio_numero_whatsapp) return 'Indique el número de WhatsApp emisor de Twilio';
        if (this.modelo.modo_envio === 'plantilla' && !this.modelo.plantilla_content_sid) {
          return 'Indique el Content SID de la plantilla para activar el envío';
        }
      } else {
        if (!this.modelo.meta_token && !this.tieneToken()) return 'Indique el token de acceso de Meta';
        if (!this.modelo.meta_phone_number_id) return 'Indique el Phone Number ID';
        if (this.modelo.modo_envio === 'plantilla' && !this.modelo.plantilla_nombre) {
          return 'Indique el nombre de la plantilla para activar el envío';
        }
      }
    }
    const botones = (this.modelo.plantilla_botones ?? '').trim();
    if (botones && !/^\d+(\s*,\s*\d+)*$/.test(botones)) {
      return 'Los botones van como números separados por coma, por ejemplo 0,60,1440';
    }
    return null;
  }

  guardar(): void {
    const error = this.validar();
    if (error) {
      this.mensaje.set(error);
      this.mensajeEsError.set(true);
      return;
    }

    this.mensaje.set('');
    this.guardando.set(true);
    this.ocupado.set(true);

    this.service.save(this.payload()).subscribe({
      next: (config) => {
        this.guardando.set(false);
        this.ocupado.set(false);
        this.aplicar(config);
        this.modelo.meta_token = '';
        this.modelo.meta_verify_token = '';
        this.modelo.meta_app_secret = '';
        this.modelo.twilio_auth_token = '';
        this.notification.success('Configuración guardada');
      },
      error: (err) => {
        this.guardando.set(false);
        this.ocupado.set(false);
        this.mensaje.set(err.error?.detail || 'No se pudo guardar la configuración');
        this.mensajeEsError.set(true);
      },
    });
  }

  probar(): void {
    this.mensaje.set('');
    this.probando.set(true);
    this.ocupado.set(true);

    this.service.probarConexion().subscribe({
      next: (res) => {
        this.probando.set(false);
        this.ocupado.set(false);
        this.mensaje.set(res.mensaje);
        this.mensajeEsError.set(!res.exito);
      },
      error: (err) => {
        this.probando.set(false);
        this.ocupado.set(false);
        this.mensaje.set(err.error?.detail || 'No se pudo probar la conexión');
        this.mensajeEsError.set(true);
      },
    });
  }
}
