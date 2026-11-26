from fastapi import FastAPI
from fastapi.responses import HTMLResponse

app = FastAPI()

@app.get("/", response_class=HTMLResponse)
async def home():
return """

<div class="hero">
    <small>Магазин PUBG MOBILE</small>
    <h1>Пополняй UC<br>быстро и удобно</h1>
    <p>Выбирай нужный пакет UC. Мы готовим автоматическую выдачу на твой игровой аккаунт.</p>
</div>

<h2 class="section-title">Выбери количество UC</h2>
<div class="products">
    <div class="product" onclick="choose(this,'60 UC')">
        <div class="uc">PUBG MOBILE</div>
        <div class="amount">60 UC</div>
        <div class="price">Цена скоро</div>
    </div>
    <div class="product" onclick="choose(this,'325 UC')">
        <div class="uc">PUBG MOBILE</div>
        <div class="amount">325 UC</div>
        <div class="price">Цена скоро</div>
    </div>
    <div class="product" onclick="choose(this,'660 UC')">
        <div class="uc">PUBG MOBILE</div>
        <div class="amount">660 UC</div>
        <div class="price">Цена скоро</div>
    </div>
    <div class="product" onclick="choose(this,'1800 UC')">
        <div class="uc">PUBG MOBILE</div>
        <div class="amount">1800 UC</div>
        <div class="price">Цена скоро</div>
    </div>
    <div class="product" onclick="choose(this,'3850 UC')">
        <div class="uc">PUBG MOBILE</div>
        <div class="amount">3850 UC</div>
        <div class="price">Цена скоро</div>
    </div>
    <div class="product" onclick="choose(this,'8100 UC')">
        <div class="uc">PUBG MOBILE</div>
        <div class="amount">8100 UC</div>
        <div class="price">Цена скоро</div>
    </div>
</div>

<label class="field-label" for="player">Твой игровой ID (Player ID)</label>
<input id="player" type="text" inputmode="numeric" placeholder="Введи ID PUBG Mobile">

<button id="buy" disabled onclick="alert('Оформление заказа и оплата пока подключаются. Деньги не списываются.')">
    Выбери пакет UC
</button>
<div class="note">Перед покупкой внимательно проверь свой игровой ID. Оплата и автоматическая доставка будут подключены на следующем этапе.</div>
<div class="footer">UC - SHOP · Магазин PUBG MOBILE</div>

"""

@app.get("/health")
async def health():
return {"status": "ok"}
