import { Component, inject } from '@angular/core';

import { WhatsappChatComponent } from '@shared/components/whatsapp-chat/whatsapp-chat.component';
import { GraficoComponent } from '../dashboard/components/grafico/grafico.component';
import { WhatsappService } from './whatsapp.service';

/** Los recordatorios que el estudio envió por WhatsApp y lo que le contestaron. */
@Component({
  selector: 'app-whatsapp',
  standalone: true,
  imports: [WhatsappChatComponent, GraficoComponent],
  template: `
    <app-whatsapp-chat [fuente]="servicio">
      <ng-template #grafico let-opciones>
        <app-grafico [opciones]="opciones" [alto]="190" />
      </ng-template>
    </app-whatsapp-chat>
  `,
})
export class WhatsappComponent {
  servicio = inject(WhatsappService);
}
