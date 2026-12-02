/**
 * Traduce `Causa.pjud_estado` (último resultado del log de llamados a
 * api-pjud.codifica.cl, ver `pjud_llamado`) a la variante del botón "Detalle
 * PJUD": mismo icono/color en Mis Causas y en cualquier otra pantalla que lo
 * ofrezca por rol/tribunal (Estado Diario, Movimientos).
 *
 * `nuevo` = nunca se sincronizó, o falta la clave del OJV (`sin_credenciales`)
 * `listo` = el botón queda tal cual siempre (icono normal).
 */
export type PjudBotonVariante = 'nuevo' | 'sincronizando' | 'error' | 'listo';

export function pjudBotonEstado(pjudEstado: string | null | undefined): PjudBotonVariante {
  if (pjudEstado === 'sincronizando') return 'sincronizando';
  if (pjudEstado === 'error') return 'error';
  if (pjudEstado === 'listo') return 'listo';
  return 'nuevo';
}

export function pjudBotonTitulo(variante: PjudBotonVariante): string {
  switch (variante) {
    case 'sincronizando': return 'Sincronizando con el Poder Judicial...';
    case 'error': return 'La sincronización con el Poder Judicial falló';
    case 'listo': return 'Detalle PJUD';
    default: return 'Aún no se ha sincronizado con el Poder Judicial';
  }
}

/** Campos de la respuesta de `Detalle PJUD` que describen cómo terminó la
 *  sincronización (y no los datos de la causa). */
const CAMPOS_DE_ESTADO = ['estado', 'mensaje', 'detalle_estado', 'ultimo_error', 'diagnostico'] as const;

/**
 * Cuando una sincronización falla, el modal tiene que avisarlo en rojo **sin
 * quitar los datos que ya estaban a la vista**.
 *
 * Mientras la causa sincroniza, el modal pinta lo que el PJUD ya tenía. Si el
 * job termina en error y el backend no logra entregar la causa en esa
 * respuesta (`causa` nulo), reemplazar `datos` sin más borra de la pantalla
 * justo lo que se estaba leyendo. Acá se conserva la respuesta anterior y solo
 * se le pone encima el estado del fallo.
 *
 * Solo actúa con `estado: 'error'` y sin `causa` nueva; en cualquier otro caso
 * devuelve `nueva` tal cual. Es seguro llamarlo siempre que `previa` sea de la
 * misma causa (cada modal limpia `datos` al cambiar de causa).
 */
export function conservarDatosEnError<T extends { estado: string; causa?: unknown }>(
  nueva: T,
  previa: T | null,
): T {
  if (nueva.estado !== 'error' || nueva.causa || !previa?.causa) return nueva;
  const salida: Record<string, unknown> = { ...previa };
  const origen = nueva as Record<string, unknown>;
  for (const campo of CAMPOS_DE_ESTADO) {
    if (campo in origen) salida[campo] = origen[campo];
  }
  return salida as T;
}
