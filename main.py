import os
import httpx
import uuid
import logging
import math
import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy import Column, String, Integer, DateTime, select
from datetime import datetime

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN")
FAZERCARDS_API_KEY = os.getenv("FAZERCARDS_API_KEY")
DATABASE_URL = os.getenv("DATABASE_URL")
WEBAPP_URL = "https://kruziucbot.onrender.com"

# --- БАЗА ДАННЫХ ---
if DATABASE_URL:
    if DATABASE_URL.startswith("postgres://"):
        DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+asyncpg://", 1)
    elif DATABASE_URL.startswith("postgresql://"):
        DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)
    
    engine = create_async_engine(DATABASE_URL, echo=False)
    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    Base = declarative_base()

    class Order(Base):
        __tablename__ = "orders"
        id = Column(Integer, primary_key=True, autoincrement=True)
        payload_id = Column(String, unique=True, index=True)
        offer_id = Column(String)
        player_id = Column(String)
        status = Column(String, default="pending")
        created_at = Column(DateTime, default=datetime.utcnow)

    async def init_db():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.info("База данных подключена.")
else:
    async_session = None
    pending_orders = {}

async def save_order(payload_id, offer_id, player_id):
    if async_session:
        async with async_session() as session:
            new_order = Order(payload_id=payload_id, offer_id=offer_id, player_id=player_id)
            session.add(new_order)
            await session.commit()
    else:
        pending_orders[payload_id] = {"offer_id": offer_id, "player_id": player_id}

async def get_order(payload_id):
    if async_session:
        async with async_session() as session:
            result = await session.execute(select(Order).where(Order.payload_id == payload_id))
            order = result.scalar_one_or_none()
            if order:
                return {"offer_id": order.offer_id, "player_id": order.player_id}
            return None
    else:
        return pending_orders.get(payload_id)

async def update_order_status(payload_id, status):
    if async_session:
        async with async_session() as session:
            result = await session.execute(select(Order).where(Order.payload_id == payload_id))
            order = result.scalar_one_or_none()
            if order:
                order.status = status
                await session.commit()

# --- БОТ (ОПРОС СООБЩЕНИЙ) ---
async def poll_telegram():
    offset = 0
    while True:
        try:
            url = f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates?offset={offset}&timeout=30"
            async with httpx.AsyncClient() as client:
                res = await client.get(url, timeout=35.0)
                data = res.json()
                
                if data.get("ok") and data.get("result"):
                    for update in data["result"]:
                        offset = update["update_id"] + 1
                        
                        # Обработка команды /start
                        if "message" in update and "text" in update["message"]:
                            text = update["message"]["text"]
                            chat_id = update["message"]["chat"]["id"]
                            
                            if text == "/start":
                                markup = {
                                    "inline_keyboard": [
                                        [{"text": "🛒 Открыть магазин", "web_app": {"url": WEBAPP_URL}}]
                                    ]
                                }
                                await client.post(
                                    f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                                    json={"chat_id": chat_id, "text": "Добро пожаловать в KRUZI UC! Нажми кнопку ниже, чтобы открыть магазин:", "reply_markup": markup}
                                )
        except Exception as e:
            logger.error(f"Ошибка в боте: {e}")
            await asyncio.sleep(5)

# --- ЗАПУСК СЕРВЕРА ---
@asynccontextmanager
async def lifespan(app: FastAPI):
    # При запуске сервера запускаем базу и бота
    if DATABASE_URL:
        await init_db()
    asyncio.create_task(poll_telegram())
    yield

