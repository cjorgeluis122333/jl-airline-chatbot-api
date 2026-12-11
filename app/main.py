from fastapi import FastAPI

from app.api.routes import admin

app = FastAPI(title="Air India Chatbot API")
app.include_router(admin.router)


@app.get("/health")
async def health():
    return {"status": "ok"}
