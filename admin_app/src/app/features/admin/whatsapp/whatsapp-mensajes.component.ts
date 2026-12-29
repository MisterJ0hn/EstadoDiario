import { Component, OnInit, inject, signal } from '@angular/core';
import { ActivatedRoute } from '@angular/router';

import { Cliente } from '@core/models/admin.model';
import { NotificationService } from '@core/services/notification.service';
import { WhatsappChatComponent } from '@shared/components/whatsapp-chat/whatsapp-chat.component';
import { GraficoComponent } from '@shared/grafico/grafico.component';
import { AdminClienteService } from '../services/admin-cliente.service';
import { AdminWhatsappService } from './admin-whatsapp.service';

/**
 * Los mensajes de WhatsApp de todos los estudios. Es la misma pantalla que ve cada
 * uno, más el filtro por cliente y los mensajes que no se pudieron atribuir a
 * ninguno. `?cliente=12` la abre acotada a un estudio, desde su ficha.
 */
@Component({
  selector: 'app-whatsapp-mensajes',
  standalone: true,
  imports: [WhatsappChatComponent, GraficoComponent],
  template: `
    <app-whatsapp-chat [fuente]="servicio" [clientes]="clientes()" [clienteInicial]="clienteInicial">
      <ng-template #grafico let-opciones>
        <app-grafico [opciones]="opciones" [alto]="190" />
      </ng-template>
    </app-whatsapp-chat>
  `,
})
export class WhatsappMensajesComponent implements OnInit {
  servicio = inject(AdminWhatsappService);
  private clienteService = inject(AdminClienteService);
  private notification = inject(NotificationService);

  clientes = signal<Cliente[]>([]);
  clienteInicial = Number(inject(ActivatedRoute).snapshot.queryParamMap.get('cliente')) || null;

  ngOnInit(): void {
    this.clienteService.list(1, 200).subscribe({
      next: (r) => this.clientes.set(r.clientes),
      error: () => this.notification.error('No se pudo cargar la lista de clientes'),
    });
  }
}
