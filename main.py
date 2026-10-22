from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.routers import doddle, exchange_rate, flight_monitor, flight_monitor2

app = FastAPI(title="Portal API", version="1.0.0")

# Static files
app.mount("/static", StaticFiles(directory="app/static"), name="static")

# Templates (shared)
templates = Jinja2Templates(directory="app/templates")

# Register routers — add/remove endpoints here
app.include_router(doddle.router)
app.include_router(exchange_rate.router)
app.include_router(flight_monitor.router)
app.include_router(flight_monitor2.router)


@app.get("/", response_class=HTMLResponse)
async def root(request: Request):
    return templates.TemplateResponse(request, "index.html")


@app.get("/health")
async def health():
    return {"status": "ok"}
