from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.routers import doddle, exchange_rate

app = FastAPI(title="Portal API", version="1.0.0")

# Static files
app.mount("/static", StaticFiles(directory="app/static"), name="static")

# Register routers — add/remove endpoints here
app.include_router(doddle.router)
app.include_router(exchange_rate.router)


@app.get("/health")
async def health():
    return {"status": "ok"}
