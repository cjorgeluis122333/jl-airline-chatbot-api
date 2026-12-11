
## Get started

```shell
irm https://astral.sh/uv/install.ps1 | iex
```


```shell
# 1. Inicializar el proyecto en la carpeta actual
git init
uv init --bare --python 3.12

# 2. Instalar librerías
uv add "fastapi[standard]" pydantic-settings
uv add "sqlalchemy[asyncio]" asyncpg alembic pgvector
uv add google-genai openai httpx tenacity
uv add limits itsdangerous structlog
uv add beautifulsoup4 lxml pypdf trafilatura
uv add --dev pytest pytest-asyncio pytest-cov respx ruff mypy

# 3. Estructura de carpetas
New-Item -ItemType Directory -Force -Path app\api, app\core, app\services, app\models, app\prompts, scripts, tests, evals, data | Out-Null
New-Item -ItemType File -Force -Path app\__init__.py, app\main.py, app\api\__init__.py, app\core\__init__.py, app\services\__init__.py, app\models\__init__.py, .env, .env.example, .gitignore, README.md | Out-Null

# 4. Migraciones
uv run alembic init -t async migrations

# 5. Generar el secreto de sesión
uv run python -c "import secrets; print(secrets.token_urlsafe(48))"

# 6. Ejecutar en desarrollo
uv run fastapi dev app/main.py
```


```text
jl-airline-chatbot-api/
├── app/
│   ├── main.py              # crea la app, middlewares y routers
│   ├── api/
│   │   ├── deps.py          # dependencias (sesión de BD, sesión anónima)
│   │   └── routes/
│   │       ├── health.py
│   │       └── chat.py
│   ├── core/
│   │   ├── config.py        # variables de entorno (pydantic-settings)
│   │   ├── db.py            # engine y sesión async
│   │   └── security.py      # firma de cookie, rate limit
│   ├── models/              # modelos ORM (tablas)
│   ├── schemas/             # esquemas Pydantic de la API
│   ├── services/            # lógica de negocio: llm.py, rag.py, flights.py, chat.py
│   └── prompts/             # system prompts en .md
├── migrations/              # Alembic
├── scripts/                 # ingesta de documentos, seed de vuelos
├── tests/
├── evals/
├── data/
├── .env / .env.example / .gitignore / README.md
```

## Estado del proyecto

- Respuestas RAG y conversación multi-turno implementadas con Gemini y respaldo Gemma.
- API JSON y streaming SSE, historial en Neon, sesiones anónimas por cookie y límites de peticiones.
- Pendiente: verificar el comportamiento de los modelos y el streaming con la API real en Render.
- Fuera del alcance actual: detección de intención, búsqueda de vuelos e interfaz web (repositorio aparte).

## Configurar ADMIN_TOKEN

```shell
uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
```

---

## API del chat

| Ruta | Uso |
|---|---|
| `POST /chat/stream` | Respuesta en streaming (SSE) |
| `POST /chat` | La misma respuesta completa en JSON `{message_id, answer, sources, cited, model}` |
| `GET /chat/history` | Mensajes de la sesión actual |
| `DELETE /chat/session` | Nueva conversación (borra la cookie) |

Cuerpo: `{"message": "..."}` (1-1.000 caracteres, `Content-Type: application/json`).

Eventos del stream: `meta` (`sources`, `rewritten_question`), `delta` (`text`), `done`
(`message_id`, `cited`, `model`, `fallback`, `latency_ms`) y `error` (`code`, `message`).
Las citas `[n]` del texto se refieren al `id` de cada fuente.

```bash
curl -N -c cookies.txt -b cookies.txt http://localhost:8000/chat/stream \
  -H "Content-Type: application/json" -d '{"message": "When does online check-in open?"}'
```

### Para el frontend

`EventSource` solo hace `GET`: usar `fetch` con `ReadableStream` (o
`@microsoft/fetch-event-source`) y `credentials: "include"`. Es **recomendable** que el frontend
haga de proxy (`/api/*` → Render, por ejemplo con *rewrites* de Next.js): la cookie pasa a ser de
primera parte, Safari no la bloquea y no hace falta CORS.

