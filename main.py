import os

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles

app = FastAPI()

FAZERCARDS_API_URL = "https://api.fzr.cards/api/v2"

@app.get("/health")
async def health():
return {"status": "ok"}

@app.get("/api/catalog")
async def get_catalog():
api_key = os.getenv("FAZERCARDS_API_KEY")

if not api_key:
    raise HTTPException(
        status_code=500,
        detail="На сервере не настроен ключ FazerCards"
    )

headers = {
    "X-API-Key": api_key,
    "Accept": "application/json"
}

try:
    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(
            f"{FAZERCARDS_API_URL}/topups/offers",
            headers=headers,
            params={"category_id": "pubg_mobile_auto"}
        )

    if response.status_code == 401 or response.status_code == 403:
        raise HTTPException(
            status_code=502,
            detail="FazerCards не принял API-ключ. Проверь его в Render."
        )

    if response.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail=f"FazerCards вернул ошибку: HTTP {response.status_code}"
        )

    return response.json()

except httpx.TimeoutException:
    raise HTTPException(
        status_code=504,
        detail="FazerCards не ответил вовремя. Попробуй позже."
    )

except httpx.RequestError:
    raise HTTPException(
        status_code=502,
        detail="Не удалось связаться с FazerCards."
    )
app.mount(
"/",
StaticFiles(directory="static", html=True),
name="static"
)
