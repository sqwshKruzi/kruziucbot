import os
import json
import uuid
import hmac
import hashlib
import html as html_lib
import logging
import asyncio
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING

import httpx
from fastapi import FastAPI, HTTPException, Request, Depends
from fastapi.responses import JSONResponse, FileResponse, HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Column, DateTime, Integer, String, Numeric, Text, select, update, func, desc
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
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "https://kruziucbot.onrender.com").rstrip("/")
REVIEW_PUBLIC_CHANNEL = os.getenv("REVIEW_PUBLIC_CHANNEL", "@kruzistore_reviews")
admin_security = HTTPBasic()

FAZER_BASE = "https://api.fzr.cards/api/v2"
CRYPTO_BASE = "https://pay.crypt.bot/api"
PUBG_CATEGORY = "pubg_mobile_auto"
VALIDATE_CATEGORY = "pubg_mobile"
USD_TO_RUB = Decimal("84")
MARKUP = Decimal("1.05")

# Supplier costs supplied by the shop owner (USD per item).
# The matching uses FazerCards offer name; unknown products are reported as uncosted.
SUPPLIER_COSTS_USD = {
    "weekly deal pack 1": "0.88",
    "first purchase pack": "0.89",
    "prime 1 month": "0.89",
    "60 uc": "0.89",
    "60 wow coins": "0.90",
    "weekly mythic emblem value pack": "2.64",
    "weekly deal pack 2": "2.64",
    "upgradable firearm materials pack": "2.66",
    "mythic emblem pack": "4.42",
    "325 uc": "4.48",
    "325 wow coins": "4.63",
    "prime 6 months": "5.32",
    "elite pass lv1 50": "5.34",
    "prime plus 1 month": "8.87",
    "660 uc": "8.96",
    "660 wow coins": "9.27",
    "prime 12 months": "10.64",
    "elite pass lv1 100": "10.77",
    "1800 uc": "22.40",
    "1800 wow coins": "23.17",
    "elite pass plus lv1 100": "26.01",
    "3850 uc": "44.76",
    "3850 wow coins": "46.36",
    "prime plus 6 months": "52.39",
    "8100 uc": "89.34",
    "8100 wow coins": "92.73",
    "prime plus 12 months": "105.79"
}
CRYPTO_FEE_RATE = Decimal("0.03")

def normalize_product_name(value):
    import re
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()

