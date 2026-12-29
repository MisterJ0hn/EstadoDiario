from fastapi import APIRouter

from admin_api.app.endpoints import (
    admin_sistema,
    api_keys,
    auth_admin,
    clientes,
    configuracion_google,
    configuracion_smtp,
    configuracion_transbank,
    configuracion_whatsapp,
    facturacion,
    logs,
    pjud_logs,
    webhook,
    whatsapp_logs,
)

# Mismo prefijo que la API de los estudios a propósito: las rutas no cambiaron
# al separar el servicio, solo el puerto. Así la SPA solo tuvo que mover la URL
# base a http://localhost:8092/api/v1.
api_router = APIRouter(prefix="/api/v1")

api_router.include_router(auth_admin.router)
api_router.include_router(admin_sistema.router)
api_router.include_router(clientes.router)
api_router.include_router(api_keys.router)
api_router.include_router(webhook.router)
api_router.include_router(facturacion.router)
# Después de `clientes`: las dos cuelgan de /admin/clientes y la bitácora
# usa una subruta fija (`/{id}/logs`), así que el orden no las cruza.
api_router.include_router(logs.router)
api_router.include_router(pjud_logs.router)
api_router.include_router(whatsapp_logs.router)
api_router.include_router(configuracion_google.router)
api_router.include_router(configuracion_smtp.router)
api_router.include_router(configuracion_whatsapp.router)
api_router.include_router(configuracion_transbank.router)
