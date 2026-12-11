# AGENTS.md

Contexto general del proyecto para cualquier agente o persona que trabaje en este repositorio.
Léelo antes de hacer cambios.

## 1. Qué es este proyecto

Backend (API) de un **chatbot de aerolínea con RAG**, inspirado en "Maharaja", el asistente de Air India
(93 % de consultas resueltas sin agente humano, más de 6.000 consultas al día).

El asistente debe:

- Responder preguntas sobre Air India (equipaje, check-in, reservas, reembolsos, Maharaja Club, mascotas,
  asistencia especial, visados...) a partir de documentos oficiales indexados (RAG).
- Buscar y mostrar información de vuelos (datos simulados o API real).
- Mantener conversaciones de varios turnos recordando el contexto.
- Actuar con la personalidad de un asistente de Air India y redirigir con amabilidad lo que no sea de vuelos.

## 2. Requisitos

### Obligatorios

| Requisito | Descripción |
|---|---|
| Interfaz web | Chat donde el usuario escribe y ve respuestas |
| Integración LLM | Cualquier API de LLM |
| Contexto de conversación | Recordar los mensajes previos |
| Persona Air India | Asistente útil con la voz de Air India |
| Despliegue | Accesible por URL pública |
| Documentación | README con stack y decisiones de diseño |

### Esperados

| Requisito | Descripción |
|---|---|
| RAG | Indexar políticas/FAQ de Air India y usarlas para responder |
| Búsqueda de vuelos | Buscar/mostrar vuelos (mock o real) |
| Detección de intención | Pregunta de políticas vs. búsqueda de vuelos vs. general |

### Extra

Evaluación (precisión, relevancia, latencia) · datos reales de Air India · respuestas en streaming ·
inglés + hindi · UI cuidada con estilo Air India · manejo de errores (fallos de API, casos límite).

### Conversaciones de referencia

- **Política:** "What's the baggage allowance for international flights?" → respuesta basada en los
  documentos, con viñetas, y pregunta de seguimiento ("¿para qué ruta?").
- **Vuelos:** "Find flights from Delhi to Mumbai tomorrow" → lista tipo `✈️ AI 865 - 06:00 → 08:10 (2h 10m) - ₹4,500`.
- **Multi-turno:** "What about the 9:30 flight?" → resuelve la referencia al vuelo anterior y da detalle
  (ruta, duración, avión, precio).
- **Fuera de alcance:** "Can you book a hotel for me?" → explica que solo atiende temas de vuelos y sugiere
  alternativas.

## 3. Stack y decisiones

| Tema | Decisión |
|---|---|
| Lenguaje | Python ≥ 3.12, gestionado con **uv** (`pyproject.toml`, `uv.lock`) |
| API | FastAPI, asíncrono |
| Base de datos | PostgreSQL en **Neon** con **pgvector**; SQLAlchemy async + asyncpg; migraciones con Alembic |
| LLM de respuestas | `gemini-3.5-flash-lite` (respaldo `gemma-4-26b-a4b-it`); hay claves previstas para OpenRouter y Groq |
| Embeddings | `gemini-embedding-2`, 768 dimensiones, distancia coseno |
| Otras librerías | pydantic-settings, tenacity (reintentos), limits (rate limit), itsdangerous (cookie de sesión), structlog (logs) |
| Scraping/parsing | beautifulsoup4, lxml, trafilatura, pypdf |
| Calidad | pytest, pytest-asyncio, respx, ruff, mypy |
| Despliegue | Render (plan gratuito) con Docker; `render.yaml`, health check en `/health` |
| Coste | Solo capas gratuitas, sin facturación activada |

Este repositorio es **solo el backend**. La interfaz web es un frontend aparte (su origen va en `FRONTEND_ORIGIN` para CORS).

