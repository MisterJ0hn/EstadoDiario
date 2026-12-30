import { Component, OnInit, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';

import { EstadoWhatsapp } from '@core/models/configuracion-whatsapp.model';
import { WhatsappChatComponent } from '@shared/components/whatsapp-chat/whatsapp-chat.component';
import { GraficoComponent } from '../dashboard/components/grafico/grafico.component';
import { ConfiguracionWhatsappService } from './configuracion-whatsapp.service';
import { WhatsappService } from './whatsapp.service';

/** Los recordatorios que el estudio envió por WhatsApp y lo que le contestaron. */
@Component({
  selector: 'app-whatsapp',
  standalone: true,
  imports: [WhatsappChatComponent, GraficoComponent, RouterLink],
  template: `
    @if (estado(); as e) {
      @if (!e.disponible) {
        <div class="alert-warning mb-4 flex-wrap" role="status">
          <span class="flex-1">
            <strong>{{ e.motivo }}.</strong> Los recordatorios no se están enviando por WhatsApp.
            @if (!e.puede_configurar) { Pida a quien administra el WhatsApp del estudio que lo configure. }
          </span>
          @if (e.puede_configurar) {
            <a routerLink="/whatsapp/configuracion" class="btn-primary btn-sm shrink-0">Configurar</a>
          }
        </div>
      } @else if (e.puede_configurar) {
        <div class="mb-2 text-right">
          <a routerLink="/whatsapp/configuracion" class="text-sm text-primary-600 hover:underline">
            Configuración de WhatsApp
          </a>
        </div>
      }
    }
    <app-whatsapp-chat [fuente]="servicio">
      <ng-template #grafico let-opciones>
        <app-grafico [opciones]="opciones" [alto]="190" />
      </ng-template>
    </app-whatsapp-chat>
  `,
})
export class WhatsappComponent implements OnInit {
  servicio = inject(WhatsappService);
  private configuracion = inject(ConfiguracionWhatsappService);

  estado = signal<EstadoWhatsapp | null>(null);

  ngOnInit(): void {
    // Si falla no se avisa nada: los mensajes se ven igual.
    this.configuracion.estado().subscribe({ next: (e) => this.estado.set(e), error: () => undefined });
  }
}
