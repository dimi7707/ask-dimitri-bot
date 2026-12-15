---
id: adb-006
titulo: CORS configurable y documentación de la API apagada por defecto
tipo: historia de usuario
prioridad: media
tamaño: S
estimado: ~30 min
estado: abierto
componente: app/main.py, app/core/config.py, .env.example
proyecto: Ask Dimitri Bot
creado: 2026-12-11
relacionados: adb-004, adb-011
---

# adb-006 · CORS configurable y documentación de la API apagada por defecto

| Campo | Valor |
|---|---|
| **Prioridad** | 🟡 Media |
| **Tamaño** | S (~30 min) |
| **Estado** | 🆕 Abierto |
| **Componente** | `app/main.py`, `app/core/config.py`, `.env.example` |
| **Origen** | Ítems **C5** de [[Estado actual - Pasos a seguir]]; hallazgos **M5** y **M6** de [[Análisis de calidad]] |

---

## Historia de usuario

**Como** visitante de la página personal (Astro, otro origen),
**quiero** que mi navegador pueda llamar a `POST /chat`,
**para que** el bot funcione desde la página; y **como** operador, **quiero** que `/docs`, `/redoc` y `/openapi.json` no queden públicos en producción.

## Contexto

- `app/main.py` es `FastAPI(title=...)` sin middleware: un navegador en otro origen bloquea toda llamada.
- Con el proxy `ANY /{proxy+}` de API Gateway, `/docs` quedaría expuesto en internet.
- El origen real de la página aún no se conoce: debe ser configuración, no código.
- Localmente la documentación interactiva sí es útil (junto a Postman).

## Qué hay que hacer

1. **Settings nuevos** en `app/core/config.py`: `CORS_ALLOWED_ORIGINS` (lista separada por comas; vacía = sin CORS) y `ENABLE_API_DOCS` (bool, **default `false`**).
2. **`CORSMiddleware`** solo si hay orígenes configurados: métodos `GET`, `POST`, `OPTIONS`; cabecera `Content-Type`; **sin credenciales** (no hay login); nunca `*` implícito.
3. **Docs:** si `ENABLE_API_DOCS` es falso, `docs_url=None`, `redoc_url=None` y `openapi_url=None`.
4. **`.env.example`:** `ENABLE_API_DOCS=true` y el origen local de Astro (`http://localhost:4321`) para desarrollo.
5. Dejar anotado en el README que CORS se resuelve **en la app** (no en API Gateway), para no duplicar la configuración en AWS-7.

## Criterios de aceptación

- [ ] Con `CORS_ALLOWED_ORIGINS` vacío no se añade el middleware y el comportamiento es idéntico al actual.
- [ ] Con un origen configurado, un preflight `OPTIONS /chat` desde ese origen responde con las cabeceras CORS correctas; desde otro origen no.
- [ ] `Access-Control-Allow-Credentials` no se envía.
- [ ] Con `ENABLE_API_DOCS` en su default, `/docs`, `/redoc` y `/openapi.json` responden `404`; con `true`, responden `200`.
- [ ] `.env.example` y README reflejan las dos variables nuevas.
- [ ] Suite completa verde.

## Fuera de alcance

- Configurar CORS en API Gateway.
- Autenticación, API keys o WAF.
- Manejo de errores y sus cabeceras ([[adb-004]]).
- Definir el dominio final de producción (basta con que sea una variable).

## Coordinación

Toca `app/main.py`, igual que [[adb-004]] y [[adb-011]]: un mismo agente o en serie.

---

Contexto completo en [[Roadmap - Tickets para alcanzar el MVP]].
