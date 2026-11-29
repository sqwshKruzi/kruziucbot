import os
import httpx

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse

app = FastAPI()

@app.get("/health")
async def health(): 
    return {"status": "ok"}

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

@app.post("/api/create-invoice")
async def create_invoice(request: Request):
    # Получаем данные от сайта
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    offer_id = data.get("offer_id")
    player_id = data.get("player_id")
    price_usd = data.get("price_usd")

    if not offer_id or not player_id or not price_usd:
        raise HTTPException(status_code=400, detail="Missing offer_id, player_id or price_usd")

    bot_token = os.getenv("BOT_TOKEN")
    if not bot_token:
        raise HTTPException(status_code=500, detail="BOT_TOKEN is missing in environment variables")

    # Переводим цену в Stars (XTR)
    # Курс: 1 USD ≈ 50 Stars (по текущему курсу Telegram). 
    # Округляем в большую сторону, чтобы не работать в убыток.
    # В будущем курс можно будет вынести в переменную.
    stars_amount = int(float(price_usd) * 50) + 1 

    # Описание товара для чека
    title = f"Пополнение {offer_id.split('_')[0]} UC"
    description = f"Пополнение PUBG Mobile. Player ID: {player_id}"

    # Отправляем запрос в Telegram Bot API для создания счёта
    url = f"https://api.telegram.org/bot{bot_token}/createInvoiceLink"
    payload = {
        "title": title,
        "description": description,
        "payload": f"offer:{offer_id}|player:{player_id}", # Уникальный идентификатор заказа
        "provider_token": "", # Для Stars это поле оставляем пустым
        "currency": "XTR",    # XTR - это код Telegram Stars
        "prices": [
            {"label": title, "amount": stars_amount}
        ]
    }

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(url, json=payload, timeout=10.0)
            response.raise_for_status()
            result = response.json()
            
            if not result.get("ok"):
                raise HTTPException(status_code=500, detail=f"Telegram API Error: {result}")
                
            invoice_link = result.get("result")
            return JSONResponse(content={"ok": True, "invoice_link": invoice_link, "stars": stars_amount})
            
    except httpx.HTTPStatusError as e:
        raise HTTPException(status_code=502, detail=f"Telegram HTTP Error: {e.response.text}")
    except httpx.RequestError:
        raise HTTPException(status_code=502, detail="Telegram connection error")

# ВАЖНО: Эта строка должна быть в самом конце!
app.mount("/", StaticFiles(directory="static", html=True), name="static")
