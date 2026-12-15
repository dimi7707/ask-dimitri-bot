---
id: adb-004
titulo: Errores de proveedores controlados en /chat (handler global + 429/503)
tipo: historia de usuario
prioridad: alta
tamaño: M
estimado: ~2.5 h
estado: abierto
componente: app/main.py, app/api/, app/integrations/ (errores de dominio + los 3 providers que hablan con servicios externos)
proyecto: Ask Dimitri Bot
creado: 2026-12-11
relacionados: adb-002 (cerró la parte de timeouts de C2), adb-005, adb-006, adb-010
---

# adb-004 · Errores de proveedores controlados en /chat (handler global + 429/503)

| Campo | Valor |
|---|---|
| **Prioridad** | 🟠 Alta |
| **Tamaño** | M (~2.5 h) |
| **Estado** | 🆕 Abierto |
| **Componente** | `app/main.py`, `app/api/`, `app/integrations/` |
| **Origen** | Ítem **C2** (parte pendiente) de [[Estado actual - Pasos a seguir]] y hallazgo **A1** de [[Análisis de calidad]] |
| **Bloquea** | Despliegue público (AWS-7) |

---

## Historia de usuario

**Como** visitante de la página pública,
**quiero** recibir una respuesta de error corta y clara cuando Bedrock o la base fallan,
**para que** no vea un stack trace, y **como** operador, **quiero** que el detalle del fallo quede en el log y no en la respuesta.

## Contexto

Verificado contra el código (`main`, 2026-12-11):

- `app/main.py` no registra ningún `exception_handler`; `app/api/routes/chat.py` no tiene `try/except`. Cualquier `ThrottlingException`, `AccessDeniedException`, timeout o caída de Aurora sale como `500` con traza.
- Los timeouts/retries de los clientes Bedrock **ya están** ([[adb-002]]). Este ticket cubre solo lo que falta de C2.
- **Restricción de arquitectura:** `tests/architecture/` prohíbe importar `boto3`/`botocore`/`langchain`/`llama_index` fuera de los archivos `*_provider.py`. SQLAlchemy no está en esa lista, pero la regla de fondo es la misma: la API no debe conocer excepciones de SDK. Por eso **el handler no puede capturar `ClientError` directamente**: los providers deben traducirlas a errores de dominio y el handler mapea esos.

## Qué hay que hacer

1. **Errores de dominio** en un módulo nuevo sin SDKs (p. ej. `app/integrations/errors.py`): al menos `ProviderThrottledError` y `ProviderUnavailableError`.
2. **Traducción en los providers** que llaman a servicios externos en el camino de `/chat`: `embeddings/bedrock_provider.py`, `generation/bedrock_provider.py` y `vector_store/pgvector_provider.py` (solo los métodos del camino de lectura de `/chat`). `ThrottlingException` → throttled; el resto de `ClientError`, timeouts, errores de conexión y `OperationalError` de la base → unavailable. Se conserva la causa original (`raise ... from exc`).
3. **Handlers en `app/main.py`** (o módulo `app/api/errors.py` registrado desde ahí):
   - `ProviderThrottledError` → `429`.
   - `ProviderUnavailableError` → `503`.
   - Cualquier otra `Exception` no controlada → `500` genérico.
   - Cuerpo genérico en los tres casos (sin mensaje del SDK, sin traza, sin texto de la pregunta); el detalle va a `logger.exception`.
4. Mensajes del cuerpo en español/inglés según el idioma de la pregunta **no** son necesarios: un `detail` corto y estable alcanza (el frontend decidirá cómo mostrarlo).

## Criterios de aceptación

- [ ] Un `ThrottlingException` simulado en generación, embeddings y vector store produce `429` con cuerpo genérico.
- [ ] Un `ClientError` no-throttling, un timeout y un `OperationalError` de la base producen `503` con cuerpo genérico.
- [ ] Una excepción inesperada produce `500` con cuerpo genérico; el detalle y la traza quedan en el log.
- [ ] Ningún cuerpo de error contiene texto del SDK, nombres de modelo/ARN, cadena de conexión ni la pregunta del usuario.
- [ ] La causa original se conserva en la excepción de dominio y se loguea.
- [ ] `tests/architecture/` sigue verde: ningún módulo fuera de `*_provider.py` importa un SDK.
- [ ] Una petición exitosa se comporta exactamente igual que hoy.
- [ ] Tests nuevos fallan contra el código previo; suite completa verde.

## Fuera de alcance

- Logging estructurado del camino RAG (request_id, scores, latencias) → [[adb-005]].
- La respuesta cuando se agota el límite diario de preguntas → [[adb-010]] (no es un error de proveedor).
- Reintentos o circuit breakers adicionales (los retries acotados ya existen por [[adb-002]]).
- Errores del script de ingesta (`ingestion/`).
- CORS: las respuestas de error deben llevar las cabeceras CORS; eso lo garantiza el middleware de [[adb-006]], no este ticket.

## Coordinación

Toca `app/main.py` (con [[adb-006]] y [[adb-011]]) y el flujo de `chat.py` (con [[adb-005]], [[adb-010]]): conviene que un mismo agente los lleve en serie o mergear en ese orden.

---

Contexto completo en [[Roadmap - Tickets para alcanzar el MVP]].
