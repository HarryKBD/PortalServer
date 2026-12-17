"""
card_game router — 카드게임 생성 서비스

페이지:
  GET /card_game/                  — 단어 입력 → 생성 → Try/Download (+ 히스토리)

API:
  POST /card_game/api/generate     — 입력 파싱·검증 후 job 생성, 백그라운드로 opencode 실행
  GET  /card_game/api/jobs         — 최근 생성 히스토리 (limit)
  GET  /card_game/api/jobs/{id}    — job 상태 폴링 (running | done | error)
  GET  /card_game/play/{id}        — 완성된 단일 HTML 게임 서빙 (Try this file / iframe)
  GET  /card_game/download/{id}    — 같은 파일을 attachment 로 응답 (Download)

생성 파이프라인:
  1. 입력 파싱·정규화 (튜플 스타일 {"한국어","중국어"}, ... 및 JSON 배열 모두 허용)
     - 개수는 요청마다 다름 (5~20쌍 지원)
     - 5쌍 미만 → 400 "5개 이상 입력해주세요 (인식된 쌍: N)"
     - 20쌍 초과 → 앞의 20쌍만 사용 (notice 로 안내)
  2. word_game/game_gen.md 스펙에 따라 헤드리스 opencode 실행 (flight_monitor 스캔 패턴):
       opencode run --archived --auto "<프롬프트>"   (cwd = word_game)
     디렉토리명은 서버가 gameNN 다음 번호로 배정해 프롬프트에 명시(번호 충돌 방지).
  3. 산출물 검증(index.html + 참조 이미지 존재) 후 이미지를 base64 data URI 로
     인라인한 단일 HTML을 app/data/card_games/{job_id}/game.html 에 생성.
"""
from __future__ import annotations

import base64
import json
import re
import sqlite3
import subprocess
import threading
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

router = APIRouter(prefix="/card_game", tags=["card_game"])
templates = Jinja2Templates(directory="app/templates")

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
WORD_GAME_DIR = Path("/Users/keybd/work/my_work/word_game")   # game_gen.md + img 데이터베이스
SPEC_NAME = "game_gen.md"
DATA_DIR = PROJECT_ROOT / "app" / "data" / "card_games"       # 번들된 단일 HTML 저장 위치
DB_PATH = PROJECT_ROOT / "app" / "data" / "card_games.db"

OPENCODE_BIN = "/Users/keybd/.opencode/bin/opencode"
OPENCODE_MODEL: str | None = None   # 예: "opencode-go/glm-5.3-flash" — None 이면 opencode 기본 설정 모델
GEN_TIMEOUT = 600                   # opencode 실행 타임아웃(초)
MAX_PAIRS = 20
MIN_PAIRS = 5

# 동시 생성 1건 제한 (opencode 세션 과다 + gameNN 번호 배정 충돌 방지)
GEN_LOCK = threading.Lock()

IMG_REF_RE = re.compile(r"img/[A-Za-z0-9_.\-]+\.(?:png|jpe?g|gif|webp|svg)")
MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
        "gif": "image/gif", "webp": "image/webp", "svg": "image/svg+xml"}


