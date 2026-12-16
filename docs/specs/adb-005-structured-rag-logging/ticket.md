---
id: adb-005
titulo: Logging estructurado del camino RAG
tipo: historia de usuario
prioridad: alta
tamaño: S
estimado: ~1.5 h
estado: abierto
componente: app/api/routes/chat.py, app/core/ (configuración de logging)
proyecto: Ask Dimitri Bot
creado: 2026-12-11
relacionados: adb-003 (primer uso de logging), adb-004, adb-010
---

# adb-005 · Logging estructurado del camino RAG

| Campo | Valor |
|---|---|
| **Prioridad** | 🟠 Alta |
| **Tamaño** | S (~1.5 h) |
| **Estado** | 🆕 Abierto |
| **Componente** | `app/api/routes/chat.py`, `app/core/` |
| **Origen** | Ítem **C4** de [[Estado actual - Pasos a seguir]] y hallazgo **M7** de [[Análisis de calidad]] |
| **Bloquea** | AWS-9 (calibrar `SIMILARITY_THRESHOLD` en producción) |

---

## Historia de usuario

**Como** responsable de calibrar el bot en producción,
**quiero** un registro por request de qué guard actuó y con qué scores,
**para que** pueda ajustar `SIMILARITY_THRESHOLD` desde CloudWatch Logs Insights sin activar `INCLUDE_DEBUG_CONTEXT` (que expone chunks crudos).

## Contexto

- El único logging del repo hoy está en `ingestion/ingest.py` y el `logger.warning` de `classify_scope` ([[adb-003]]). El camino de `/chat` no deja rastro.
- En producción `INCLUDE_DEBUG_CONTEXT=false`, así que los scores no se ven en ningún lado.
- **Restricción heredada de [[adb-003]]:** los logs **nunca incluyen el texto de la pregunta** hasta que exista una política de PII (decisión D1).
- `classify_scope` devuelve un `bool`; el veredicto crudo ya se loguea cuando es inesperado. Aquí solo se registra el resultado booleano.

## Qué hay que hacer

1. **Un registro por request** al terminar `/chat`, en una sola línea JSON en stdout (formato que CloudWatch indexa), con: `request_id`, `language`, `in_scope`, `best_score` (si hubo retrieval), `chunks_retrieved`, `chunks_over_threshold`, `answered_by` (`scope_guard` | `threshold_guard` | `generation`) y `latency_ms` por llamada (clasificador, embedding+retrieval, generación) más total.
2. **`request_id`:** el de la invocación de Lambda cuando exista (contexto de Mangum); un UUID en local. Todos los logs de ese request lo comparten, incluidos los de `classify_scope`.
3. **Configuración de logging** centralizada (formato JSON y nivel por variable de entorno, p. ej. `LOG_LEVEL`), respetando que en Lambda el runtime ya instala un handler en el logger raíz.
4. Medir latencias **sin cambiar los Protocol** de los providers: el cronometraje vive en la ruta/servicios.

## Criterios de aceptación

- [ ] Cada request a `/chat` emite exactamente un registro de resumen con los campos de arriba, en JSON válido.
- [ ] Los tres valores de `answered_by` están cubiertos por un test cada uno; en `scope_guard` no hay `best_score` ni `chunks_*`.
- [ ] Ningún log del camino de `/chat` contiene el texto de la pregunta ni el contenido de los chunks.
- [ ] Los logs de un mismo request comparten `request_id`; dos requests distintos tienen ids distintos.
- [ ] `INCLUDE_DEBUG_CONTEXT=false` no afecta el contenido del registro.
- [ ] El comportamiento y la forma de la respuesta HTTP no cambian.
- [ ] Suite completa verde.

## Fuera de alcance

- Métricas de CloudWatch, alarmas, dashboards o X-Ray.
- Loguear errores de proveedores (lo hace [[adb-004]] con `logger.exception`).
- Loguear la pregunta o los chunks (bloqueado por la política de PII, D1).
- Registrar el caso `rate_limit` de [[adb-010]]: si este ticket ya está en `main` cuando [[adb-010]] se implemente, ese ticket añade el valor al campo; si no, queda como seguimiento.

## Coordinación

Toca el flujo de `chat.py` (con [[adb-004]] y [[adb-010]]). Mergear después de [[adb-004]] o rebasar.

---

Contexto completo en [[Roadmap - Tickets para alcanzar el MVP]].
