<div class="product" onclick="choose(this, '1800 UC')">
            <div class="product-label">PUBG MOBILE</div>
            <div class="amount">1800 UC</div>
            <div class="price">Цена скоро</div>
        </div>

        <div class="product" onclick="choose(this, '3850 UC')">
            <div class="product-label">PUBG MOBILE</div>
            <div class="amount">3850 UC</div>
            <div class="price">Цена скоро</div>
        </div>

        <div class="product" onclick="choose(this, '8100 UC')">
            <div class="product-label">PUBG MOBILE</div>
            <div class="amount">8100 UC</div>
            <div class="price">Цена скоро</div>
        </div>
    </section>

    <label class="field-label" for="player">
        Твой игровой ID (Player ID)
    </label>

    <input
        id="player"
        type="text"
        inputmode="numeric"
        placeholder="Введи ID PUBG Mobile"
        autocomplete="off"
    >

    <button
        class="buy-button"
        id="buy"
        disabled
        onclick="continueOrder()"
    >
        Выбери пакет UC
    </button>

    <p class="note">
        Внимательно проверяй игровой ID перед покупкой.
        Оплата и автоматическая доставка пока подключаются.
        Сейчас деньги не списываются и заказы не создаются.
    </p>

    <footer class="footer">
        UC - SHOP · Магазин PUBG MOBILE
    </footer>

</main>

<script>
    let selectedProduct = "";

    function choose(element, product) {
        document.querySelectorAll(".product").forEach(function(item) {
            item.classList.remove("selected");
        });

        element.classList.add("selected");
        selectedProduct = product;
        updateButton();
    }

    function updateButton() {
        const playerId = document.getElementById("player").value.trim();
        const button = document.getElementById("buy");

        const validId = /^[0-9]{5,20}$/.test(playerId);

        button.disabled = !(selectedProduct && validId);

        if (selectedProduct) {
            button.textContent = "Продолжить · " + selectedProduct;
        } else {
            button.textContent = "Выбери пакет UC";
        }
    }

    function continueOrder() {
        alert(
            "Магазин пока находится в разработке. " +
            "Оплата и оформление заказов скоро появятся."
        );
    }

    document.getElementById("player").addEventListener(
        "input",
        updateButton
    );

    if (window.Telegram && window.Telegram.WebApp) {
        window.Telegram.WebApp.ready();
        window.Telegram.WebApp.expand();
    }
</script>

@app.get("/", response_class=HTMLResponse)
async def home():
return HTML_PAGE

@app.get("/health")
async def health():
return {"status": "ok"}
