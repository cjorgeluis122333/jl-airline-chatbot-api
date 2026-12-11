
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
uv add slowapi itsdangerous structlog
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

uv run python scripts/ingest_documents.py
uv run python evals/run_eval.py


$u = "https://jl-airline-chatbot-api.onrender.com"
$h = @{ "X-Admin-Token" = (Read-Host "mCPeN-NGYNhwYNJsq4pC5Qrd6kgfRcONp3s0ntgSRKU").Trim() }
Invoke-RestMethod "$u/admin/job" -Headers $h



$u = "https://jl-airline-chatbot-api.onrender.com"
$h = @{ "X-Admin-Token" = "mCPeN-NGYNhwYNJsq4pC5Qrd6kgfRcONp3s0ntgSRKU" }
Invoke-RestMethod "$u/admin/job" -Headers $h



Invoke-RestMethod -Method Post "$u/admin/ingest" -Headers $h\