from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.middleware.gzip import GZipMiddleware

from app.routers import card_game, doddle, exchange_rate, flight_monitor, flight_monitor2, strategy

app = FastAPI(title="Portal API", version="1.0.0")

# gzip 압축 (환율 20년 차트 JSON 등 큰 응답 전송량 절감: ~650KB → ~130KB)
app.add_middleware(GZipMiddleware, minimum_size=1024)

# Static files
app.mount("/static", StaticFiles(directory="app/static"), name="static")

# Templates (shared)
templates = Jinja2Templates(directory="app/templates")

# Register routers — add/remove endpoints here
app.include_router(card_game.router)
app.include_router(doddle.router)
app.include_router(exchange_rate.router)
app.include_router(flight_monitor.router)
app.include_router(flight_monitor2.router)
app.include_router(strategy.router)


@app.get("/", response_class=HTMLResponse)
async def root(request: Request):
    return templates.TemplateResponse(request, "index.html")


@app.get("/health")
async def health():
    return {"status": "ok"}
