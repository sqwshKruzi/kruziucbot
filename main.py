import os
import httpx
import uuid
import logging
import math
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy import Column, String, Integer, DateTime, select

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN")
FAZERCARDS_API_KEY = os.getenv("FAZERCARDS_API_KEY")
DATABASE_URL = os.getenv("DATABASE_URL")
CRYPTO_PAY_TOKEN = os.getenv("CRYPTO_PAY_TOKEN") # НОВЫЙ ТОКЕН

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

# --- БОТ (ОПРОС) ---
async def poll_telegram():
    offset = 0
    async with httpx.AsyncClient() as client:
        while True:
            try:
                url = f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates?offset={offset}&timeout=30"
                res = await client.get(url, timeout=35.0)
                data = res.json()
                if data.get("ok") and data.get("result"):
                    for update in data["result"]:
                        offset = update["update_id"] + 1
                        if "message" in update and "text" in update["message"]:
                            text = update["message"]["text"]
                            chat_id = update["message"]["chat"]["id"]
                            if text == "/start":
                                markup = {"inline_keyboard": [[{"text": "🛒 Открыть магазин", "web_app": {"url": "https://kruziucbot.onrender.com"}}]]}
                                await client.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage", json={"chat_id": chat_id, "text": "Добро пожаловать в KRUZI UC!", "reply_markup": markup})
            except Exception as e:
                logger.error(f"Ошибка в боте: {e}")
                await asyncio.sleep(5)

@asynccontextmanager
async def lifespan(app: FastAPI):
    if DATABASE_URL:
        await init_db()
    asyncio.create_task(poll_telegram())
    yield

app = FastAPI(lifespan=lifespan)

@app.get("/health")
async def health(): return {"status": "ok"}

@app.get("/api/catalog")
async def get_catalog():
    key = os.getenv("FAZERCARDS_API_KEY")
    if not key: raise HTTPException(status_code=500, detail="API key missing")
    try:
        response = httpx.get("https://api.fzr.cards/api/v2/topups/offers", headers={"X-API-Key": key}, params={"category_id": "pubg_mobile_auto"}, timeout=20.0)
        response.raise_for_status()
        data = response.json()
        if data.get("ok") and data.get("offers"):
            data["offers"] = [o for o in data["offers"] if any(x in o.get("offer_id", "") for x in ["_uc", "prime", "wow", "pack", "elite_pass", "first_purchase"])]
        return data
    except Exception as e: raise HTTPException(status_code=502, detail=str(e))

@app.post("/api/validate-player")
async def validate_player(request: Request):
    data = await request.json()
    player_id = data.get("player_id")
    if not player_id: raise HTTPException(status_code=400)
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post("https://api.fzr.cards/api/v2/topups/validate-id", headers={"X-API-Key": FAZERCARDS_API_KEY}, json={"category_id": "pubg_mobile", "fields": {"player_id": player_id}}, timeout=10.0)
            result = response.json()
            if result.get("ok"):
                return {"ok": True, "nickname": result.get("nickname")}
            return JSONResponse(status_code=400, content={"ok": False})
    except: raise HTTPException(status_code=502)

# --- НОВЫЙ ЭНДПОИНТ ДЛЯ CRYPTO PAY ---
@app.post("/api/create-crypto-invoice")
async def create_crypto_invoice(request: Request):
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    offer_id = data.get("offer_id")
    player_id = data.get("player_id")
    price_rub = data.get("price_rub") # Получаем цену в рублях

    if not offer_id or not player_id or not price_rub:
        raise HTTPException(status_code=400, detail="Missing fields")

    if not CRYPTO_PAY_TOKEN:
        raise HTTPException(status_code=500, detail="CRYPTO_PAY_TOKEN missing")

    # Создаем уникальный ID заказа
    payload_id = str(uuid.uuid4())
    
    # Сохраняем заказ в БД (как обычно)
    await save_order(payload_id, offer_id, player_id)

    # Отправляем запрос в Crypto Bot API
    # Мы указываем цену в рублях (fiat), а Crypto Bot сам конвертирует в USDT/TON по курсу
    url = "https://pay.crypt.bot/api/createInvoice"
    headers = {
        "Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN,
        "Content-Type": "application/json"
    }
    payload = {
        "currency_type": "fiat",
        "fiat": "RUB",
        "amount": str(price_rub),
        "accepted_assets": "USDT,TON", # Можно добавить BTC, но лучше начать с этих
        "description": f"Покупка {offer_id.split('_')[0]} UC для ID {player_id}",
        "payload": payload_id,
        "expires_in": 3600 # Счет действителен 1 час
    }

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(url, headers=headers, json=payload, timeout=10.0)
            response.raise_for_status()
            result = response.json()

            if not result.get("ok"):
                raise HTTPException(status_code=500, detail=f"Crypto API Error: {result}")

            # Возвращаем ссылку на оплату
            invoice_url = result["result"]["bot_invoice_url"]
            return JSONResponse(content={"ok": True, "pay_url": invoice_url})

    except httpx.HTTPStatusError as e:
        logger.error(f"Crypto HTTP Error: {e.response.text}")
        raise HTTPException(status_code=502, detail="Crypto payment error")
    except Exception as e:
        logger.error(f"Crypto Error: {e}")
        raise HTTPException(status_code=502, detail="Connection error")

# Эндпоинт для вебхука Crypto Pay (пока не используем, но нужен для автоматизации)
@app.post("/api/crypto-webhook")
async def crypto_webhook(request: Request):
    # В будущем здесь будем проверять подпись и отправлять заказ в FazerCards
    return {"ok": True}

app.mount("/", StaticFiles(directory="static", html=True), name="static")
