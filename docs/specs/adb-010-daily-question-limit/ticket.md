---
id: adb-010
titulo: Límite diario de preguntas (guardrail anti-abuso de costo)
tipo: historia de usuario
prioridad: alta
tamaño: L
estimado: ~4 h (spec incluido)
estado: abierto
componente: app/integrations/ (dominio nuevo rate_limit), app/api/routes/chat.py, app/core/config.py, alembic/
proyecto: Ask Dimitri Bot
creado: 2026-12-11
relacionados: adb-003 (tope por pregunta), adb-004, adb-005
---

# adb-010 · Límite diario de preguntas (guardrail anti-abuso de costo)

| Campo | Valor |
|---|---|
| **Prioridad** | 🟠 Alta (control de costo del MVP) |
| **Tamaño** | L (~4 h, spec incluido) |
| **Estado** | 🆕 Abierto — **requiere spec antes de implementar** |
| **Componente** | `app/integrations/rate_limit/` (nuevo), `app/api/routes/chat.py`, `app/core/config.py`, `alembic/` |
| **Origen** | Ítem **C10** de [[Estado actual - Pasos a seguir]] (idea del 2026-12-10) y hallazgo **A3** de [[Análisis de calidad]] |

---

## Historia de usuario

**Como** dueño de un bot público y sin login,
**quiero** que, pasado un tope diario de ~50–60 preguntas, el bot deje de llamar a Bedrock y responda algo amable en su lugar,
**para que** un bot atacante o un pico de tráfico no dispare la factura de tokens.

## Contexto

- [[adb-003]] acotó el costo de **una** pregunta (`max_length=500`). Nada acota **cuántas** se procesan: cada una cuesta hasta 3 llamadas a Bedrock.
- AWS-7 (throttling del stage de API Gateway) y la alarma de Budgets (AWS-0) son controles de **infraestructura**; este ticket es la respuesta **de producto** y el único tope absoluto por día.
- La app corre en Lambda: un contador en memoria se pierde en cada cold start y no se comparte entre contenedores. Hace falta un store compartido.
- La regla central del repo: nada de SDKs fuera de `app/integrations/`; un contador nuevo es un **dominio nuevo** (Protocol + factory + provider + fake), con las mismas puertas que ya aplican (`Closeable`, `tests/integrations/test_registry.py`, `tests/architecture/`).
- `chat.py` ya depende de la base (pgvector) para todo request que pasa el clasificador, así que usar Aurora no añade un punto de falla nuevo.

## Decisiones de diseño (valores de trabajo; se confirman en el spec)

| Decisión | Valor de trabajo | Por qué |
|---|---|---|
| Store | **Tabla en Aurora**, incremento atómico (`INSERT ... ON CONFLICT DO UPDATE ... RETURNING`) | Sin infra nueva; la base ya existe |
| Alcance | **Global** (un tope para todo el sitio) | Simple; el abuso por IP lo cubre el throttling de API Gateway. Por-IP queda como ticket futuro |
| Ventana | Día calendario en una zona configurable (`QUESTION_LIMIT_TIMEZONE`, default `UTC`) | Predecible y fácil de explicar en el mensaje |
| Tope | `DAILY_QUESTION_LIMIT`, default **50**, env var | Se calibra con tráfico real; `0` o negativo inválido |
| Falla del store | **Fail-open** (se responde y se registra la falla) | Consistente con la alarma de Budgets como backstop |
| Qué cuenta | Cada request que **pasó la validación** y se intentó procesar (aunque Bedrock falle después) | Protege el costo; un 422 no cuenta |
| Respuesta al exceder | **HTTP 429**, cuerpo con la forma de `ChatResponse` (`answer` con personalidad, en el idioma de la pregunta), cabecera `Retry-After` | El frontend muestra `answer`; los clientes detectan el 429 |

## Qué hay que hacer

