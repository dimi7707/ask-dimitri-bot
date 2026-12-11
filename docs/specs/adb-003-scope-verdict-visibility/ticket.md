---
id: adb-003
titulo: Acotar el largo de la pregunta y dar visibilidad al veredicto del clasificador de alcance
tipo: historia de usuario
prioridad: media
tamaño: S
estimado: ~25 min
estado: cerrado
componente: app/models/schemas.py, app/services/generation.py
proyecto: Ask Dimitri Bot
creado: 2026-12-09
relacionados: ninguno (corresponde al ítem C3 del roadmap)
---

# adb-003 · Acotar el largo de la pregunta y dar visibilidad al veredicto del clasificador de alcance

| Campo | Valor |
|---|---|
| **Prioridad** | 🟡 Media |
| **Tamaño** | S (~25 min) |
| **Estado** | Cerrado |
| **Componente** | `app/models/schemas.py`, `app/services/generation.py` |
| **Origen** | Ítem **C3** de [[Estado actual - Pasos a seguir]] |

---

## Historia de usuario

**Como** responsable de operar el bot en producción,
**quiero** que una pregunta sin tope de longitud no pueda disparar hasta 3 llamadas a Bedrock por
request, y que un veredicto inesperado del clasificador de alcance quede registrado,
**para que** el costo por request esté acotado y pueda detectar cuándo el clasificador está
respondiendo algo que no anticipé, sin depender de `INCLUDE_DEBUG_CONTEXT` para notarlo.

## Contexto

Dos huecos chicos, verificados contra el código el 2026-12-09:

1. **`ChatRequest.question` no tiene `max_length`.** Hoy solo valida `min_length=1` y rechaza
   preguntas en blanco (`app/models/schemas.py`). Una pregunta arbitrariamente larga paga el mismo
   camino que una corta: hasta 3 llamadas a Bedrock (clasificador de alcance, embeddings,
   generación) por request, sin ningún tope de costo.

2. **`classify_scope` ya no es el bug de igualdad exacta que describía la versión original del
   roadmap.** Hoy (`app/services/generation.py:28`) es:

   ```python
   verdict = provider.generate(system_prompt=SCOPE_CLASSIFIER_PROMPT, question=question, context=[])
   return verdict.strip().upper() != OUT_OF_SCOPE_LABEL
   ```

   El docstring documenta esto como diseño deliberado: un veredicto no reconocido se trata como
   "en alcance", porque el guard de similaridad (`SIMILARITY_THRESHOLD`) sigue filtrando la
   respuesta final. Eso es correcto y **no hay que tocarlo**. Lo que falta es **observabilidad**:
   si Nova Micro responde algo que no es exactamente `"OUT_OF_SCOPE"` ni una de las etiquetas
   esperadas, hoy no hay ningún registro de que eso ocurrió. En producción, con
   `INCLUDE_DEBUG_CONTEXT=false`, no hay forma de notar que el clasificador está derivando hacia
   texto inesperado hasta que alguien lo reporte.

## Qué hay que hacer

1. **`app/models/schemas.py`** — añadir `max_length` al campo `question` de `ChatRequest`. 500
   caracteres sobra para una pregunta sobre el perfil profesional de Dimitri.

2. **`app/services/generation.py`** — en `classify_scope`, cuando `verdict.strip().upper()` no
   coincide con `OUT_OF_SCOPE_LABEL` (es decir, cuando se interpreta como "en alcance" por el
   fallback), **loguear el veredicto crudo** si tampoco coincide con la etiqueta de "en alcance"
   que use el prompt — para distinguir "el modelo dijo que sí está en alcance" de "el modelo
   respondió algo que no reconozco y por eso lo dejo pasar". Revisar `app/core/prompts.py` para
   confirmar qué etiquetas espera `SCOPE_CLASSIFIER_PROMPT` antes de decidir el criterio exacto del
   log.

## Criterios de aceptación

- [x] `ChatRequest(question="x" * 501)` falla la validación de Pydantic con un error claro.
- [x] Una pregunta dentro del límite sigue funcionando exactamente igual que hoy.
- [x] Cuando `classify_scope` recibe un veredicto que no es ni `OUT_OF_SCOPE` ni la etiqueta
      esperada de "en alcance", queda un log con el veredicto crudo.
- [x] El comportamiento de fallback documentado en el docstring actual (tratar lo no reconocido
      como "en alcance") **no cambia** — este ticket agrega visibilidad, no cambia la decisión.
- [x] Tests existentes de `tests/services/test_generation.py` y de los esquemas siguen pasando.
- [x] Suite completo verde.

## Fuera de alcance

- Cambiar el criterio de clasificación o el prompt del clasificador.
- Logging estructurado del resto del camino RAG (ítem **C4** del roadmap, ticket aparte).
- Manejo de errores de Bedrock (`ClientError`, throttling) — ítem **C2** del roadmap.

---

Contexto completo del roadmap en [[Estado actual - Pasos a seguir]] (ítem C3).