# ── DB ─────────────────────────────────────────────────────────────────
def _get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = _get_db()
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS jobs (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            status      TEXT NOT NULL,          -- running | done | error
            title       TEXT,
            raw_input   TEXT NOT NULL,
            pairs_json  TEXT NOT NULL,
            n_pairs     INTEGER NOT NULL,
            notice      TEXT,
            game_dir    TEXT,
            html_path   TEXT,
            error       TEXT,
            created_at  TEXT NOT NULL,
            finished_at TEXT
        )
        """
    )
    # 서버 재시작으로 끊긴 잡 정리 (--reload 개발 중 재시작 포함)
    con.execute(
        "UPDATE jobs SET status='error', error=COALESCE(error,'서버 재시작으로 중단됨'), "
        "finished_at=? WHERE status='running'",
        (datetime.now().isoformat(timespec="seconds"),),
    )
    con.commit()
    con.close()


_init_db()


# ── 입력 파싱 ──────────────────────────────────────────────────────────
def _normalize_pairs(raw: str) -> tuple[list[dict], str]:
    """입력 텍스트 → [{"ko": ..., "zh": ...}] 정규화. 실패 시 ValueError."""
    text = (raw or "").strip()
    for a, b in (("\u201c", '"'), ("\u201d", '"'), ("\u2018", "'"), ("\u2019", "'")):
        text = text.replace(a, b)   # 스마트 쿼트 정규화 (문서 복붙 대응)
    if not text:
        raise ValueError("입력이 비어 있습니다.")

    pairs: list[dict] = []

    # 1) JSON 배열 스타일: [{"ko":"음식","zh":"食物"}] 또는 [["음식","食物"], ...]
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                ko, zh = item.get("ko"), item.get("zh")
                if isinstance(ko, str) and ko.strip() and isinstance(zh, str) and zh.strip():
                    pairs.append({"ko": ko.strip(), "zh": zh.strip()})
            elif isinstance(item, list) and len(item) == 2 and all(
                isinstance(x, str) and x.strip() for x in item
            ):
                pairs.append({"ko": item[0].strip(), "zh": item[1].strip()})

    # 2) 튜플 스타일: {"음식", "食物"}, {"가방", "包"}
    if not pairs:
        for block in re.findall(r"\{([^{}]*)\}", text):
            parts = [p.strip().strip("'\"").strip() for p in block.split(",")]
            parts = [p for p in parts if p]
            if len(parts) == 2:
                pairs.append({"ko": parts[0], "zh": parts[1]})

    # 3) 단어 나열 스타일: "사과", "배", "온도계" (따옴표 있어도 없어도 됨)
    #    각 단어를 자기 짝 {"사과","사과"} 로 해석 — 같은 단어/그림 카드 두 장을 맞추는 게임이 됨.
    #    중복 단어는 짝 구별이 안 되므로 첫 등장만 사용.
    if not pairs:
        seen: set[str] = set()
        for w in re.sub(r"[{}]", "", text).split(","):
            w = w.strip().strip("'\"").strip()
            if w and w not in seen:
                seen.add(w)
                pairs.append({"ko": w, "zh": w})

    if not pairs:
        raise ValueError(
            '단어 쌍을 인식하지 못했습니다. 형식: {"한국어","중국어"}, {...} 또는 [{"ko":"...","zh":"..."}]'
        )
    if any(len(p["ko"]) > 30 or len(p["zh"]) > 30 for p in pairs):
        raise ValueError("단어가 너무 깁니다 (30자 이하로 입력해주세요).")
    if len(pairs) < MIN_PAIRS:
        raise ValueError(f"5개 이상 입력해주세요 (인식된 쌍: {len(pairs)})")

    notice = ""
    if len(pairs) > MAX_PAIRS:
        notice = f"{len(pairs)}쌍이 인식되어 앞의 {MAX_PAIRS}쌍만 사용합니다."
        pairs = pairs[:MAX_PAIRS]
    return pairs, notice


# ── 게임 디렉토리 번호 배정 ────────────────────────────────────────────
def _next_game_dir_name() -> str:
    nums = [
        int(m.group(1))
        for p in WORD_GAME_DIR.glob("game*")
        if p.is_dir() and (m := re.fullmatch(r"game(\d+)", p.name))
    ]
    n = max(nums) + 1 if nums else 1
    return f"game{n:02d}"


# ── opencode 프롬프트 ──────────────────────────────────────────────────
def _build_prompt(pairs: list[dict], game_dir: str) -> str:
    pairs_json = json.dumps(pairs, ensure_ascii=False, indent=1)
    return (
        f"{SPEC_NAME} 파일을 읽고 그 규칙(확정 규칙 포함)에 따라 새 카드게임을 생성해 주세요.\n\n"
        f"- 새 게임 디렉토리: {game_dir} (word_game 바로 아래. 이 이름을 그대로 사용)\n"
        f"- 단어 쌍 {len(pairs)}쌍 (JSON):\n{pairs_json}\n\n"
        "이 요청은 포털 서버의 헤드리스 요청입니다:\n"
        "- 브라우저 테스트는 생략하고, 파일 수준 검증(index.html 존재, 참조 이미지 모두 존재)만 수행하세요.\n"
        "- 완료되면 생성한 폴더와 이미지 출처(기존 DB 복사 n개 / 다운로드 m개)를 한 줄로 요약하세요.\n"
        '- 어떤 이유로든 완료하지 못하면 산출물을 만들지 말고 마지막 줄에 "ERROR: 이유"를 출력하세요.'
    )


# ── 산출물 검증 + 단일 파일 번들 ──────────────────────────────────────
def _verify_game_dir(game_dir: str) -> tuple[bool, str]:
    base = WORD_GAME_DIR / game_dir
    html = base / "index.html"
    if not html.is_file():
        return False, f"{game_dir}/index.html 이(가) 없습니다"
    text = html.read_text(encoding="utf-8", errors="replace")
    refs = sorted(set(IMG_REF_RE.findall(text)))
    if len(refs) < 5:
        return False, f"이미지 참조가 비정상적으로 적습니다 ({len(refs)}개)"
    missing = [r for r in refs if not (base / r).is_file()]
    if missing:
        return False, "이미지 파일 없음: " + ", ".join(missing[:5])
    return True, ""


def _bundle_single_file(game_dir: str, dest: Path) -> None:
    """index.html 의 img/ 경로 참조를 base64 data URI 로 치환해 단일 HTML 생성."""
    base = WORD_GAME_DIR / game_dir
    html = (base / "index.html").read_text(encoding="utf-8")

    def _inline(m: re.Match) -> str:
        rel = m.group(0)
        path = base / rel
        mime = MIME.get(path.suffix.lstrip(".").lower(), "application/octet-stream")
        b64 = base64.b64encode(path.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{b64}"

    dest.write_text(IMG_REF_RE.sub(_inline, html), encoding="utf-8")


# ── 백그라운드 생성 작업 ──────────────────────────────────────────────
def _finish(job_id: int, status: str, *, game_dir: str | None = None,
            html_path: str | None = None, error: str | None = None) -> None:
    con = _get_db()
    con.execute(
        "UPDATE jobs SET status=?, game_dir=COALESCE(?, game_dir), "
        "html_path=COALESCE(?, html_path), error=?, finished_at=? WHERE id=?",
        (status, game_dir, html_path, error,
         datetime.now().isoformat(timespec="seconds"), job_id),
    )
    con.commit()
    con.close()


def _run_generate_subprocess(job_id: int, pairs: list[dict], game_dir: str) -> None:
    """opencode 헤드리스 실행 → 산출물 검증 → 단일 HTML 번들."""
    try:
        cmd = [OPENCODE_BIN, "run", "--archived", "--auto"]
        if OPENCODE_MODEL:
            cmd += ["--model", OPENCODE_MODEL]
        cmd.append(_build_prompt(pairs, game_dir))
        proc = subprocess.run(cmd, cwd=str(WORD_GAME_DIR), timeout=GEN_TIMEOUT,
                              capture_output=True, text=True)
        tail = ((proc.stdout or "")[-700:] + "\n" + (proc.stderr or "")[-300:]).strip()

        ok, why = _verify_game_dir(game_dir)
        if proc.returncode == 0 and ok:
            out_dir = DATA_DIR / str(job_id)
            out_dir.mkdir(parents=True, exist_ok=True)
            html_path = out_dir / "game.html"
            _bundle_single_file(game_dir, html_path)
            _finish(job_id, "done", game_dir=game_dir, html_path=str(html_path))
        else:
            reason = why or f"opencode 종료 코드 {proc.returncode}"
            _finish(job_id, "error", error=f"{reason}\n--- opencode 출력 ---\n{tail}")
    except subprocess.TimeoutExpired:
        _finish(job_id, "error", error=f"생성 시간 초과 ({GEN_TIMEOUT}초)")
    except Exception as e:   # 방어: 어떤 예외든 job 을 error 로 종료
        _finish(job_id, "error", error=f"서버 오류: {e}")
    finally:
        GEN_LOCK.release()


# ── 페이지 ────────────────────────────────────────────────────────────
@router.get("/", response_class=HTMLResponse)
async def page(request: Request):
    return templates.TemplateResponse(request, "card_game/index.html")


# ── API ───────────────────────────────────────────────────────────────
class GenerateIn(BaseModel):
    raw_text: str = Field(..., min_length=1, max_length=20_000)


@router.post("/api/generate")
def api_generate(body: GenerateIn, background: BackgroundTasks):
    try:
        pairs, notice = _normalize_pairs(body.raw_text)
    except ValueError as e:
        raise HTTPException(400, str(e))

    if not GEN_LOCK.acquire(blocking=False):
        raise HTTPException(409, "다른 게임 생성이 진행 중입니다. 완료 후 다시 시도해 주세요.")

    game_dir = _next_game_dir_name()
    title = f"{pairs[0]['ko']} 외 {len(pairs) - 1}쌍" if len(pairs) > 1 else pairs[0]["ko"]
    try:
        con = _get_db()
        cur = con.execute(
            "INSERT INTO jobs (status, title, raw_input, pairs_json, n_pairs, notice, game_dir, created_at) "
            "VALUES ('running', ?, ?, ?, ?, ?, ?, ?)",
            (title, body.raw_text, json.dumps(pairs, ensure_ascii=False), len(pairs),
             notice, game_dir, datetime.now().isoformat(timespec="seconds")),
        )
        job_id = cur.lastrowid
        con.commit()
        con.close()
    except Exception:
        GEN_LOCK.release()
        raise

    background.add_task(_run_generate_subprocess, job_id, pairs, game_dir)
    return {"job_id": job_id, "game_dir": game_dir, "title": title,
            "n_pairs": len(pairs), "notice": notice, "pairs": pairs}


def _serialize_job(r: sqlite3.Row) -> dict:
    d = dict(r)
    if d["status"] == "done":
        d["play_url"] = f"/card_game/play/{d['id']}"
        d["download_url"] = f"/card_game/download/{d['id']}"
    d.pop("raw_input", None)
    return d


@router.get("/api/jobs")
def api_jobs(limit: int = 20):
    con = _get_db()
    rows = con.execute(
        "SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (max(1, min(limit, 100)),)
    ).fetchall()
    con.close()
    return {"items": [_serialize_job(r) for r in rows]}


@router.get("/api/jobs/{job_id}")
def api_job(job_id: int):
    con = _get_db()
    r = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    con.close()
    if not r:
        raise HTTPException(404, "job not found")
    return _serialize_job(r)


def _done_job_or_404(job_id: int) -> tuple[sqlite3.Row, Path]:
    con = _get_db()
    r = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    con.close()
    if not r:
        raise HTTPException(404, "job not found")
    if r["status"] != "done" or not r["html_path"]:
        raise HTTPException(409, "아직 생성이 완료되지 않았습니다")
    p = Path(r["html_path"])
    if not p.is_file():
        raise HTTPException(410, "결과 파일이 없습니다")
    return r, p


@router.get("/play/{job_id}", response_class=HTMLResponse)
def api_play(job_id: int):
    _, p = _done_job_or_404(job_id)
    return FileResponse(p, media_type="text/html")


@router.get("/download/{job_id}")
def api_download(job_id: int):
    r, p = _done_job_or_404(job_id)
    return FileResponse(p, media_type="text/html",
                        filename=f"cardgame_{r['game_dir'] or 'game'}.html")
