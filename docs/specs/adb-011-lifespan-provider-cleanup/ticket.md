---
id: adb-011
titulo: Liberar los providers al apagar la aplicación (lifespan de FastAPI)
tipo: historia de usuario
prioridad: baja
tamaño: S
estimado: ~30 min
estado: abierto
componente: app/main.py
proyecto: Ask Dimitri Bot
creado: 2026-12-11
relacionados: adb-001, adb-002, adb-004, adb-006
---

# adb-011 · Liberar los providers al apagar la aplicación (lifespan de FastAPI)

| Campo | Valor |
|---|---|
| **Prioridad** | 🟢 Baja — **no bloquea el MVP** |
| **Tamaño** | S (~30 min) |
| **Estado** | 🆕 Abierto |
| **Componente** | `app/main.py` |
| **Origen** | "Pendiente de decidir" de [[Estado actual - Pasos a seguir]]: nada en `app/` llama `reset_providers()` en producción |

---

## Historia de usuario

**Como** operador,
**quiero** que al apagarse la aplicación se liberen los pools de conexiones cacheados,
**para que** el contrato de liberación que construyeron [[adb-001]] y [[adb-002]] se ejerza en el código que corre de verdad y no solo en tests.

## Contexto

- `reset_providers()` (en `app/api/deps.py`) cierra los tres providers cacheados, pero hoy solo lo invocan los tests.
- **Expectativa realista:** en Lambda el entorno se congela o se destruye sin una señal de apagado fiable, así que el beneficio es sobre todo en ejecución local con uvicorn, en `docker compose` y en tests. Por eso es baja prioridad; se incluye por coherencia con el diseño de [[adb-002]].
- `reset_providers()` no construye providers que no existen (guarda por `cache_info().currsize`): llamarlo en un shutdown sin tráfico previo no cuesta nada.

## Qué hay que hacer

1. Añadir un `lifespan` a la app de FastAPI cuyo cierre llame `reset_providers()`. **No** construye ningún provider al arrancar (para no encarecer el cold start).
2. Si `reset_providers()` lanza, el error se **registra** y no impide el apagado.
3. Confirmar y dejar explícito cómo `Mangum(app)` trata el lifespan (`lifespan="auto"` por defecto) y que el comportamiento de una invocación normal en Lambda no cambia.

## Criterios de aceptación

- [ ] Con el cliente de pruebas usado como context manager, al salir se invoca `reset_providers()` (los caches quedan vacíos y `close()` llamado en los providers cacheados).
- [ ] Arrancar la app no construye ningún provider (test que lo verifica).
- [ ] Una falla en `reset_providers()` durante el cierre se loguea y no propaga.
- [ ] Las rutas, respuestas y tests existentes no cambian de comportamiento.
- [ ] Suite completa verde.

## Fuera de alcance

- Cambiar `reset_providers()` o el contrato `Closeable`.
- Hooks de arranque (warm-up, precarga de providers).
- Provisioned concurrency o cualquier ajuste de Lambda.

## Coordinación

Toca `app/main.py`, igual que [[adb-004]] y [[adb-006]]: un mismo agente o en serie.

---

Contexto completo en [[Roadmap - Tickets para alcanzar el MVP]].
