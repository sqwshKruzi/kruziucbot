from fastapi import FastAPI
from fastapi.responses import HTMLResponse

app = FastAPI(title="UC - Shop")


@app.get("/", response_class=HTMLResponse)
async def home():
    return """
    <!DOCTYPE html>
    <html lang="ru">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>UC - Shop</title>
        <style>
            body {
                margin: 0;
                padding: 30px 18px;
                background: #101522;
                color: white;
                font-family: Arial, sans-serif;
                text-align: center;
            }
            .card {
                max-width: 420px;
                margin: 50px auto;
                padding: 28px 20px;
                background: #1d2739;
                border-radius: 20px;
            }
            h1 { color: #65b5ff; }
            p { color: #c5cede; }
            .status {
                color: #63df9b;
                font-weight: bold;
            }
        </style>
    </head>
    <body>
        <div class="card">
            <h1>UC - SHOP</h1>
            <p>PUBG MOBILE</p>
            <h2>Добро пожаловать!</h2>
            <p>Наш магазин UC скоро откроется.</p>
            <p class="status">Сервер работает</p>
        </div>
    </body>
    </html>
    """


@app.get("/health")
async def health():
    return {"status": "ok"}
