FROM python:3.12-slim

# uv desde la imagen oficial
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

# 1) Dependencias (capa cacheable: solo se reconstruye si cambian)
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# 2) Código de la aplicación
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./
COPY scripts ./scripts
# Para /admin/ingest y /admin/eval
COPY knowledge/static ./knowledge/static
COPY evals ./evals

# Usuario sin privilegios
RUN useradd --create-home appuser && chown -R appuser /app
USER appuser

ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8000

# Cada despliegue aplica las migraciones pendientes antes de arrancar (el plan gratuito de Render no
# tiene preDeployCommand). Si fallan, no arranca y Render mantiene la versión anterior.
# Render inyecta $PORT; en local usa 8000. Las cabeceras de proxy dan la IP real al límite de peticiones.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]