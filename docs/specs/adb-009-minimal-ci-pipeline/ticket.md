---
id: adb-009
titulo: CI mínima con lint y pruebas contra Postgres y LocalStack
tipo: historia de usuario
prioridad: media
tamaño: M
estimado: ~1.5 h
estado: abierto
componente: .github/workflows/, pyproject.toml
proyecto: Ask Dimitri Bot
creado: 2026-12-11
relacionados: ninguno
---

# adb-009 · CI mínima con lint y pruebas contra Postgres y LocalStack

| Campo | Valor |
|---|---|
| **Prioridad** | 🟡 Media (alta como multiplicador: protege a todos los demás tickets) |
| **Tamaño** | M (~1.5 h) |
| **Estado** | 🆕 Abierto |
| **Componente** | `.github/workflows/`, `pyproject.toml` |
| **Origen** | Ítem **C7** de [[Estado actual - Pasos a seguir]] y hallazgo **M8** de [[Análisis de calidad]] |

---

## Historia de usuario

**Como** desarrollador que va a lanzar varios agentes en paralelo,
**quiero** que cada PR corra automáticamente lint y la suite completa (incluidas las pruebas que hoy se saltan),
**para que** el test de arquitectura y el resto de las garantías no dependan de que alguien se acuerde de ejecutarlos.

## Contexto

- No existe `.github/workflows/`. El grupo `dev` de `pyproject.toml` tiene `pytest` y `pytest-asyncio`, sin `ruff` ni `pytest-cov`.
- Los tests de `tests/integrations/vector_store/test_pgvector_provider.py` y `tests/integrations/storage/test_s3_provider.py` están marcados con `skipif` y solo corren con el stack local arriba (`make up`). En CI deben correr de verdad.
- El proyecto usa `uv` y Python 3.12 (`uv.lock` presente).
- Aún no hay configuración de linter: un `ruff` estricto podría fallar con cientos de hallazgos preexistentes.

## Qué hay que hacer

1. **Workflow** `.github/workflows/ci.yml`, disparado en `pull_request` y en `push` a `main`: `uv sync` (con caché) → `ruff check` → `pytest`.
2. **Servicios** del job: Postgres con pgvector y LocalStack S3, con las mismas variables que `.env.example`; aplicar `alembic upgrade head` antes de `pytest`. Identificar con qué condición se activan los `skipif` y cumplirla en CI.
3. **Ruff** en `pyproject.toml` con un conjunto de reglas inicial que **pase hoy** sin reescribir código de negocio (arreglos triviales automáticos permitidos, en un commit propio).
4. **`pytest-cov`** en el grupo `dev`, solo para **reportar** cobertura.
5. Documentar en el README cómo correr localmente lo mismo que corre CI.

## Criterios de aceptación

- [ ] El workflow corre en un PR de prueba y termina verde.
- [ ] En la ejecución de CI **no queda ningún test saltado** por falta de Postgres/LocalStack (se verifica en el resumen de `pytest`).
- [ ] Romper a propósito la regla de arquitectura (importar `boto3` fuera de un provider) hace fallar el job.
- [ ] Un error de lint hace fallar el job.
- [ ] Se publica el porcentaje de cobertura en el log, sin umbral que bloquee.
- [ ] El README documenta el comando local equivalente.

## Fuera de alcance

- Type checker (`mypy`/`pyright`).
- Umbral mínimo de cobertura como gate.
- Despliegue continuo (CD), construcción o push de imagen a ECR.
- Marcar el check como obligatorio en la protección de la rama `main`: es un ajuste manual en GitHub, no de código.

## Coordinación

Cuanto antes entre a `main`, antes protege a los demás tickets. No toca código de `app/`.

---

Contexto completo en [[Roadmap - Tickets para alcanzar el MVP]].
