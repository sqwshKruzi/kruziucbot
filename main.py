import os
import httpx
import uuid
import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI()

BOT_TOKEN = os.getenv("BOT_TOKEN")
FAZERCARDS_API_KEY = os.getenv("FAZERCARDS_API_KEY")

pending_orders = {}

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
        data = response.json()
        
        if data.get("ok") and data.get("offers"):
            allowed_offers = []
            for offer in data["offers"]:
                offer_id = offer.get("offer_id", "")
                if "_uc" in offer_id or "prime" in offer_id:
                    allowed_offers.append(offer)
            data["offers"] = allowed_offers
            
        return data
    except httpx.HTTPStatusError as error:
        raise HTTPException(status_code=502, detail=f"FazerCards HTTP {error.response.status_code}")
    except httpx.RequestError:
        raise HTTPException(status_code=502, detail="FazerCards connection error")

@app.post("/api/validate-player")
async def validate_player(request: Request):
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    player_id = data.get("player_id")
    if not player_id:
        raise HTTPException(status_code=400, detail="Missing player_id")

    if not FAZERCARDS_API_KEY:
        raise HTTPException(status_code=500, detail="FAZERCARDS_API_KEY missing")

    url = "https://api.fzr.cards/api/v2/topups/validate-id"
    headers = {
        "X-API-Key": FAZERCARDS_API_KEY,
        "Accept": "application/json"
    }
    payload = {
        "category_id": "pubg_mobile",
        "fields": {"player_id": player_id}
    }

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(url, headers=headers, json=payload, timeout=10.0)
            response.raise_for_status()
            result = response.json()
            
            # ЛОГИРУЕМ ПОЛНЫЙ ОТВЕТ ОТ FAZERCARDS
            logger.info(f"Ответ от FazerCards (validate-id): {result}")
            
            if result.get("ok"):
                # Пробуем найти никнейм в разных возможных полях
                nickname = (
                    result.get("nickname") or 
                    result.get("name") or 
                    result.get("player_name") or
                    result.get("data", {}).get("nickname") or
                    result.get("data", {}).get("name") or
                    result.get("result", {}).get("nickname") or
                    result.get("result", {}).get("name")
                )
                return JSONResponse(content={"ok": True, "nickname": nickname})
            else:
                return JSONResponse(content={"ok": False, "error": result.get("error", "ID не найден")}, status_code=400)

    except httpx.HTTPStatusError as e:
        logger.error(f"Validate ID error: {e.response.text}")
        if e.response.status_code == 400:
            return JSONResponse(content={"ok": False, "error": "Неверный ID или игрок не найден"}, status_code=400)
        raise HTTPException(status_code=502, detail=f"Validation error: {e.response.status_code}")
    except httpx.RequestError:
        raise HTTPException(status_code=502, detail="Connection error")


@app.post("/api/create-invoice")
async def create_invoice(request: Request):
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    offer_id = data.get("offer_id")
    player_id = data.get("player_id")
    price_usd = data.get("price_usd")

    if not offer_id or not player_id or not price_usd:
        raise HTTPException(status_code=400, detail="Missing offer_id, player_id or price_usd")

    if not BOT_TOKEN:
        raise HTTPException(status_code=500, detail="BOT_TOKEN is missing in environment variables")

    stars_amount = int(float(price_usd) * 50) + 1 

    title = f"Пополнение {offer_id.split('_')[0]} UC"
    description = f"Пополнение PUBG Mobile. Player ID: {player_id}"
    
    payload_id = str(uuid.uuid4())
    
    pending_orders[payload_id] = {
        "offer_id": offer_id,
        "player_id": player_id
    }

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/createInvoiceLink"
    payload = {
        "title": title,
        "description": description,
        "payload": payload_id, 
        "provider_token": "", 
        "currency": "XTR",    
        "prices": [{"label": title, "amount": stars_amount}]
    }

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(url, json=payload, timeout=10.0)
            response.raise_for_status()
            result = response.json()
            
            if not result.get("ok"):
                logger.error(f"Telegram API Error: {result}")
                raise HTTPException(status_code=500, detail=f"Telegram API Error: {result}")
                
            invoice_link = result.get("result")
            return JSONResponse(content={"ok": True, "invoice_link": invoice_link, "stars": stars_amount})
            
    except httpx.HTTPStatusError as e:
        logger.error(f"Telegram HTTP Error: {e.response.text}")
        raise HTTPException(status_code=502, detail=f"Telegram HTTP Error: {e.response.text}")
    except httpx.RequestError as e:
        logger.error(f"Telegram connection error: {e}")
        raise HTTPException(status_code=502, detail="Telegram connection error")

@app.post("/api/webhook")
async def telegram_webhook(request: Request):
    try:
        update = await request.json()
    except Exception:
        return {"ok": True}

    logger.info(f"Получен webhook: {update}")

    if "pre_checkout_query" in update:
        query_id = update["pre_checkout_query"]["id"]
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/answerPreCheckoutQuery"
        async with httpx.AsyncClient() as client:
            await client.post(url, json={"pre_checkout_query_id": query_id, "ok": True})
        return {"ok": True}

    if "message" in update and "successful_payment" in update["message"]:
        payment = update["message"]["successful_payment"]
        payload_id = payment.get("invoice_payload")
        
        order_data = pending_orders.pop(payload_id, None)
        
        if not order_data:
            logger.error(f"Заказ не найден в памяти: {payload_id}")
            return {"ok": True}

        offer_id = order_data["offer_id"]
        player_id = order_data["player_id"]
        
        logger.info(f"Оплата прошла! Отправляем заказ в FazerCards: {offer_id} для ID {player_id}")

        fz_url = "https://api.fzr.cards/api/v2/topups/order"
        headers = {
            "X-API-Key": FAZERCARDS_API_KEY,
            "Accept": "application/json",
            "Idempotency-Key": payload_id
        }
        
        fz_payload = {
            "category_id": "pubg_mobile_auto",
            "offer_id": offer_id,
            "fields": {"player_id": player_id}
        }

        try:
            async with httpx.AsyncClient() as client:
                fz_response = await client.post(fz_url, headers=headers, json=fz_payload, timeout=20.0)
                fz_result = fz_response.json()
                logger.info(f"Ответ от FazerCards: {fz_result}")
                
                chat_id = update["message"]["chat"]["id"]
                
                status = fz_result.get("status", "unknown")
                order_id = fz_result.get("order_id", "N/A")
                
                if fz_response.status_code == 200 and fz_result.get("ok"):
                    if status == "processing":
                        msg = f"✅ Оплата получена!\n\nЗаказ №{order_id} создан.\nПакет: {offer_id.split('_')[0]} UC\nPlayer ID: {player_id}\n\n⏳ UC придут в течение 1-5 минут."
                    elif status == "refund":
                        msg = f"⚠️ Оплата получена, но заказ №{order_id} был возвращён поставщиком. Возможно, указан неверный Player ID. Напиши в поддержку."
                    else:
                        msg = f"✅ Оплата получена!\nЗаказ №{order_id} создан. Статус: {status}"
                else:
                    msg = "⚠️ Оплата получена, но произошла ошибка при создании заказа. Обратитесь в поддержку."
                    logger.error(f"Ошибка FazerCards: {fz_result}")
                
                tg_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
                await client.post(tg_url, json={"chat_id": chat_id, "text": msg})
                
        except Exception as e:
            logger.error(f"Ошибка при отправке в FazerCards: {e}")

    return {"ok": True}

app.mount("/", StaticFiles(directory="static", html=True), name="static")
