import os
from datetime import date
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

from routers import cv, sessions, transcribe, turn, users  # sessions/users/turn: S3, C1, C2

app = FastAPI(
    title="HireMate GenAI API",
    description="Backend per il simulatore di colloqui HR. Sviluppato dal team GenAI.",
    version="0.1.0",
)

origini = os.getenv(
    "CORS_ALLOW_ORIGINS",
    "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000,http://127.0.0.1:3000",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in origini.split(",") if o.strip()],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Sul server condiviso ogni richiesta qui sotto consuma le chiavi del gruppo. 0 = nessun limite.
# Un colloquio completo ne usa circa 15.
LIMITE_GIORNALIERO = int(os.getenv("LIMITE_GIORNALIERO", "0"))
PERCORSI_LIMITATI = {
    "/api/session/start",
    "/api/session/transcribe",
    "/api/session/turn",
    "/api/session/end",
    "/api/cv/parse",
    "/api/users/register",
}
# shortcut: contatore in memoria, si azzera a ogni riavvio; spostarlo nel database se non basta.
_uso = {"giorno": date.min, "richieste": 0}


@app.middleware("http")
async def limite_giornaliero(request: Request, call_next):
    if LIMITE_GIORNALIERO and request.method == "POST" and request.url.path in PERCORSI_LIMITATI:
        if _uso["giorno"] != date.today():
            _uso.update(giorno=date.today(), richieste=0)
        if _uso["richieste"] >= LIMITE_GIORNALIERO:
            return JSONResponse(
                status_code=429,
                content={"detail": "Limite giornaliero di HireMate raggiunto: riprova domani."},
            )
        _uso["richieste"] += 1
    return await call_next(request)


Path("static/audio").mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory="static"), name="static")

app.include_router(sessions.router, prefix="/api/session", tags=["Session"])
app.include_router(turn.router, prefix="/api/session", tags=["Session"])
app.include_router(transcribe.router, prefix="/api/session", tags=["Session"])
app.include_router(cv.router, prefix="/api/cv", tags=["CV"])
app.include_router(users.router, prefix="/api/users", tags=["Users"])


@app.get("/")
def read_root():
    """Endpoint di benvenuto. Serve solo a verificare che il server sia attivo."""
    return {
        "status": "success",
        "message": "HireMate AI Engine is running! 🚀",
        "docs_url": "Vai su /docs per la Swagger UI",
    }


@app.get("/api/health")
def health_check():
    """Endpoint di health check per verificare lo stato del backend."""
    return {
        "engine": "GenAI",
        "database": "Supabase (con fallback in-memory)",
        "llm": "FreeLLMAPI / Gemini 3.5 Flash-Lite / DeepSeek",
        "status": "healthy",
    }


if __name__ == "__main__":
    uvicorn.run("main:app", host="127.0.0.1", port=8010, reload=True)