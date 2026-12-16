---
id: adb-008
titulo: Ingesta atómica y doc_type semántico
tipo: historia de usuario
prioridad: media
tamaño: M
estimado: ~1.5 h
estado: abierto
componente: ingestion/ingest.py, app/integrations/vector_store/
proyecto: Ask Dimitri Bot
creado: 2026-12-11
relacionados: adb-001
---

# adb-008 · Ingesta atómica y doc_type semántico

| Campo | Valor |
|---|---|
| **Prioridad** | 🟡 Media |
| **Tamaño** | M (~1.5 h) |
| **Estado** | 🆕 Abierto |
| **Componente** | `ingestion/ingest.py`, `app/integrations/vector_store/` |
| **Origen** | Ítem **C8** de [[Estado actual - Pasos a seguir]]; hallazgos **M2** y **M3** de [[Análisis de calidad]] |
| **Bloquea** | AWS-8 (ingesta en producción) |

---

## Historia de usuario

**Como** responsable de cargar los documentos de perfil,
**quiero** que reingestar un documento nunca lo deje sin chunks si algo falla a mitad, y que cada documento quede etiquetado como CV, perfil técnico o intereses,
**para que** una falla no haga desaparecer un documento del retrieval sin aviso y pueda distinguirlos más adelante.

## Contexto

Verificado contra el código:

- `ingest_document` hace `upsert_document` (commit) → `delete_by_document_id` (commit) → `upsert_chunks` (commit). Si falla el último, el documento queda registrado con cero chunks.
- **Borrado duplicado:** `upsert_chunks` ya borra los chunks del documento y `ingest_document` vuelve a borrar antes. Además `delete_by_document_id` forma parte del Protocol `VectorStoreProvider` y de varios fakes de tests.
- `doc_type` se guarda como la extensión (`"pdf"`), no como el tipo semántico `cv` / `perfil_tecnico` / `intereses` que define el spec §9.
- Los embeddings ya se calculan **antes** de escribir en la base: bien, y debe seguir así (un fallo de Bedrock no toca datos).
- Los PDFs reales ([[Estado actual - Pasos a seguir]], C9) aún no existen: la convención de nombres debe quedar fijada aquí para redactarlos/subirlos coherentemente.

## Qué hay que hacer

1. **Atomicidad:** reemplazar un documento (registro + chunks) ocurre en **una sola transacción**: o queda la versión nueva completa, o queda intacta la anterior. El mecanismo (nueva operación del Protocol o `upsert_chunks` ampliado) se decide en el spec y se refleja en `base.py`, el provider de pgvector y los fakes.
2. **Un solo lugar borra:** eliminar la responsabilidad duplicada. El spec decide si `delete_by_document_id` queda en el Protocol (si conserva usos reales) o se retira.
3. **`doc_type` semántico:** se deriva de la key de S3 con la convención `documents/<doc_type>/<archivo>`, validado contra el conjunto cerrado `cv`, `perfil_tecnico`, `intereses`. Una key sin carpeta reconocida se trata como el tipo de archivo no soportado hoy: se registra una advertencia, se omite y el resto sigue.
4. Actualizar README / `Guía de configuración AWS` con la convención de carpetas.

## Criterios de aceptación

- [ ] Si falla la inserción de chunks, el documento conserva sus chunks y su registro anteriores (test con una falla inyectada).
- [ ] Reingestar el mismo documento deja exactamente los chunks de la última ejecución, sin duplicados.
- [ ] Existe un único punto del código responsable de borrar los chunks previos.
- [ ] `documents/cv/x.pdf` queda con `doc_type="cv"`; lo mismo para `perfil_tecnico` e `intereses`.
- [ ] Una key con carpeta desconocida se omite con advertencia y no aborta el resto de la tanda.
- [ ] Un fallo de embedding no escribe nada en la base.
- [ ] Tests de pgvector y de ingesta actualizados; suite completa verde (incluidos los que requieren el stack local).

## Fuera de alcance

- Redactar o subir los PDFs (C9).
- Filtrar o ponderar el retrieval por `doc_type`.
- Migración de datos existentes en una base ya poblada (no hay base en AWS todavía) ni cambio de esquema, salvo que el spec demuestre que es imprescindible.
- Índice HNSW.

---

Contexto completo en [[Roadmap - Tickets para alcanzar el MVP]].
