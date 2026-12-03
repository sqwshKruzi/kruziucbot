import os
import httpx
import uuid
import logging
import math
import asyncio
import hashlib
import hmac
import json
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
CRYPTO_PAY_TOKEN = os.getenv("CRYPTO_PAY_TOKEN")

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

# --- БОТ ---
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

@app.post("/api/create-crypto-invoice")
async def create_crypto_invoice(request: Request):
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    offer_id = data.get("offer_id")
    player_id = data.get("player_id")
    price_rub = data.get("price_rub")

    if not offer_id or not player_id or not price_rub:
        raise HTTPException(status_code=400, detail="Missing fields")

    if not CRYPTO_PAY_TOKEN:
        raise HTTPException(status_code=500, detail="CRYPTO_PAY_TOKEN missing")

    payload_id = str(uuid.uuid4())
    await save_order(payload_id, offer_id, player_id)

    url = "https://pay.crypt.bot/api/createInvoice"
    headers = {"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN, "Content-Type": "application/json"}
    payload = {
        "currency_type": "fiat",
        "fiat": "RUB",
        "amount": str(price_rub),
        "accepted_assets": "USDT,TON",
        "description": f"Покупка {offer_id.split('_')[0]} UC для ID {player_id}",
        "payload": payload_id,
        "expires_in": 3600
    }

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(url, headers=headers, json=payload, timeout=10.0)
            response.raise_for_status()
            result = response.json()
            if not result.get("ok"):
                raise HTTPException(status_code=500, detail=f"Crypto API Error: {result}")
            invoice_url = result["result"]["bot_invoice_url"]
            return JSONResponse(content={"ok": True, "pay_url": invoice_url})
    except httpx.HTTPStatusError as e:
        raise HTTPException(status_code=502, detail="Crypto payment error")
    except Exception as e:
        raise HTTPException(status_code=502, detail="Connection error")

# --- ВЕБХУК ДЛЯ CRYPTO BOT ---
@app.post("/api/crypto-webhook")
async def crypto_webhook(request: Request):
    # Получаем сырое тело запроса для проверки подписи
    raw_body = await request.body()
    
    # Проверка подписи (обязательно для безопасности)
    signature = request.headers.get("crypto-pay-api-signature")
    if not signature or not CRYPTO_PAY_TOKEN:
        return JSONResponse(status_code=400, content={"ok": False})
    
    # Создаем секретный ключ из токена (по документации Crypto Bot)
    secret = hashlib.sha256(CRYPTO_PAY_TOKEN.encode()).digest()
    expected_sig = hmac.new(secret, raw_body, hashlib.sha256).hexdigest()
    
    if not hmac.compare_digest(expected_sig, signature):
        logger.warning("Неверная подпись вебхука Crypto Bot")
        return JSONResponse(status_code=400, content={"ok": False})
    
    try:
        update = json.loads(raw_body)
    except:
        return JSONResponse(status_code=400, content={"ok": False})
    
    # Обрабатываем только успешную оплату
    if update.get("update_type") == "invoice_paid":
        invoice = update.get("payload", {})
        payload_id = invoice.get("payload")
        status = invoice.get("status")
        
        if status != "paid":
            return {"ok": True}
        
        order_data = await get_order(payload_id)
        if not order_data:
            logger.error(f"Заказ не найден: {payload_id}")
            return {"ok": True}
        
        offer_id = order_data["offer_id"]
        player_id = order_data["player_id"]
        
        logger.info(f"Оплата криптой прошла! Отправляем заказ в FazerCards: {offer_id} для ID {player_id}")
        
        fz_url = "https://api.fzr.cards/api/v2/topups/order"
        headers = {"X-API-Key": FAZERCARDS_API_KEY, "Accept": "application/json", "Idempotency-Key": payload_id}
        fz_payload = {"category_id": "pubg_mobile_auto", "offer_id": offer_id, "fields": {"player_id": player_id}}
        
        try:
            async with httpx.AsyncClient() as client:
                fz_response = await client.post(fz_url, headers=headers, json=fz_payload, timeout=20.0)
                fz_result = fz_response.json()
                
                if fz_response.status_code == 200 and fz_result.get("ok"):
                    await update_order_status(payload_id, "processing")
                    logger.info(f"Заказ в FazerCards создан: {fz_result}")
                else:
                    await update_order_status(payload_id, "error")
                    logger.error(f"Ошибка FazerCards: {fz_result}")
        except Exception as e:
            logger.error(f"Ошибка при отправке в FazerCards: {e}")
    
    return {"ok": True}

app.mount("/", StaticFiles(directory="static", html=True), name="static")