def supplier_cost_for_offer(offer):
    candidates = [
        normalize_product_name(offer.get("name")),
        normalize_product_name(offer.get("title")),
        normalize_product_name(offer.get("offer_id")),
    ]
    for candidate in candidates:
        if candidate and candidate in SUPPLIER_COSTS_USD:
            return Decimal(SUPPLIER_COSTS_USD[candidate])
    # Match exact known product label inside a longer supplier title/offer id.
    for candidate in candidates:
        if not candidate:
            continue
        for label, cost in SUPPLIER_COSTS_USD.items():
            if label in candidate or candidate in label:
                return Decimal(cost)
    return None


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
    product_name = Column(String, nullable=True)
    supplier_cost_usd = Column(Numeric(10, 2), nullable=True)
    invoice_id = Column(String, nullable=True, unique=True)
    status = Column(String, nullable=False, default="pending")
    fazer_order_id = Column(String, nullable=True, index=True)
    user_id = Column(Integer, nullable=True, index=True)
    pay_url = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class CustomerAccount(Base):
    __tablename__ = "customer_accounts"
    id = Column(Integer, primary_key=True)
    telegram_id = Column(String(32), unique=True, index=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

class AccountSession(Base):
    __tablename__ = "account_sessions"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, nullable=False, index=True)
    token_hash = Column(String(64), unique=True, index=True, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

class WebhookEvent(Base):
    __tablename__ = "fazercards_webhook_events"
    id = Column(Integer, primary_key=True)
    event_id = Column(String, unique=True, index=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

class AppSetting(Base):
    __tablename__ = "app_settings"
    id = Column(Integer, primary_key=True)
    key = Column(String(100), unique=True, index=True, nullable=False)
    value = Column(String(255), nullable=False)

class OrderReview(Base):
    __tablename__ = "order_reviews"
    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, unique=True, index=True, nullable=False)
    rating = Column(Integer, nullable=False)
    comment = Column(Text, nullable=True)
    status = Column(String(20), nullable=False, default="pending")
    moderation_message_id = Column(Integer, nullable=True)
    public_message_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Safe additive migration for existing installations.
        await conn.exec_driver_sql("ALTER TABLE orders ADD COLUMN IF NOT EXISTS player_name VARCHAR")
        await conn.exec_driver_sql("ALTER TABLE orders ADD COLUMN IF NOT EXISTS amount_rub INTEGER")
        await conn.exec_driver_sql("ALTER TABLE orders ADD COLUMN IF NOT EXISTS product_name VARCHAR")
        await conn.exec_driver_sql("ALTER TABLE orders ADD COLUMN IF NOT EXISTS supplier_cost_usd NUMERIC(10, 2)")
        await conn.exec_driver_sql("ALTER TABLE orders ADD COLUMN IF NOT EXISTS invoice_id VARCHAR")
        await conn.exec_driver_sql("ALTER TABLE orders ADD COLUMN IF NOT EXISTS fazer_order_id VARCHAR")
        await conn.exec_driver_sql("ALTER TABLE orders ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP")
        await conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS ix_orders_invoice_id ON orders (invoice_id)")
        await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_orders_fazer_order_id ON orders (fazer_order_id)")
        await conn.exec_driver_sql("ALTER TABLE orders ADD COLUMN IF NOT EXISTS user_id INTEGER")
        await conn.exec_driver_sql("ALTER TABLE orders ADD COLUMN IF NOT EXISTS pay_url VARCHAR")
        await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_orders_user_id ON orders (user_id)")



def token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def clean_guest_payloads(values):
    cleaned = []
    for value in (values or [])[:50]:
        try:
            cleaned.append(str(uuid.UUID(str(value))))
        except (ValueError, TypeError, AttributeError):
            continue
    return list(dict.fromkeys(cleaned))

async def link_guest_orders(session, user_id, payload_ids):
    ids = clean_guest_payloads(payload_ids)
    if ids:
        await session.execute(update(Order).where(
            Order.payload_id.in_(ids),
            (Order.user_id.is_(None) | (Order.user_id == user_id))
        ).values(user_id=user_id))

def set_customer_cookie(response, token):
    response.set_cookie("kruzi_customer_session", token, max_age=60*60*24*30,
                        httponly=True, secure=True, samesite="lax", path="/")

async def current_customer_id(request):
    token = request.cookies.get("kruzi_customer_session", "")
    if not token or len(token) > 200:
        return None
    async with Session() as session:
        record = await session.scalar(select(AccountSession).where(
            AccountSession.token_hash == token_hash(token),
            AccountSession.expires_at > datetime.utcnow()
        ))
        return record.user_id if record else None

async def create_customer_session(session, user_id):
    token = secrets.token_urlsafe(40)
    session.add(AccountSession(user_id=user_id, token_hash=token_hash(token),
                               expires_at=datetime.utcnow()+timedelta(days=30)))
    return token

def verify_telegram_login_widget(auth):
    if not BOT_TOKEN:
        return False
    supplied_hash = str(auth.get("hash", ""))
    fields = {k: str(v) for k, v in auth.items() if k not in ("hash", "payload_ids") and v is not None}
    check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret_key = hashlib.sha256(BOT_TOKEN.encode("utf-8")).digest()
    expected = hmac.new(secret_key, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    try:
        auth_date = int(auth.get("auth_date", 0))
    except (TypeError, ValueError):
        return False
    return bool(supplied_hash and hmac.compare_digest(expected, supplied_hash)
                and 0 <= datetime.utcnow().timestamp()-auth_date <= 600)

def verify_telegram_webapp(init_data):
    if not BOT_TOKEN or not init_data:
        return None
    from urllib.parse import parse_qsl
    try:
        values = dict(parse_qsl(init_data, keep_blank_values=True))
        supplied_hash = values.pop("hash")
        auth_date = int(values.get("auth_date", "0"))
        check_string = "\n".join(f"{key}={values[key]}" for key in sorted(values))
        secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
        expected = hmac.new(secret_key, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, supplied_hash):
            return None
        if not 0 <= datetime.utcnow().timestamp()-auth_date <= 600:
            return None
        user = json.loads(values.get("user", "{}"))
        return user if user.get("id") else None
    except Exception:
        return None

async def expire_unpaid_orders():
    """Cancel unpaid checkout records after the one-hour invoice window."""
    cutoff = datetime.utcnow() - timedelta(hours=1)
    async with Session() as session:
        result = await session.execute(
            update(Order)
            .where(
                Order.status.in_(("pending", "creating_invoice")),
                Order.created_at <= cutoff,
            )
            .values(status="cancelled", updated_at=datetime.utcnow())
        )
        await session.commit()
        count = result.rowcount or 0
    if count:
        logger.info("Automatically cancelled %s unpaid order(s) past the one-hour deadline", count)
    return count


async def expire_unpaid_orders_loop():
    while True:
        try:
            await expire_unpaid_orders()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Could not expire unpaid orders")
        await asyncio.sleep(60)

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

async def get_app_setting(session, key):
    return await session.scalar(select(AppSetting).where(AppSetting.key == key))


async def telegram_api(client, method, payload):
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is not configured")
    response = await client.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/{method}",
        json=payload,
    )
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description") or f"Telegram {method} failed")
    return data.get("result") or {}


async def handle_review_callback(client, callback):
    callback_id = callback.get("id")
    data = str(callback.get("data") or "")
    message = callback.get("message") or {}
    message_chat_id = str((message.get("chat") or {}).get("id") or "")
    sender_id = (callback.get("from") or {}).get("id")
    try:
        parts = data.split(":")
        if len(parts) != 3 or parts[0] != "kruzi_review" or parts[1] not in ("approve", "reject"):
            await telegram_api(client, "answerCallbackQuery", {"callback_query_id": callback_id, "text": "Неизвестное действие"})
            return
        action, review_id = parts[1], int(parts[2])
        async with Session() as session:
            setting = await get_app_setting(session, "review_moderation_chat_id")
            moderation_chat_id = str(setting.value) if setting else ""
        if not moderation_chat_id or message_chat_id != moderation_chat_id or not sender_id:
            await telegram_api(client, "answerCallbackQuery", {"callback_query_id": callback_id, "text": "Нет доступа"})
            return
        member = await telegram_api(client, "getChatMember", {
            "chat_id": moderation_chat_id,
            "user_id": sender_id,
        })
        if member.get("status") not in ("creator", "administrator"):
            await telegram_api(client, "answerCallbackQuery", {"callback_query_id": callback_id, "text": "Только администраторы могут модерировать отзывы", "show_alert": True})
            return

        async with Session() as session:
            review = await session.scalar(
                select(OrderReview).where(OrderReview.id == review_id).with_for_update()
            )
            if (not review or review.status != "pending"
                    or int(message.get("message_id") or 0) != int(review.moderation_message_id or 0)):
                await telegram_api(client, "answerCallbackQuery", {"callback_query_id": callback_id, "text": "Этот отзыв уже обработан"})
                return
            order = await session.scalar(select(Order).where(Order.id == review.order_id))
            if not order:
                await telegram_api(client, "answerCallbackQuery", {"callback_query_id": callback_id, "text": "Заказ не найден"})
                return

            if action == "approve":
                stars = "★" * review.rating + "☆" * (5 - review.rating)
                product = html_lib.escape(order.product_name or order.offer_id)
                comment = html_lib.escape(review.comment or "Без комментария")
                public_text = (
                    "<b>⭐ Отзыв о KRUZI UC</b>\n"
                    f"<b>{stars} · {review.rating}/5</b>\n"
                    f"<b>{product}</b>\n\n"
                    f"{comment}\n\n"
                    "<i>Покупка подтверждена</i>"
                )
                published = await telegram_api(client, "sendMessage", {
                    "chat_id": REVIEW_PUBLIC_CHANNEL,
                    "text": public_text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                })
                review.status = "approved"
                review.public_message_id = published.get("message_id")
                answer = "Отзыв опубликован"
                moderation_note = "✅ Одобрен и опубликован"
            else:
                review.status = "rejected"
                answer = "Отзыв отклонён"
                moderation_note = "❌ Отклонён"
            review.updated_at = datetime.utcnow()
            await session.commit()

        try:
            await telegram_api(client, "editMessageReplyMarkup", {
                "chat_id": moderation_chat_id,
                "message_id": message.get("message_id"),
                "reply_markup": {"inline_keyboard": []},
            })
            await telegram_api(client, "sendMessage", {
                "chat_id": moderation_chat_id,
                "text": f"{moderation_note} · Отзыв #{review_id}",
            })
        except Exception:
            logger.exception("Could not update review moderation message")
        await telegram_api(client, "answerCallbackQuery", {"callback_query_id": callback_id, "text": answer})
    except Exception:
        logger.exception("Review moderation callback failed")
        try:
            await telegram_api(client, "answerCallbackQuery", {"callback_query_id": callback_id, "text": "Не удалось обработать отзыв", "show_alert": True})
        except Exception:
            pass


async def notify_review_moderators(review_id):
    async with Session() as session:
        review = await session.scalar(select(OrderReview).where(OrderReview.id == review_id))
        if not review or review.status != "pending" or review.moderation_message_id:
            return
        setting = await get_app_setting(session, "review_moderation_chat_id")
        if not setting:
            raise RuntimeError("Review moderation channel has not been configured; post /setreviewchat there")
        order = await session.scalar(select(Order).where(Order.id == review.order_id))
        if not order:
            raise RuntimeError("Review order no longer exists")
        stars = "★" * review.rating + "☆" * (5 - review.rating)
        product = html_lib.escape(order.product_name or order.offer_id)
        comment = html_lib.escape(review.comment or "Без комментария")
        moderation_text = (
            f"<b>Новый отзыв KRUZI UC · #{review.id}</b>\n"
            f"<b>{stars} · {review.rating}/5</b>\n"
            f"<b>Товар:</b> {product}\n"
            f"<b>Заказ:</b> #{order.id}\n\n"
            f"{comment}\n\n"
            "<i>Публиковать только после одобрения администратора.</i>"
        )
        async with httpx.AsyncClient(timeout=20) as client:
            sent = await telegram_api(client, "sendMessage", {
                "chat_id": setting.value,
                "text": moderation_text,
                "parse_mode": "HTML",
                "reply_markup": {
                    "inline_keyboard": [[
                        {"text": "✓ Одобрить", "callback_data": f"kruzi_review:approve:{review.id}"},
                        {"text": "✕ Отклонить", "callback_data": f"kruzi_review:reject:{review.id}"},
                    ]]
                },
            })
        review.moderation_message_id = sent.get("message_id")
        await session.commit()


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
                    callback = update_item.get("callback_query")
                    if callback:
                        await handle_review_callback(client, callback)
                        continue
                    channel_post = update_item.get("channel_post") or {}
                    if channel_post:
                        channel_chat = channel_post.get("chat") or {}
                        channel_text = str(channel_post.get("text") or "").strip()
                        command = channel_text.split()[0].split("@")[0] if channel_text else ""
                        if channel_chat.get("type") == "channel" and command == "/setreviewchat":
                            async with Session() as session:
                                setting = await get_app_setting(session, "review_moderation_chat_id")
                                if len(channel_text.split()) > 1 and channel_text.split()[1].lower() == "reset":
                                    if setting and str(setting.value) == str(channel_chat.get("id")):
                                        await session.delete(setting)
                                        confirmation = "Настройка канала модерации сброшена. Опубликуйте /setreviewchat, чтобы подключить его снова."
                                    else:
                                        confirmation = "Этот канал не является текущим каналом модерации."
                                elif not setting:
                                    session.add(AppSetting(key="review_moderation_chat_id", value=str(channel_chat.get("id"))))
                                    confirmation = "✅ Канал модерации отзывов KRUZI UC подключён."
                                elif str(setting.value) == str(channel_chat.get("id")):
                                    confirmation = "✅ Этот канал уже подключён для модерации отзывов."
                                else:
                                    confirmation = "Канал модерации уже настроен. Для смены сначала опубликуйте /setreviewchat reset в текущем канале."
                                await session.commit()
                            await telegram_api(client, "sendMessage", {
                                "chat_id": channel_chat.get("id"),
                                "text": confirmation,
                            })
                        continue
                    message = update_item.get("message", {})
                    text = message.get("text", "")
                    chat_id = message.get("chat", {}).get("id")
                    if text == "/start" and chat_id:
                        markup = {
                            "inline_keyboard": [[{
                                "text": "🛒 Открыть магазин",
                                "web_app": {"url": "https://kruziucbot.onrender.com/app"},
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
    # Catch up immediately on deploy, then check every minute.
    await expire_unpaid_orders()
    expiry_task = asyncio.create_task(expire_unpaid_orders_loop())
    telegram_task = asyncio.create_task(poll_telegram())
    yield
    for task in (telegram_task, expiry_task):
        task.cancel()
    for task in (telegram_task, expiry_task):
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
    # Prices are calculated once on the server and shared by the website and Mini App.
    for offer in filtered:
        if offer.get("price_usd") is not None:
            offer["price_rub"] = rub_price(offer["price_usd"])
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


@app.get("/api/account/config")
async def customer_account_config():
    if not BOT_TOKEN:
        return {"ok": True, "telegram_bot_username": None}
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            response = await client.get(f"https://api.telegram.org/bot{BOT_TOKEN}/getMe")
            response.raise_for_status()
            result = response.json()
        username = result.get("result", {}).get("username") if result.get("ok") else None
        return {"ok": True, "telegram_bot_username": username}
    except Exception:
        logger.exception("Could not retrieve Telegram bot username")
        return {"ok": True, "telegram_bot_username": None}

async def finish_telegram_login(user_data, payload_ids):
    telegram_id = str(user_data.get("id", ""))
    if not telegram_id.isdigit() or len(telegram_id) > 32:
        raise HTTPException(401, "Не удалось подтвердить Telegram")
    async with Session() as session:
        user = await session.scalar(select(CustomerAccount).where(CustomerAccount.telegram_id == telegram_id))
        if not user:
            user = CustomerAccount(telegram_id=telegram_id)
            session.add(user)
            await session.flush()
        await link_guest_orders(session, user.id, payload_ids)
        session_token = await create_customer_session(session, user.id)
        await session.commit()
        user_id = user.id
    response = JSONResponse({"ok": True, "user_id": user_id, "method": "telegram"})
    set_customer_cookie(response, session_token)
    return response

@app.post("/api/account/telegram/miniapp")
async def customer_telegram_miniapp(request: Request):
    data = await request.json()
    user = verify_telegram_webapp(str(data.get("init_data", "")))
    if not user:
        raise HTTPException(401, "Не удалось проверить вход через Telegram. Откройте Mini App заново.")
    return await finish_telegram_login(user, data.get("payload_ids"))

@app.post("/api/account/telegram/widget")
async def customer_telegram_widget(request: Request):
    data = await request.json()
    if not verify_telegram_login_widget(data):
        raise HTTPException(401, "Проверка Telegram не пройдена. Попробуйте ещё раз.")
    return await finish_telegram_login(data, data.get("payload_ids"))


@app.get("/api/account/me")
async def customer_account_me(request: Request):
    user_id = await current_customer_id(request)
    if not user_id:
        return {"ok": True, "authenticated": False}
    async with Session() as session:
        user = await session.get(CustomerAccount, user_id)
    return {"ok": True, "authenticated": bool(user),
            "telegram": bool(user and user.telegram_id)}

@app.post("/api/account/orders")
async def customer_account_orders(request: Request):
    user_id = await current_customer_id(request)
    if not user_id:
        raise HTTPException(401, "Войдите в аккаунт")
    await expire_unpaid_orders()
    async with Session() as session:
        await link_guest_orders(session, user_id, (await request.json()).get("payload_ids"))
        await session.commit()
        orders = (await session.scalars(select(Order).where(Order.user_id == user_id)
                    .order_by(desc(Order.created_at), desc(Order.id)).limit(100))).all()
        return {"ok": True, "orders": [{
            "payload_id": order.payload_id,
            "product": order.product_name or order.offer_id,
            "amount_rub": order.amount_rub,
            "status": order.status,
            "status_label": {
                "creating_invoice":"Создаём счёт","pending":"Ожидает оплаты",
                "submitting_to_fazer":"Оплата получена — отправляем заказ",
                "supplier_submission_unknown":"Проверяем статус заказа","processing":"Пополнение выполняется",
                "completed":"Пополнение завершено","failed":"Не удалось выполнить заказ",
                "refund":"Возврат оформляется","invoice_error":"Не удалось создать счёт",
                "cancelled":"Срок оплаты истёк — заказ отменён"
            }.get(order.status, "Статус обновляется"),
            "created_at": order.created_at.isoformat() if order.created_at else None,
            "track_url": f"/track/{order.payload_id}",
            "pay_url": order.pay_url if order.status == "pending" and order.created_at and
                       order.created_at > datetime.utcnow()-timedelta(hours=1) else None
        } for order in orders]}

@app.post("/api/account/logout")
async def customer_account_logout(request: Request):
    token = request.cookies.get("kruzi_customer_session", "")
    if token:
        async with Session() as session:
            await session.execute(update(AccountSession).where(
                AccountSession.token_hash == token_hash(token)
            ).values(expires_at=datetime.utcnow()))
            await session.commit()
    response = JSONResponse({"ok": True})
    response.delete_cookie("kruzi_customer_session", path="/", secure=True, httponly=True, samesite="lax")
    return response

@app.post("/api/create-crypto-invoice")
async def create_crypto_invoice(request: Request):
    if not CRYPTO_PAY_TOKEN:
        raise HTTPException(500, "CRYPTO_PAY_TOKEN is missing")
    data = await request.json()
    offer_id = str(data.get("offer_id", "")).strip()
    player_id = str(data.get("player_id", "")).strip()
    player_name = str(data.get("player_name") or "").strip()[:100] or None
    if not offer_id or not player_id:
        raise HTTPException(400, "Missing offer_id or player_id")
    if not player_id.isdigit():
        raise HTTPException(400, "Invalid player_id")

    offer = await get_offer(offer_id)
    if offer.get("price_usd") is None:
        raise HTTPException(502, "Offer has no price_usd; cannot safely price invoice")
    amount = rub_price(offer["price_usd"])
    product_name = str(offer.get("name") or offer_id)
    supplier_cost_usd = supplier_cost_for_offer(offer)

    payload_id = str(uuid.uuid4())
    account_user_id = await current_customer_id(request)
    async with Session() as session:
        session.add(Order(payload_id=payload_id, user_id=account_user_id, offer_id=offer_id, player_id=player_id,
                          player_name=player_name, amount_rub=amount, product_name=product_name,
                          supplier_cost_usd=supplier_cost_usd, status="creating_invoice"))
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
            order.pay_url = invoice["bot_invoice_url"]
            order.status = "pending"
            await session.commit()
        return {"ok": True, "pay_url": invoice["bot_invoice_url"], "track_url": f"/track/{payload_id}"}
    except Exception:
        async with Session() as session:
            order = await session.scalar(select(Order).where(Order.payload_id == payload_id))
            if order:
                order.status = "invoice_error"
                await session.commit()
        logger.exception("Could not create Crypto Pay invoice")
        raise HTTPException(502, "Could not create payment invoice")


@app.post("/api/reviews")
async def submit_review(request: Request):
    data = await request.json()
    try:
        payload_id = str(uuid.UUID(str(data.get("payload_id") or "")))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(404, "Заказ не найден")
    try:
        rating = int(data.get("rating"))
    except (TypeError, ValueError):
        raise HTTPException(400, "Оценка должна быть от 1 до 5")
    if rating < 1 or rating > 5:
        raise HTTPException(400, "Оценка должна быть от 1 до 5")
    comment = str(data.get("comment") or "").strip()
    if len(comment) > 1000:
        raise HTTPException(400, "Отзыв не должен превышать 1000 символов")

    async with Session() as session:
        order = await session.scalar(select(Order).where(Order.payload_id == payload_id))
        if not order:
            raise HTTPException(404, "Заказ не найден")
        if order.status != "completed":
            raise HTTPException(409, "Оставить отзыв можно после выполнения заказа")
        setting = await get_app_setting(session, "review_moderation_chat_id")
        if not setting:
            raise HTTPException(503, "Система отзывов ещё настраивается")
        review = await session.scalar(select(OrderReview).where(OrderReview.order_id == order.id))
        if review and review.status != "pending":
            raise HTTPException(409, "Для этого заказа отзыв уже отправлен")
        if not review:
            review = OrderReview(order_id=order.id, rating=rating, comment=comment, status="pending")
            session.add(review)
            await session.commit()
            await session.refresh(review)
        review_id = review.id

    try:
        await notify_review_moderators(review_id)
    except Exception:
        logger.exception("Could not send review to moderation channel")
        raise HTTPException(503, "Не удалось отправить отзыв модератору. Попробуйте ещё раз позже.")
    return {"ok": True, "status": "pending", "message": "Отзыв отправлен на проверку"}


@app.get("/api/reviews")
async def list_public_reviews():
    async with Session() as session:
        reviews = (await session.execute(
            select(OrderReview, Order).join(Order, Order.id == OrderReview.order_id)
            .where(OrderReview.status == "approved")
            .order_by(desc(OrderReview.created_at))
            .limit(30)
        )).all()
        average = await session.scalar(
            select(func.avg(OrderReview.rating)).where(OrderReview.status == "approved")
        )
        count = await session.scalar(
            select(func.count(OrderReview.id)).where(OrderReview.status == "approved")
        )
    rows = [{
        "rating": review.rating,
        "comment": review.comment or "",
        "product": order.product_name or order.offer_id,
        "created_at": review.created_at.isoformat() if review.created_at else None,
    } for review, order in reviews]
    response = JSONResponse({
        "ok": True,
        "average_rating": round(float(average), 1) if average is not None else None,
        "count": int(count or 0),
        "reviews": rows,
    })
    response.headers["Cache-Control"] = "no-store, private"
    return response


@app.get("/api/order-status/{payload_id}")
async def public_order_status(payload_id: str):
    """Expose only minimal status data to the holder of an unguessable order reference."""
    try:
        order_ref = str(uuid.UUID(payload_id))
    except (ValueError, AttributeError):
        raise HTTPException(404, "Order not found")
    async with Session() as session:
        order = await session.scalar(select(Order).where(Order.payload_id == order_ref))
        review = await session.scalar(select(OrderReview).where(OrderReview.order_id == order.id)) if order else None
    if not order:
        raise HTTPException(404, "Order not found")
    labels = {
        "creating_invoice": "Создаём счёт",
        "pending": "Ожидает оплаты",
        "submitting_to_fazer": "Оплата получена — отправляем заказ",
        "supplier_submission_unknown": "Проверяем статус заказа",
        "processing": "Пополнение выполняется",
        "completed": "Пополнение завершено",
        "failed": "Не удалось выполнить заказ",
        "refund": "Возврат оформляется",
        "invoice_error": "Не удалось создать счёт",
        "cancelled": "Срок оплаты истёк — заказ отменён",
    }
    response = JSONResponse({
        "ok": True,
        "product": order.product_name or order.offer_id,
        "amount_rub": order.amount_rub,
        "status": order.status,
        "status_label": labels.get(order.status, "Статус обновляется"),
        "created_at": order.created_at.isoformat() if order.created_at else None,
        "updated_at": order.updated_at.isoformat() if order.updated_at else None,
        "review_status": review.status if review else "none",
    })
    response.headers["Cache-Control"] = "no-store, private"
    return response

@app.get("/track/{payload_id}", response_class=HTMLResponse)
async def order_tracking_page(payload_id: str):
    try:
        order_ref = str(uuid.UUID(payload_id))
    except (ValueError, AttributeError):
        raise HTTPException(404, "Order not found")
    page = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Мой заказ — KRUZI UC</title><style>
*{box-sizing:border-box}body{margin:0;min-height:100vh;padding:28px 16px;background:#090706;color:#fffaf0;font:15px Arial,sans-serif;display:grid;place-items:center}
.card{width:min(100%,480px);padding:26px;border:1px solid rgba(226,157,48,.3);border-radius:18px;background:linear-gradient(155deg,#21170f,#0c0907 72%);box-shadow:0 20px 60px #0008}
.brand{color:#f0b64f;font-size:12px;font-weight:900;letter-spacing:2px}.muted{color:#b9aa96}.status{margin:20px 0 8px;padding:15px;border:1px solid rgba(232,177,77,.25);border-radius:12px;background:rgba(232,177,77,.08);font-size:18px;font-weight:800}
.line{display:flex;justify-content:space-between;gap:14px;padding:13px 0;border-bottom:1px solid rgba(226,157,48,.12)}.line span:first-child{color:#b9aa96}.line strong{text-align:right;overflow-wrap:anywhere}
.note{margin-top:20px;color:#b9aa96;font-size:12px;line-height:1.55}.back{display:inline-block;margin-top:22px;color:#f0b64f;text-decoration:none;font-weight:700}
.error{color:#ffb1a8}.refresh{margin-top:15px;color:#b9aa96;font-size:11px}
</style></head><body><main class="card"><div class="brand">KRUZI UC · ЗАКАЗ</div><h1 style="font-size:25px;margin:12px 0 4px">Отслеживание заказа</h1>
<p class="muted" style="margin:0">Статус обновляется автоматически.</p><div id="status" class="status">Загружаем заказ…</div>
<div class="line"><span>Товар</span><strong id="product">—</strong></div><div class="line"><span>Сумма</span><strong id="amount">—</strong></div>
<div class="line"><span>Создан</span><strong id="created">—</strong></div><div class="refresh" id="updated"></div>
<p class="note">Не передавайте эту ссылку другим людям: она открывает информацию о вашем заказе. Если статус долго не меняется, напишите в поддержку магазина.</p>
<a class="back" href="/">← Вернуться в магазин</a></main>
<script>
const ref="__ORDER_REF__";
const fmt=v=>v?new Date(v).toLocaleString('ru-RU'):'—';
async function refresh(){try{const r=await fetch('/api/order-status/'+ref,{cache:'no-store'});const d=await r.json();if(!r.ok||!d.ok)throw new Error(d.detail||'Заказ не найден');
document.getElementById('status').textContent=d.status_label;document.getElementById('product').textContent=d.product;
document.getElementById('amount').textContent=(d.amount_rub??'—')+' ₽';document.getElementById('created').textContent=fmt(d.created_at);
document.getElementById('updated').textContent='Последнее обновление: '+fmt(d.updated_at);
if(['completed','failed','refund','invoice_error','cancelled'].includes(d.status))clearInterval(timer);
}catch(e){document.getElementById('status').textContent=e.message;document.getElementById('status').classList.add('error');clearInterval(timer)}}
refresh();const timer=setInterval(refresh,15000);
</script></body></html>"""
    return HTMLResponse(page.replace("__ORDER_REF__", order_ref), headers={"Cache-Control": "no-store"})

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

    # Crypto Pay includes paid_at on paid invoices. Use the actual payment time,
    # not webhook delivery time, so a delayed webhook cannot strand a timely payment.
    paid_at_raw = invoice.get("paid_at")
    try:
        parsed_paid_at = datetime.fromisoformat(str(paid_at_raw).replace("Z", "+00:00")) if paid_at_raw else datetime.utcnow()
        paid_at = parsed_paid_at.astimezone(timezone.utc).replace(tzinfo=None) if parsed_paid_at.tzinfo else parsed_paid_at
    except (TypeError, ValueError):
        paid_at = datetime.utcnow()

    # Atomically claim this order so webhook retries cannot submit it twice.
    async with Session() as session:
        order = await session.scalar(select(Order).where(Order.payload_id == payload_id))
        if not order:
            logger.error("Crypto webhook for unknown order payload")
            return {"ok": True}
        if order.invoice_id != invoice_id or paid_amount != Decimal(order.amount_rub):
            logger.error("Crypto invoice details do not match saved order")
            raise HTTPException(400, "Invoice mismatch")
        # Only payments made within the one-hour window are eligible. A timely
        # payment can safely recover an order the cleanup task already cancelled
        # if Crypto Pay delivered its webhook late.
        result = await session.execute(
            update(Order).where(
                Order.payload_id == payload_id,
                Order.status.in_(("pending", "cancelled")),
                Order.created_at <= paid_at,
                Order.created_at >= paid_at - timedelta(hours=1),
            ).values(status="submitting_to_fazer", updated_at=datetime.utcnow())
        )
        await session.commit()
        claimed = result.rowcount == 1
    if not claimed:
        async with Session() as session:
            await session.execute(
                update(Order).where(
                    Order.payload_id == payload_id,
                    Order.status == "pending",
                    Order.created_at <= datetime.utcnow() - timedelta(hours=1),
                ).values(status="cancelled", updated_at=datetime.utcnow())
            )
            await session.commit()
        logger.warning("Ignoring Crypto Pay notification for an expired or non-pending order")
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
                    "product_name": row.product_name,
                    "supplier_cost_usd": float(row.supplier_cost_usd) if row.supplier_cost_usd is not None else None,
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


@app.get("/api/admin/profit")
async def admin_profit(_: bool = Depends(require_admin)):
    """Profit report based on paid orders and supplier costs captured at checkout."""
    paid_statuses = (
        "submitting_to_fazer", "processing", "completed", "delivered",
        "failed", "supplier_submission_unknown",
    )
    async with Session() as session:
        rows = (await session.scalars(
            select(Order).where(Order.status.in_(paid_statuses)).order_by(Order.created_at)
        )).all()

    products = {}
    gross_revenue = Decimal("0")
    crypto_fees = Decimal("0")
    supplier_total = Decimal("0")
    net_profit = Decimal("0")
    costed_orders = 0
    uncosted_orders = 0

    for order in rows:
        revenue = Decimal(order.amount_rub or 0)
        fee = (revenue * CRYPTO_FEE_RATE).quantize(Decimal("0.01"))
        cost_usd = Decimal(order.supplier_cost_usd) if order.supplier_cost_usd is not None else supplier_cost_for_offer({"name": order.product_name, "offer_id": order.offer_id})
        cost_rub = (cost_usd * USD_TO_RUB) if cost_usd is not None else None
        product = order.product_name or order.offer_id
        item = products.setdefault(product, {
            "product": product, "offer_id": order.offer_id, "units_sold": 0,
            "revenue_rub": Decimal("0"), "crypto_fees_rub": Decimal("0"),
            "supplier_cost_rub": Decimal("0"), "net_profit_rub": Decimal("0"),
            "uncosted_orders": 0,
        })
        item["units_sold"] += 1
        item["revenue_rub"] += revenue
        item["crypto_fees_rub"] += fee
        gross_revenue += revenue
        crypto_fees += fee
        if cost_rub is None:
            uncosted_orders += 1
            item["uncosted_orders"] += 1
        else:
            costed_orders += 1
            item["supplier_cost_rub"] += cost_rub
            item["net_profit_rub"] += revenue - fee - cost_rub
            supplier_total += cost_rub
            net_profit += revenue - fee - cost_rub

    def money(value):
        return round(float(value), 2)

    product_rows = []
    for item in products.values():
        revenue = item["revenue_rub"]
        profit = item["net_profit_rub"]
        product_rows.append({
            "product": item["product"], "offer_id": item["offer_id"],
            "units_sold": item["units_sold"], "revenue_rub": money(revenue),
            "crypto_fees_rub": money(item["crypto_fees_rub"]),
            "supplier_cost_rub": money(item["supplier_cost_rub"]),
            "net_profit_rub": money(profit),
            "margin_percent": round(float((profit / revenue * 100) if revenue else 0), 2),
            "uncosted_orders": item["uncosted_orders"],
        })
    product_rows.sort(key=lambda x: x["net_profit_rub"], reverse=True)
    return {
        "ok": True, "exchange_rate_rub_per_usd": float(USD_TO_RUB),
        "crypto_fee_percent": float(CRYPTO_FEE_RATE * 100),
        "paid_orders": len(rows), "costed_orders": costed_orders,
        "uncosted_orders": uncosted_orders,
        "gross_revenue_rub": money(gross_revenue),
        "crypto_fees_rub": money(crypto_fees),
        "supplier_cost_rub": money(supplier_total),
        "net_profit_rub": money(net_profit),
        "products": product_rows,
    }


@app.get("/app")
async def telegram_mini_app():
    return FileResponse("static/miniapp.html")


app.mount("/", StaticFiles(directory="static", html=True), name="static")
