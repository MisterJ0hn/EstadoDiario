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

/** Campos de la respuesta de `Detalle PJUD` que describen cómo va (o cómo
 *  terminó) la sincronización, y no los datos de la causa. */
const CAMPOS_DE_ESTADO = ['estado', 'mensaje', 'detalle_estado', 'ultimo_error', 'diagnostico'] as const;

/**
 * Que el aviso de sincronización (o su fallo, en rojo) no quite de la pantalla
 * los datos que ya estaban a la vista.
 *
 * Mientras un job sincroniza, el backend responde casi todos los polls desde su
 * propia base, **sin `causa`** (solo consulta a api-pjud de vez en cuando); y
 * cuando el job termina en error puede no lograr traerla. Si el modal
 * reemplazara `datos` sin más, lo que se estaba leyendo desaparecería. Acá se
 * conserva la respuesta anterior y solo se le pone encima el estado nuevo.
 *
 * Con `estado` `'sincronizando'` y `causa` ya a la vista, esta NO se reemplaza
 * aunque la respuesta nueva traiga una (el backend puede devolver lecturas
 * parciales o más delgadas mientras el job corre): la pantalla no se refresca
 * hasta que la sincronización termine (`listo`/`error`). Con `'error'` solo se
 * conserva si la respuesta nueva no trae `causa`. En cualquier otro caso
 * devuelve `nueva` tal cual. `previa` tiene que ser de la misma causa (cada modal limpia
 * `datos` al cambiar de causa).
 */
export function conservarDatosEnError<T extends { estado: string; causa?: unknown }>(
  nueva: T,
  previa: T | null,
): T {
  const sincronizando = nueva.estado === 'sincronizando';
  // Una respuesta sin `causa` nunca borra lo que ya se está leyendo (salvo que
  // falten credenciales, donde no hay nada que conservar y se avisa aparte).
  const conservable = nueva.estado !== 'sin_credenciales';
  if (!conservable || !previa?.causa) return nueva;
  if (nueva.causa && !sincronizando) return nueva;
  const salida: Record<string, unknown> = { ...previa };
  const origen = nueva as Record<string, unknown>;
  for (const campo of CAMPOS_DE_ESTADO) {
    if (!(campo in origen)) continue;
    // Mientras sincroniza, el avance ("Obteniendo exhortos...") solo viene en
    // las lecturas que consultan a api-pjud; en las demás llega null. Si se
    // pisara, el aviso de progreso aparecería y desaparecería en cada poll y
    // movería todo lo de abajo.
    if (sincronizando && campo === 'detalle_estado' && origen[campo] == null) continue;
    salida[campo] = origen[campo];
  }
  return salida as T;
}
