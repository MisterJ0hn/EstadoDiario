# Guía de integración: consultas con lista de causas (`roles`)

## ¿Qué cambió?

Los listados que aceptan el filtro `roles` ahora también se pueden consultar con **POST**, enviando los filtros en el cuerpo (JSON). Si su cartera es grande (cientos o miles de causas), use estos endpoints. Por GET, `roles` viaja en la URL y con listas largas el servidor responde **`414 Request-URI Too Large`**.

| | GET (existente) | POST `/buscar` (nuevo) |
|---|---|---|
| Dónde van los filtros | Query string | Body JSON |
| Máximo de `roles` | 300 | **10.000** |
| Respuesta | — | **Idéntica** a la del GET |

Los GET siguen funcionando igual. Si su integración usa listas de más de ~50 causas, migre al POST.

## Conexión

- **Base URL:** `https://lexflowapi.temposoft.cl/api/v1`
- **Autenticación:** cabecera `X-API-Key: <su-clave>`
- **Formato:** `Content-Type: application/json`
- Una API key de solo lectura puede usar estos POST: son consultas y no modifican datos.

## Endpoints

| Qué consulta | Antes (GET) | Ahora (POST) |
|---|---|---|
| Movimientos no leídos | `/estado-diario/no-leidos` | `/estado-diario/no-leidos/buscar` |
| Movimientos leídos | `/estado-diario/leidos` | `/estado-diario/leidos/buscar` |
| Movimientos pendientes | `/estado-diario/pendientes` | `/estado-diario/pendientes/buscar` |
| Causas de Corte (estado diario) | `/estado-diario/cortes` | `/estado-diario/cortes/buscar` |
| Cartera de causas | `/causas` | `/causas/buscar` |
| Conteo por materia (causas) | `/causas/resumen` | `/causas/resumen/buscar` |
| Causas de Corte (cartera) | `/causas/cortes` | `/causas/cortes/buscar` |
| Audiencias | `/audiencias` | `/audiencias/buscar` |
| Conteo por materia (audiencias) | `/audiencias/resumen` | `/audiencias/resumen/buscar` |
| Movimientos (reporte) | `/movimientos` | `/movimientos/buscar` |
| Conteo por materia (movimientos) | `/movimientos/resumen` | `/movimientos/resumen/buscar` |

## Cómo migrar

Cada parámetro del query string pasa a ser un campo del body con **el mismo nombre**. Solo cambia `roles`, que ahora puede ser una lista.

**Antes**
```
GET /estado-diario/no-leidos?fecha_desde=2026-12-17&roles=C-13786-2018|8º Juzgado Civil de Santiago,C-1731-2017&page=1&limit=20
```

**Ahora**
```bash
curl -X POST "https://lexflowapi.temposoft.cl/api/v1/estado-diario/no-leidos/buscar" \
  -H "X-API-Key: SU_CLAVE" \
  -H "Content-Type: application/json" \
  -d '{
    "fecha_desde": "2026-12-17",
    "page": 1,
    "limit": 20,
    "roles": [
      "C-13786-2018|8º Juzgado Civil de Santiago",
      "C-1731-2017"
    ]
  }'
```

Los campos que no necesite se omiten. Un body vacío `{}` es válido y devuelve el listado sin filtrar.

## El campo `roles`

Cada elemento es `rol` o `rol|tribunal`:

- **`"C-1234-2020|1° Juzgado Civil de Santiago"`**: calza solo en ese tribunal. Es la forma recomendada, porque un mismo rol (`C-100-2020`) existe en muchos tribunales.
- **`"C-1234-2020"`**: calza en cualquier tribunal.

Reglas:
- La comparación es exacta (no por prefijo): `C-12-2020` no trae `C-123-2020`. No distingue mayúsculas y se ignoran los espacios de borde.
- `º`, `ª` y `°` se tratan como equivalentes en el nombre del tribunal.
- El nombre del tribunal debe escribirse como aparece en el campo `tribunal` de las respuestas.
- Los duplicados se ignoran.
- Una lista vacía o ausente significa **"sin filtro"**, no "ninguna causa".
- También se acepta un solo string separado por comas, como en el GET.

### Endpoints de Corte

En `/cortes/buscar` (estado diario y causas) el formato es distinto:

- **`roles`**: `"rol-era"` o `"rol-era|corte"`, por ejemplo `"1620-2026|C.A. de Santiago"`. Un libro antepuesto (`Civil-1620-2026`) se acepta pero se ignora.
- **`roles_origen`**: causas de primera instancia de las apelaciones, con el formato `"rol|tribunal"`. Se combina con `roles` mediante OR.

## Paginación y respuesta

- `page` y `limit` van en el body. El máximo de `limit` es 200 en causas, y 500 en audiencias, movimientos y cortes de estado diario.
- La respuesta incluye `total`, `page` y `total_pages`; recorra las páginas hasta `total_pages`.
- Los `/resumen/buscar` devuelven los conteos por materia con los mismos filtros.

## Credenciales (opcional)

Los endpoints de estado diario y `/causas/buscar` admiten `?incluir_credenciales=true` como **query param** (no en el body), igual que en el GET, siempre que su key tenga ese permiso.

## Errores frecuentes

| Código | Causa | Solución |
|---|---|---|
| `401` / `403` | API key ausente, inválida o sin permiso | Revise la cabecera `X-API-Key` |
| `422` | Más de 10.000 `roles`, formato de corte inválido o campo con tipo incorrecto | El detalle del error indica el campo; si son demasiadas causas, divida la consulta |
| `414` | Está usando el GET con una lista larga | Pase al endpoint POST |
| `405` | Envió un GET a una ruta `/buscar` | Las rutas `/buscar` son solo POST |

## Recomendaciones

- Use `rol|tribunal` siempre que conozca el tribunal.
- Con carteras muy grandes (miles de causas), la consulta puede tardar más que con listas cortas. Pida páginas de 20 a 50 filas.
- Mantenga su lista de `roles` igual en todas las páginas de una misma búsqueda.
