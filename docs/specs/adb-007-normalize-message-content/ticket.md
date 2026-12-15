---
id: adb-007
titulo: Normalizar message.content del proveedor de generación
tipo: historia de usuario
prioridad: media
tamaño: S
estimado: ~30 min
estado: abierto
componente: app/integrations/generation/bedrock_provider.py
proyecto: Ask Dimitri Bot
creado: 2026-12-11
relacionados: ninguno
---

# adb-007 · Normalizar message.content del proveedor de generación

| Campo | Valor |
|---|---|
| **Prioridad** | 🟡 Media |
| **Tamaño** | S (~30 min) |
| **Estado** | 🆕 Abierto |
| **Componente** | `app/integrations/generation/bedrock_provider.py` |
| **Origen** | Ítem **C6** de [[Estado actual - Pasos a seguir]] y hallazgo **M1** de [[Análisis de calidad]] |

---

## Historia de usuario

**Como** responsable del bot,
**quiero** que cambiar `BEDROCK_MODEL_ID` a un modelo de Anthropic no rompa las respuestas,
**para que** el swap de modelo prometido en el spec funcione sin tocar código.

## Contexto

`BedrockGenerationProvider.generate` devuelve `message.content` tal cual. Con modelos de Anthropic, LangChain puede devolver `content` como **lista de bloques** (`[{"type": "text", "text": "..."}]`) en vez de `str`. Eso rompe la validación de `ChatResponse.answer` y también `classify_scope`, que llama `.strip()` sobre el resultado. Los tests actuales mockean siempre un string, así que no lo detectan. Con Nova Micro hoy no ocurre.

## Qué hay que hacer

1. En `generate`, normalizar el contenido antes de devolverlo: `str` pasa igual; una lista concatena el texto de los bloques de tipo texto (y los elementos que ya sean `str`), ignorando los demás tipos de bloque.
2. Decidir y documentar qué pasa si no queda ningún texto: se recomienda lanzar un error de proveedor claro en vez de devolver cadena vacía como respuesta (el spec lo fija).
3. Tests con `content` como `str`, como lista de bloques de texto, como lista mixta y como lista sin texto.

## Criterios de aceptación

- [ ] `content` como `str` se devuelve sin cambios.
- [ ] `content` como lista de bloques de texto devuelve su texto concatenado en orden.
- [ ] Los bloques que no son de texto se ignoran sin error.
- [ ] El caso "sin texto" tiene el comportamiento definido en el spec y está testeado.
- [ ] `classify_scope` y `generate_answer` funcionan con ambas formas (test a nivel de servicio).
- [ ] El cambio vive solo en `*_provider.py`; `tests/architecture/` verde.
- [ ] Suite completa verde.

## Fuera de alcance

- Cambiar el modelo por defecto o probar contra Claude real en Bedrock.
- Soporte de herramientas, imágenes o streaming.
- Mapeo de errores de Bedrock a HTTP ([[adb-004]]). Si [[adb-004]] ya introdujo errores de dominio, el caso "sin texto" los reutiliza; si no, usa una excepción local simple.

---

Contexto completo en [[Roadmap - Tickets para alcanzar el MVP]].
