import os
import json
import uuid
import hmac
import hashlib
import logging
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal, ROUND_CEILING

import httpx
from fastapi import FastAPI, HTTPException, Request, Depends
from fastapi.responses import JSONResponse, FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Column, DateTime, Integer, String, Numeric, select, update, func, desc
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import declarative_base, sessionmaker

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("kruziuc")

BOT_TOKEN = os.getenv("BOT_TOKEN")
FAZERCARDS_API_KEY = os.getenv("FAZERCARDS_API_KEY")
FAZER_WEBHOOK_SECRET = os.getenv("FAZER_WEBHOOK_SECRET")
DATABASE_URL = os.getenv("DATABASE_URL")
CRYPTO_PAY_TOKEN = os.getenv("CRYPTO_PAY_TOKEN")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD")
admin_security = HTTPBasic()

FAZER_BASE = "https://api.fzr.cards/api/v2"
CRYPTO_BASE = "https://pay.crypt.bot/api"
PUBG_CATEGORY = "pubg_mobile_auto"
VALIDATE_CATEGORY = "pubg_mobile"
USD_TO_RUB = Decimal("84.5")
MARKUP = Decimal("1.05")

if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is required; in-memory orders are unsafe for payments.")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+asyncpg://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)

engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)
Session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
Base = declarative_base()