app = FastAPI(lifespan=lifespan)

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
                if "_uc" in offer_id or "prime" in offer_id or "wow" in offer_id or "pack" in offer_id or "elite_pass" in offer_id or "first_purchase" in offer_id:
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

    url = "https://api.fzr.cards/api/v2/topups/validate-id"
    headers = {"X-API-Key": FAZERCARDS_API_KEY, "Accept": "application/json"}
    payload = {"category_id": "pubg_mobile", "fields": {"player_id": player_id}}

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(url, headers=headers, json=payload, timeout=10.0)
            response.raise_for_status()
            result = response.json()
            
            if result.get("ok"):
                nickname = result.get("nickname") or result.get("name") or result.get("player_name") or result.get("data", {}).get("nickname") or result.get("data", {}).get("name")
                return JSONResponse(content={"ok": True, "nickname": nickname})
            else:
                return JSONResponse(content={"ok": False, "error": result.get("error", "ID не найден")}, status_code=400)
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 400:
            return JSONResponse(content={"ok": False, "error": "Неверный ID"}, status_code=400)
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
        raise HTTPException(status_code=400, detail="Missing fields")

    raw_stars = float(price_usd) * 120
    stars_amount = math.ceil(raw_stars / 10) * 10 
    
    title = f"Пополнение {offer_id.split('_')[0]} UC"
    description = f"Player ID: {player_id}"
    payload_id = str(uuid.uuid4())
    
    await save_order(payload_id, offer_id, player_id)

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/createInvoiceLink"
    payload = {
        "title": title, "description": description, "payload": payload_id, 
        "provider_token": "", "currency": "XTR",    
        "prices": [{"label": title, "amount": stars_amount}]
    }

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(url, json=payload, timeout=10.0)
            response.raise_for_status()
            result = response.json()
            if not result.get("ok"):
                raise HTTPException(status_code=500, detail=f"Telegram API Error: {result}")
            return JSONResponse(content={"ok": True, "invoice_link": result.get("result"), "stars": stars_amount})
    except httpx.HTTPStatusError as e:
        raise HTTPException(status_code=502, detail=f"Telegram HTTP Error: {e.response.text}")
    except httpx.RequestError:
        raise HTTPException(status_code=502, detail="Telegram connection error")

@app.post("/api/webhook")
async def telegram_webhook(request: Request):
    try:
        update = await request.json()
    except Exception:
        return {"ok": True}

    if "pre_checkout_query" in update:
        query_id = update["pre_checkout_query"]["id"]
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/answerPreCheckoutQuery"
        async with httpx.AsyncClient() as client:
            await client.post(url, json={"pre_checkout_query_id": query_id, "ok": True})
        return {"ok": True}

    if "message" in update and "successful_payment" in update["message"]:
        payment = update["message"]["successful_payment"]
        payload_id = payment.get("invoice_payload")
        order_data = await get_order(payload_id)
        
        if not order_data:
            return {"ok": True}

        offer_id = order_data["offer_id"]
        player_id = order_data["player_id"]
        
        fz_url = "https://api.fzr.cards/api/v2/topups/order"
        headers = {"X-API-Key": FAZERCARDS_API_KEY, "Accept": "application/json", "Idempotency-Key": payload_id}
        fz_payload = {"category_id": "pubg_mobile_auto", "offer_id": offer_id, "fields": {"player_id": player_id}}

        try:
            async with httpx.AsyncClient() as client:
                fz_response = await client.post(fz_url, headers=headers, json=fz_payload, timeout=20.0)
                fz_result = fz_response.json()
                
                chat_id = update["message"]["chat"]["id"]
                status = fz_result.get("status", "unknown")
                order_id = fz_result.get("order_id", "N/A")
                
                if fz_response.status_code == 200 and fz_result.get("ok"):
                    if status == "processing":
                        msg = f"✅ Оплата получена!\n\nЗаказ №{order_id} создан.\nПакет: {offer_id.split('_')[0]} UC\nPlayer ID: {player_id}\n\n⏳ UC придут в течение 1-5 минут."
                        await update_order_status(payload_id, "processing")
                    elif status == "refund":
                        msg = f"⚠️ Заказ №{order_id} возвращён поставщиком."
                        await update_order_status(payload_id, "refund")
                    else:
                        msg = f"✅ Оплата получена!\nЗаказ №{order_id} создан. Статус: {status}"
                        await update_order_status(payload_id, status)
                else:
                    msg = "⚠️ Ошибка при создании заказа."
                    await update_order_status(payload_id, "error")
                
                tg_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
                await client.post(tg_url, json={"chat_id": chat_id, "text": msg})
        except Exception:
            pass

    return {"ok": True}

app.mount("/", StaticFiles(directory="static", html=True), name="static")