## Decisiones de diseño

- **Streaming:** el primer texto llega mucho antes que la respuesta completa. Gemma solo sustituye
  a Gemini antes del primer token; si el fallo llega a mitad, se envía `error` para reintentar.
- **Respuestas con fuente:** los fragmentos van numerados en el prompt. Sin contexto suficiente, el
  modelo dice que no tiene el dato.
- **Sesión anónima:** UUID en una cookie firmada (7 días), sin registro. En producción
  (`ENVIRONMENT=production`) es `Secure; SameSite=None; Partitioned`.
- **Historial:** en Neon; al modelo van los últimos 10 mensajes y las preguntas de seguimiento se
  reescriben solo para buscar. Las sesiones inactivas 30 días se borran al arrancar.
- **Límites:** en memoria (una sola instancia): 6/min por sesión, 20/min y 200/día por IP,
  10/min y 500/día en total; 50 mensajes por conversación y una respuesta a la vez. La IP sale de
  `X-Forwarded-For`, que el cliente puede falsear: el límite global es el que protege la cuota.

## Variables de entorno del chat

`SESSION_SECRET` (obligatoria: sin ella `/chat` y `/chat/history` responden 503), `FRONTEND_ORIGIN` y
`ENVIRONMENT`. `FRONTEND_ORIGIN` admite varios orígenes separados por comas, por ejemplo
`https://jl-airline-chatbot.vercel.app,http://localhost:5173,http://localhost:3000,http://127.0.0.1:5173`.
El resto, con sus valores por defecto, en `.env.example`.

## Evaluación en el servidor

`POST /admin/eval-chat` (conversaciones de referencia y latencia) y `POST /admin/check-llm`
(`system_instruction` en los dos modelos), con la cabecera `X-Admin-Token`. El resultado se
consulta en `GET /admin/job`.























Qué llama el frontend

┌──────────────────────┬───────────────────────────────────────────────────────────────┐
│    Método y ruta     │                            Cuándo                             │
├──────────────────────┼───────────────────────────────────────────────────────────────┤
│ POST /chat/stream    │ Al enviar un mensaje (la principal)                           │
├──────────────────────┼───────────────────────────────────────────────────────────────┤
│ GET /chat/history    │ Al cargar la página, para repintar la conversación            │
├──────────────────────┼───────────────────────────────────────────────────────────────┤
│ DELETE /chat/session │ En el botón "Nueva conversación"                              │
├──────────────────────┼───────────────────────────────────────────────────────────────┤
│ POST /chat           │ Alternativa sin streaming; no la necesitas si usas la primera │
└──────────────────────┴───────────────────────────────────────────────────────────────┘

En todas hay que poner credentials: "include"; sin eso la cookie no viaja y el bot no recuerda nada.

const API = "https://jl-airline-chatbot-api.onrender.com";

async function sendMessage(message, { onMeta, onDelta, onDone, onError }) {
  const res = await fetch(`${API}/chat/stream`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message }),
  });

  if (!res.ok) {
    const { detail } = await res.json().catch(() => ({}));
    return onError(typeof detail === "string" ? detail : "Request failed");
  }

  const handlers = { meta: onMeta, delta: onDelta, done: onDone, error: (d) => onError(d.message) };
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop(); // el último puede estar incompleto
    for (const block of blocks) {
      const event = block.match(/^event: (.*)$/m)?.[1];
      const data = block.match(/^data: (.*)$/m)?.[1];
      if (event && data) handlers[event]?.(JSON.parse(data));
    }
  }
}

- onMeta recibe las fuentes (sources, con título y URL).
- onDelta recibe cada trozo de texto (text), que vas concatenando. Viene en Markdown.
- onDone indica el final y qué fuentes se citaron (cited).

Ten en cuenta que en el plan gratuito de Render la primera petición tras un rato inactivo puede tardar cerca de un minuto,
así que muestra un indicador de carga.