class Order(Base):
    __tablename__ = "orders"
    id = Column(Integer, primary_key=True)
    payload_id = Column(String(36), unique=True, index=True, nullable=False)
    offer_id = Column(String, nullable=False)
    player_id = Column(String, nullable=False)
    player_name = Column(String, nullable=True)
    amount_rub = Column(Integer, nullable=False)
    invoice_id = Column(String, nullable=True, unique=True)
    status = Column(String, nullable=False, default="pending")
    fazer_order_id = Column(String, nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class WebhookEvent(Base):
    __tablename__ = "fazercards_webhook_events"
    id = Column(Integer, primary_key=True)
    event_id = Column(String, unique=True, index=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Safe additive migration for existing installations.
        await conn.exec_driver_sql("ALTER TABLE orders ADD COLUMN IF NOT EXISTS player_name VARCHAR")
        await conn.exec_driver_sql("ALTER TABLE orders ADD COLUMN IF NOT EXISTS amount_rub INTEGER")
        await conn.exec_driver_sql("ALTER TABLE orders ADD COLUMN IF NOT EXISTS invoice_id VARCHAR")
        await conn.exec_driver_sql("ALTER TABLE orders ADD COLUMN IF NOT EXISTS fazer_order_id VARCHAR")
        await conn.exec_driver_sql("ALTER TABLE orders ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP")
        await conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS ix_orders_invoice_id ON orders (invoice_id)")
        await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_orders_fazer_order_id ON orders (fazer_order_id)")

def rub_price(price_usd):
    value = Decimal(str(price_usd)) * MARKUP * USD_TO_RUB
    # Match the existing storefront rounding: round up to next 10, minus 1.
    step = Decimal("10") if value < Decimal("1000") else Decimal("100")
    rounded = (value / step).to_integral_value(rounding=ROUND_CEILING) * step - 1
    return max(1, int(rounded))

async def fazer_get_offers():
    if not FAZERCARDS_API_KEY:
        raise HTTPException(500, "FAZERCARDS_API_KEY is missing")
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(
            f"{FAZER_BASE}/topups/offers",
            headers={"X-API-Key": FAZERCARDS_API_KEY},
            params={"category_id": PUBG_CATEGORY},
        )
        response.raise_for_status()
        data = response.json()
    if not data.get("ok") or not isinstance(data.get("offers"), list):
        raise HTTPException(502, "Could not load FazerCards offers")
    return data["offers"]

async def get_offer(offer_id):
    offers = await fazer_get_offers()
    for offer in offers:
        if str(offer.get("offer_id")) == str(offer_id):
            return offer
    raise HTTPException(400, "Unknown or unavailable offer")

TELEGRAM_POLL_LOCK_ID = 724193857201  # PostgreSQL advisory lock: one poller per bot deployment


async def _telegram_updates_loop():
    """Run long polling while this process owns the PostgreSQL advisory lock."""
    offset = 0
    async with httpx.AsyncClient(timeout=35) as client:
        while True:
            try:
                response = await client.get(
                    f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates",
                    params={"offset": offset, "timeout": 30},
                )
                if response.status_code == 409:
                    logger.error(
                        "Telegram 409: a Telegram webhook or another poller outside this deployment is active. "
                        "The database lock prevents duplicate pollers within this deployment."
                    )
                    await asyncio.sleep(10)
                    continue
                response.raise_for_status()
                result = response.json()
                if not result.get("ok"):
                    logger.error("Telegram getUpdates returned ok=false: %s", result)
                    await asyncio.sleep(5)
                    continue
                for update_item in result.get("result", []):
                    offset = update_item["update_id"] + 1
                    message = update_item.get("message", {})
                    text = message.get("text", "")
                    chat_id = message.get("chat", {}).get("id")
                    if text == "/start" and chat_id:
                        markup = {
                            "inline_keyboard": [[{
                                "text": "🛒 Открыть магазин",
                                "web_app": {"url": "https://kruziucbot.onrender.com"},
                            }]]
                        }
                        await client.post(
                            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                            json={
                                "chat_id": chat_id,
                                "text": "Добро пожаловать в KRUZI UC!",
                                "reply_markup": markup,
                            },
                        )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Telegram polling error")
                await asyncio.sleep(5)


async def poll_telegram():
    if not BOT_TOKEN:
        logger.warning("BOT_TOKEN missing; Telegram polling disabled")
        return

    # The PostgreSQL session-level advisory lock ensures that only one Render
    # instance/worker using this DATABASE_URL can poll this bot at a time.
    while True:
        try:
            async with engine.connect() as lock_conn:
                lock_result = await lock_conn.exec_driver_sql(
                    f"SELECT pg_try_advisory_lock({TELEGRAM_POLL_LOCK_ID})"
                )
                lock_acquired = bool(lock_result.scalar())
                if not lock_acquired:
                    logger.warning(
                        "Another KRUZI UC instance owns the Telegram polling lock; "
                        "this instance will retry in 15 seconds."
                    )
                else:
                    logger.info("Telegram polling lock acquired")
                    try:
                        # Remove any old Telegram Bot API webhook before getUpdates.
                        # This does NOT affect Crypto Pay or FazerCards webhooks.
                        async with httpx.AsyncClient(timeout=20) as client:
                            response = await client.post(
                                f"https://api.telegram.org/bot{BOT_TOKEN}/deleteWebhook",
                                params={"drop_pending_updates": "false"},
                            )
                            response.raise_for_status()
                            webhook_result = response.json()
                        if not webhook_result.get("ok"):
                            logger.error(
                                "Telegram deleteWebhook failed: %s",
                                webhook_result.get("description", "unknown Telegram API error"),
                            )
                        else:
                            logger.info(
                                "Telegram Bot API webhook removed; starting getUpdates polling"
                            )
                            await _telegram_updates_loop()
                    finally:
                        try:
                            await lock_conn.exec_driver_sql(
                                f"SELECT pg_advisory_unlock({TELEGRAM_POLL_LOCK_ID})"
                            )
                            logger.info("Telegram polling lock released")
                        except Exception:
                            logger.exception("Could not release Telegram polling lock cleanly")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Telegram polling supervisor error")
        await asyncio.sleep(15)

@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    task = asyncio.create_task(poll_telegram())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    await engine.dispose()

app = FastAPI(lifespan=lifespan)

@app.get("/health")
async def health():
    async with engine.connect() as conn:
        await conn.exec_driver_sql("SELECT 1")
    return {"status": "ok", "database": "connected"}

@app.get("/api/catalog")
async def catalog():
    offers = await fazer_get_offers()
    allowed = ("_uc", "prime", "wow", "pack", "elite_pass", "first_purchase")
    filtered = [o for o in offers if any(x in str(o.get("offer_id", "")) for x in allowed)]
    return {"ok": True, "offers": filtered}

@app.post("/api/validate-player")
async def validate_player(request: Request):
    data = await request.json()
    player_id = str(data.get("player_id", "")).strip()
    if not player_id or not player_id.isdigit() or not 6 <= len(player_id) <= 15:
        raise HTTPException(400, "Invalid PUBG Player ID")
    if not FAZERCARDS_API_KEY:
        raise HTTPException(500, "FAZERCARDS_API_KEY is missing")
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(
            f"{FAZER_BASE}/topups/validate-id",
            headers={"X-API-Key": FAZERCARDS_API_KEY},
            json={"category_id": VALIDATE_CATEGORY, "fields": {"player_id": player_id}},
        )
        response.raise_for_status()
        result = response.json()
    valid = bool(result.get("ok") and result.get("valid", result.get("ok")))
    # Current FazerCards API returns player_name; older integrations used nickname/name.
    player_name = result.get("player_name") or result.get("nickname") or result.get("name")
    if not valid:
        return JSONResponse(status_code=400, content={"ok": False, "error": result.get("message") or "ID не найден"})
    return {"ok": True, "nickname": player_name, "player_name": player_name}

@app.post("/api/create-crypto-invoice")
async def create_crypto_invoice(request: Request):
    if not CRYPTO_PAY_TOKEN:
        raise HTTPException(500, "CRYPTO_PAY_TOKEN is missing")
    data = await request.json()
    offer_id = str(data.get("offer_id", "")).strip()
    player_id = str(data.get("player_id", "")).strip()
    if not offer_id or not player_id:
        raise HTTPException(400, "Missing offer_id or player_id")
    if not player_id.isdigit():
        raise HTTPException(400, "Invalid player_id")

    offer = await get_offer(offer_id)
    if offer.get("price_usd") is None:
        raise HTTPException(502, "Offer has no price_usd; cannot safely price invoice")
    amount = rub_price(offer["price_usd"])

    payload_id = str(uuid.uuid4())
    async with Session() as session:
        session.add(Order(payload_id=payload_id, offer_id=offer_id, player_id=player_id,
                          amount_rub=amount, status="creating_invoice"))
        await session.commit()

    payload = {
        "currency_type": "fiat",
        "fiat": "RUB",
        "amount": str(amount),
        "accepted_assets": "USDT,TON",
        "description": f"KRUZI UC: {offer.get('name', offer_id)}",
        "payload": payload_id,
        "expires_in": 3600,
    }
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                f"{CRYPTO_BASE}/createInvoice",
                headers={"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN},
                json=payload,
            )
            response.raise_for_status()
            result = response.json()
        if not result.get("ok"):
            raise RuntimeError("Crypto Pay returned ok=false")
        invoice = result["result"]
        async with Session() as session:
            order = await session.scalar(select(Order).where(Order.payload_id == payload_id))
            order.invoice_id = str(invoice["invoice_id"])
            order.status = "pending"
            await session.commit()
        return {"ok": True, "pay_url": invoice["bot_invoice_url"]}
    except Exception:
        async with Session() as session:
            order = await session.scalar(select(Order).where(Order.payload_id == payload_id))
            if order:
                order.status = "invoice_error"
                await session.commit()
        logger.exception("Could not create Crypto Pay invoice")
        raise HTTPException(502, "Could not create payment invoice")

@app.post("/api/crypto-webhook")
async def crypto_webhook(request: Request):
    raw = await request.body()
    signature = request.headers.get("crypto-pay-api-signature", "")
    if not CRYPTO_PAY_TOKEN or not signature:
        raise HTTPException(401, "Missing webhook signature")
    secret = hashlib.sha256(CRYPTO_PAY_TOKEN.encode()).digest()
    expected = hmac.new(secret, raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(401, "Invalid webhook signature")
    try:
        update_data = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(400, "Invalid JSON")
    if update_data.get("update_type") != "invoice_paid":
        return {"ok": True}
    invoice = update_data.get("payload") or {}
    if invoice.get("status") != "paid":
        return {"ok": True}
    payload_id = str(invoice.get("payload") or "")
    invoice_id = str(invoice.get("invoice_id") or "")
    try:
        paid_amount = Decimal(str(invoice.get("amount")))
    except Exception:
        raise HTTPException(400, "Invalid paid amount")
    if invoice.get("fiat") != "RUB":
        raise HTTPException(400, "Unexpected currency")

    # Atomically claim this order so webhook retries cannot submit it twice.
    async with Session() as session:
        order = await session.scalar(select(Order).where(Order.payload_id == payload_id))
        if not order:
            logger.error("Crypto webhook for unknown order payload")
            return {"ok": True}
        if order.invoice_id != invoice_id or paid_amount != Decimal(order.amount_rub):
            logger.error("Crypto invoice details do not match saved order")
            raise HTTPException(400, "Invoice mismatch")
        result = await session.execute(
            update(Order).where(Order.payload_id == payload_id, Order.status == "pending")
            .values(status="submitting_to_fazer", updated_at=datetime.utcnow())
        )
        await session.commit()
        claimed = result.rowcount == 1
    if not claimed:
        return {"ok": True}

    try:
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.post(
                f"{FAZER_BASE}/topups/order",
                headers={"X-API-Key": FAZERCARDS_API_KEY, "Idempotency-Key": payload_id,
                         "Content-Type": "application/json"},
                json={"category_id": PUBG_CATEGORY, "offer_id": order.offer_id,
                      "fields": {"player_id": order.player_id}},
            )
            response.raise_for_status()
            result = response.json()
        if not result.get("ok"):
            raise RuntimeError("FazerCards order response was not ok")
        fz_order = result.get("order") or {}
        async with Session() as session:
            saved = await session.scalar(select(Order).where(Order.payload_id == payload_id))
            saved.fazer_order_id = str(fz_order.get("id") or "")
            saved.status = str(fz_order.get("status") or "processing")
            await session.commit()
        logger.info("FazerCards order accepted; status=%s", fz_order.get("status"))
    except Exception:
        logger.exception("FazerCards submission failed; order requires reconciliation")
        async with Session() as session:
            saved = await session.scalar(select(Order).where(Order.payload_id == payload_id))
            if saved:
                saved.status = "supplier_submission_unknown"
                await session.commit()
        # Acknowledge only after recording uncertainty; never blindly resubmit with a new key.
    return {"ok": True}

@app.post("/api/fazercards-webhook")
async def fazercards_webhook(request: Request):
    if not FAZER_WEBHOOK_SECRET:
        raise HTTPException(503, "FAZER_WEBHOOK_SECRET is not configured")
    raw = await request.body()
    signature = request.headers.get("x-webhook-signature", "")
    expected = "sha256=" + hmac.new(FAZER_WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(401, "Invalid FazerCards webhook signature")
    try:
        event = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(400, "Invalid JSON")
    event_id = str(event.get("event_id") or "")
    data = event.get("data") or {}
    order_id = str(data.get("order_id") or "")
    status = str(data.get("status") or "")
    if not event_id:
        raise HTTPException(400, "Missing event_id")

    async with Session() as session:
        existing = await session.scalar(select(WebhookEvent).where(WebhookEvent.event_id == event_id))
        if existing:
            return {"ok": True}
        session.add(WebhookEvent(event_id=event_id))
        if order_id and status:
            order = await session.scalar(select(Order).where(Order.fazer_order_id == order_id))
            if order:
                if status in ("completed", "failed", "refund", "processing"):
                    order.status = status
                    order.updated_at = datetime.utcnow()
        await session.commit()
    logger.info("FazerCards webhook received: event=%s status=%s", event.get("event"), status)
    return {"ok": True}



def require_admin(credentials: HTTPBasicCredentials = Depends(admin_security)):
    """Protect admin page and APIs with HTTP Basic authentication."""
    expected_password = ADMIN_PASSWORD or ""
    username_ok = hmac.compare_digest(credentials.username.encode("utf-8"), b"admin")
    password_ok = hmac.compare_digest(credentials.password.encode("utf-8"), expected_password.encode("utf-8"))
    if not ADMIN_PASSWORD or not (username_ok and password_ok):
        from fastapi import Response
        raise HTTPException(
            status_code=401,
            detail="Invalid admin credentials",
            headers={"WWW-Authenticate": 'Basic realm="KRUZI UC Admin"'},
        )
    return True


@app.get("/admin")
async def admin_page(_: bool = Depends(require_admin)):
    return FileResponse("static/admin.html")


@app.get("/api/admin/orders")
async def admin_orders(
    q: str = "",
    status: str = "",
    limit: int = 100,
    offset: int = 0,
    _: bool = Depends(require_admin),
):
    limit = max(1, min(limit, 250))
    offset = max(0, offset)
    async with Session() as session:
        stmt = select(Order)
        if q.strip():
            term = f"%{q.strip()}%"
            conditions = [
                Order.player_id.ilike(term),
                Order.player_name.ilike(term),
                Order.payload_id.ilike(term),
                Order.invoice_id.ilike(term),
                Order.fazer_order_id.ilike(term),
            ]
            if q.strip().isdigit():
                conditions.append(Order.id == int(q.strip()))
            from sqlalchemy import or_
            stmt = stmt.where(or_(*conditions))
        if status.strip():
            stmt = stmt.where(Order.status == status.strip())
        total_stmt = select(func.count()).select_from(stmt.subquery())
        total = await session.scalar(total_stmt)
        rows = (await session.scalars(
            stmt.order_by(desc(Order.created_at), desc(Order.id)).limit(limit).offset(offset)
        )).all()
        return {
            "ok": True,
            "total": total or 0,
            "orders": [
                {
                    "id": row.id,
                    "payload_id": row.payload_id,
                    "offer_id": row.offer_id,
                    "player_id": row.player_id,
                    "player_name": row.player_name,
                    "amount_rub": row.amount_rub,
                    "status": row.status,
                    "invoice_id": row.invoice_id,
                    "fazer_order_id": row.fazer_order_id,
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                    "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                }
                for row in rows
            ],
        }


@app.get("/api/admin/stats")
async def admin_stats(_: bool = Depends(require_admin)):
    async with Session() as session:
        total = await session.scalar(select(func.count()).select_from(Order)) or 0
        delivered = await session.scalar(
            select(func.count()).select_from(Order).where(Order.status.in_(("completed", "delivered")))
        ) or 0
        pending = await session.scalar(
            select(func.count()).select_from(Order).where(
                Order.status.in_(("pending", "creating_invoice", "submitting_to_fazer", "processing",
                                  "supplier_submission_unknown"))
            )
        ) or 0
        paid_revenue = await session.scalar(
            select(func.coalesce(func.sum(Order.amount_rub), 0)).where(
                Order.status.in_(("submitting_to_fazer", "processing", "completed", "delivered",
                                  "supplier_submission_unknown"))
            )
        ) or 0
        return {
            "ok": True,
            "total_orders": total,
            "delivered_orders": delivered,
            "pending_orders": pending,
            "paid_revenue_rub": int(paid_revenue),
        }


app.mount("/", StaticFiles(directory="static", html=True), name="static")
