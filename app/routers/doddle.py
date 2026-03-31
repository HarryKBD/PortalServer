from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

router = APIRouter(prefix="/doddle", tags=["doddle"])
templates = Jinja2Templates(directory="app/templates")


@router.get("/", response_class=HTMLResponse)
async def doddle_home(request: Request):
    return templates.TemplateResponse(request, "doddle/index.html")


@router.get("/demo", response_class=HTMLResponse)
async def doddle_demo(request: Request):
    return templates.TemplateResponse(request, "doddle/demo.html")
