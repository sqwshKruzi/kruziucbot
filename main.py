import os
import httpx

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles

app = FastAPI()

@app.get("/health")
async def health(): return {"status": "ok"}

@app.get("/api/catalog")
async def get_catalog():
    key = os.getenv("FAZERCARDS_API_KEY")
    if not key:
        raise HTTPException(status_code=500, detail="API key is missing")
    try:
        response = httpx.get(
            "https://api.fzr.cards/api/v2/topups/offers",
            headers={"X-API-Key": key, "Accept": "application/json"},
            params={"category_id": "pubg_mobile_auto"},
            timeout=20.0
        )
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as error:
        raise HTTPException(status_code=502, detail=f"FazerCards HTTP {error.response.status_code}")
    except httpx.RequestError:
        raise HTTPException(status_code=502, detail="FazerCards connection error")

app.mount("/", StaticFiles(directory="static", html=True), name="static")