1. **Spec** (docs-only) que cierre las decisiones de arriba antes de escribir código.
2. **Dominio `rate_limit`:** Protocol (consumir un cupo → devuelve permitido/no y conteo), factory, fake en memoria para tests y provider de Postgres; `Closeable` si posee recursos.
3. **Migración Alembic** para la tabla del contador (recordar: la imagen de Lambda no incluye `alembic/`; se aplica desde fuera, ver AWS-3).
4. **`Settings`:** `DAILY_QUESTION_LIMIT`, `QUESTION_LIMIT_TIMEZONE`, selector de provider; documentarlos en `.env.example`.
5. **Cableado en `/chat`:** el chequeo corre **antes** del clasificador de alcance y de cualquier llamada a Bedrock; al exceder, responde sin tocar ningún provider de IA.
6. Mensajes con personalidad en `app/core/prompts.py` (es/en), p. ej. *"Han sido muchas preguntas por hoy, estaré disponible mañana"*.

## Criterios de aceptación

- [ ] La pregunta número `DAILY_QUESTION_LIMIT` se procesa; la siguiente recibe `429` con `answer` en el idioma de la pregunta y `Retry-After`.
- [ ] Al exceder el tope **no se invoca** el clasificador, el embedder ni el generador (test con fakes que fallan si se llaman).
- [ ] Dos requests concurrentes no pueden sobrepasar el tope (el incremento es atómico; test contra Postgres real).
- [ ] Un request rechazado por validación (422) no consume cupo.
- [ ] Al cambiar de día (en la zona configurada) el contador vuelve a empezar; probado con un reloj inyectable, sin `sleep`.
- [ ] Si el store falla, el request se procesa (fail-open) y la falla queda registrada en el log.
- [ ] El tope y la zona son configurables por variable de entorno, con validación (rechazan valores no positivos / zonas inválidas).
- [ ] El texto de la pregunta no se guarda ni se loguea.
- [ ] Migración aplicable y reversible; `tests/architecture/` y el test de registro/`Closeable` verdes.
- [ ] Suite completa verde; los tests nuevos fallan contra el código previo.

## Fuera de alcance

- Límite **por IP** o por usuario, WAF, captcha, API keys.
- Throttling de API Gateway (AWS-7) y la alarma de Budgets (AWS-0).
- Panel o endpoint para ver o reiniciar el contador.
- Logging estructurado general ([[adb-005]]). Si [[adb-005]] ya está en `main`, el camino rechazado registra `answered_by=rate_limit`; si no, queda como seguimiento.
- Mapeo de errores de proveedores a 429/503 ([[adb-004]]): este 429 es del producto, no de Bedrock; los cuerpos son distintos a propósito.

## Coordinación

Toca `chat.py` (con [[adb-004]] y [[adb-005]]). Añade una migración: si AWS-3 ya corrió `alembic upgrade head`, hay que volver a ejecutarlo.

---

## Anexo (2026-12-16) · Tope editable en base de datos

> Surgió al empezar el spec, no estaba en el ticket original. Se decidió con Dimitri antes de escribirlo; el spec lo recoge como decisión cerrada.

**Cambio respecto a la tabla «Decisiones de diseño»:** el tope diario deja de ser solo una env var. Pasa a vivir en una tabla de una sola fila (p. ej. `rate_limit_config`, con `CHECK (daily_limit > 0)`), para poder cambiarlo con un `UPDATE` directo en la base, sin redeploy ni tocar la configuración de Lambda.

- **Fuente de verdad:** la fila en base. Cambiar el valor es un `UPDATE rate_limit_config SET daily_limit = <n>;`, no una migración (las migraciones son para esquema, no para datos operativos).
- **`DAILY_QUESTION_LIMIT` (env var):** se conserva solo como valor por defecto. Es el valor inicial que siembra la migración y el de respaldo **solo si la fila falta**. Si la lectura o el incremento fallan, aplica fail-open: se admite la pregunta sin contarla (corregido el 2026-12-16 tras la revisión del spec: una sola sentencia cuenta y lee el tope, así que un fallo pierde ambos).
- **Lectura:** el tope se obtiene en el mismo statement que incrementa el contador, sin un viaje extra a la base.
- **Costo asumido:** hay dos fuentes de valor (env var y fila), por lo que el spec debe dejar claro cuál manda. El cambio en caliente no deja auditoría; es aceptable para el MVP.
- **Sigue fuera de alcance:** panel o endpoint para ver o modificar el tope. Editar por SQL no lo contradice.

Criterio de aceptación añadido: al cambiar el valor de la fila, el siguiente request usa el nuevo tope sin reiniciar nada.

---

Contexto completo en [[Roadmap - Tickets para alcanzar el MVP]].
