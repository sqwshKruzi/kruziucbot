import os
import httpx

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles

app = FastAPI()

@app.get("/health")
async def health():
return {"status": "ok"}

@app.get("/api/catalog")
async def get_catalog():
api_key = os.getenv("FAZERCARDS_API_KEY")

if not api_key:
    raise HTTPException(status_code=500, detail="API-ключ не настроен")

headers = {
    "X-API-Key": api_key,
    "Accept": "application/json"
}

try:
    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(
            "https://api.fzr.cards/api/v2/topups/offers",
            headers=headers,
            params={"category_id": "pubg_mobile_auto"}
        )

    if response.status_code in (401, 403):
        raise HTTPException(status_code=502, detail="Ошибка авторизации FazerCards")

    if response.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail=f"Ошибка FazerCards: HTTP {response.status_code}"
        )

    return response.json()

except httpx.TimeoutException:
    raise HTTPException(status_code=504, detail="Время ожидания FazerCards истекло")

except httpx.RequestError:
    raise HTTPException(status_code=502, detail="Не удалось связаться с FazerCards")
app.mount("/", StaticFiles(directory="static", html=True), name="static")
