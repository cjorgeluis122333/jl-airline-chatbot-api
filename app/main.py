from fastapi import FastAPI

app = FastAPI(title="Air India Chatbot API")


@app.get("/health")
async def health():
    return {"status": "ok"}