Variables de entorno (ver `.env.example`): `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `GROQ_API_KEY`,
`DATABASE_URL`, `SESSION_SECRET`, `FRONTEND_ORIGIN`. **Nunca** leas, muestres ni subas `.env`.

## 4. Estructura

```text
app/
├── main.py              # crea la app, middlewares y routers
├── api/
│   ├── deps.py          # dependencias (sesión de BD, sesión anónima)
│   └── routes/          # health.py, chat.py
├── core/                # config.py (settings), db.py (engine async), security.py (cookie, rate limit)
├── models/              # ORM: session, message, flight, document_chunk
├── schemas/             # Pydantic de la API (chat.py)
├── services/            # lógica: llm.py, rag.py, flights.py, chat.py (+ embeddings.py previsto)
└── prompts/             # system prompts en .md (persona.md)
knowledge/static/        # base de conocimiento del RAG (.md por categoría)
migrations/              # Alembic (async)
scripts/                 # ingest_documents.py, seed_flights.py, check_db.py
evals/                   # run_eval.py: evaluación del chatbot
tests/
data/                    # salidas locales (raw/, processed/, chunks.jsonl); no se versiona
```

## 5. Estado actual

- Base de conocimiento (`knowledge/static/`) hecha: baggage, booking, check_in, loyalty, services,
  travel_documents.
- Flujo de embeddings **implementado** (ver `PLAN_EMBEDDINGS.md`): `app/services/chunking.py`,
  `embeddings.py`, `rag.py`, `scripts/ingest_documents.py`, modelos `documents`/`document_chunks`,
  migración `0001` y `evals/run_eval.py`.
- Desplegado en https://jl-airline-chatbot-api.onrender.com, con los documentos cargados en Neon.
  Evaluación del 2026-12-10: acierto top-5 100 %, MRR 0,954; sin respuesta máx. 0,752 y con respuesta
  mín. 0,747, así que `RAG_MIN_SIMILARITY=0.74` (el LLM es la segunda barrera).
- Desde el equipo local no se llega a Neon y a Gemini a la vez (según la red): cargar y evaluar con
  `/admin/ingest` y `/admin/eval`.
- Chat y conversación **implementados** (ver `PLAN_ANSWER_AND_CONVERSATION.md`): `llm.py`, `chat.py`,
  `history.py`, rutas `/chat*`, cookie de sesión, límites y migración `0002`. Falta probarlo con la API real
  (`/admin/check-llm`, `/admin/eval-chat`) y ajustar los límites a las cuotas de AI Studio.
- Siguen **vacíos**: detección de intención y vuelos (`flights.py`, `models/flight.py`).

## 6. Arquitectura prevista del chat

```text
mensaje → sesión (cookie firmada) + historial en BD
        → detección de intención: policy | flight_search | general | out_of_scope
        → policy:        reescribir la pregunta si es de seguimiento → embed_query → búsqueda pgvector
                         → respuesta del LLM citando la URL del documento; si la similitud es baja, decir que no hay dato
        → flight_search: extraer origen/destino/fecha → services/flights.py (datos simulados en BD)
        → general / fuera de alcance: respuesta con la persona, redirigiendo a temas de vuelos
        → respuesta (idealmente en streaming), guardada en el historial
```

## 7. Reglas de trabajo

- **Documentos de conocimiento** (`knowledge/static/**/*.md`): son copia de las páginas oficiales de
  airindia.com. No inventar, resumir ni eliminar contenido. Tablas HTML → Markdown, conservar condiciones
  y avisos, mantener la cabecera de metadatos (Source, URL, Category, Subcategory, Language, Last reviewed).
  Las correcciones de contradicciones ya aplicadas no se revierten. airindia.com no se puede descargar
  con herramientas: el usuario guarda las páginas desde el navegador.
- Los `.md` no se modifican para la ingesta: la limpieza y el troceado se hacen al cargar.
- La ingesta no se ejecuta durante el despliegue. Se lanza a mano, en local o en el servidor
  (`POST /admin/ingest` con la cabecera `X-Admin-Token`; ver `app/api/routes/admin.py`).
- El bot **no debe inventar políticas**: si el RAG no encuentra contexto suficiente, lo dice.
- Respetar los límites de la capa gratuita (reintentos con espera ante 429).
- Código y comentarios en el estilo existente; documentación del proyecto en español.
- Comandos habituales:
  - `uv sync` — instalar dependencias
  - `uv run fastapi dev app/main.py` — servidor de desarrollo
  - `uv run pytest` · `uv run ruff check .` · `uv run mypy app`
  - `uv run alembic upgrade head` — migraciones
  - `uv run python scripts/check_db.py` — comprobar conexión a la BD
- No hacer commit sin que el usuario lo pida.
