# CLAUDE.md

## 프로젝트 개요

**Portal** — 개인용 포털 서버 (FastAPI).
Doddle 랜딩 페이지, 환율 대시보드, 항공권 가격 모니터 등의 위젯을 호스팅한다.

---

## 기술 스택

| 레이어 | 기술 |
|--------|------|
| 백엔드 | Python 3.12, FastAPI, Uvicorn (uv로 관리) |
| 템플릿 | Jinja2 (서버사이드 렌더링) |
| 프론트엔드 | 바닐라 HTML/CSS/JS (빌드 스텝 없음, SortableJS만 로컬 서빙) |
| DB | SQLite (`app/data/*.db`) |
| 설정/시크릿 | `flights.yaml`, `discord_webhook.txt` (프로젝트 루트) |

---

## 디렉토리 구조

```
PortalServer/
├── main.py                  # FastAPI 앱 진입점, 라우터 등록
├── run.sh                   # 서버 시작 스크립트 (포트 점유 프로세스 정리 후 uvicorn)
├── flights.yaml             # 항공 모니터 검색 설정 (config_manager가 CRUD)
├── flights2.yaml            # 유연 일정 항공 모니터2 설정 (config_manager2가 CRUD)
├── discord_webhook.txt      # Discord 웹훅 URL (gitignore, 시크릿)
├── scripts/
│   ├── flight_watch.py      # 항공권 크롤러 (kr.trip.com, Playwright) — cron + 서버 양쪽에서 사용
│   ├── flight_watch.sh      # cron용 래퍼 (crontab에서 절대경로 호출)
│   ├── flight_watch2.py     # 유연 일정 크롤러 (배치/단일 Playwright, 안전 지연 적용)
│   ├── flight_watch2.sh     # cron용 래퍼 (flights2.yaml 활성 여정 일괄 스캔)
│   └── show_exchange_st.py  # Streamlit 환율 대시보드 (독립, 참조 없음)
└── app/
    ├── laa_engine.py        # LAA 전략 계산 엔진 (strategy.db 기반)
    ├── haa_engine.py        # HAA(Keller 13612U, TIP canary) 전략 계산 엔진 (strategy.db 기반)
    ├── vdm_engine.py        # 변형 듀얼 모멘텀(VDM) 전략 계산 엔진 (strategy.db 기반)
    ├── config_manager.py    # flights.yaml CRUD (flock + 원자적 쓰기)
    ├── config_manager2.py   # flights2.yaml CRUD (flock + 원자적 쓰기)
    ├── routers/
    │   ├── doddle.py        # /doddle/*
    │   ├── card_game.py     # /card_game/* (카드게임 생성: opencode run 헤드리스 → 단일 HTML 번들)
    │   ├── exchange_rate.py # /exchange_rate/*
    │   ├── flight_monitor.py# /flight_monitor/* (스캔은 subprocess로 flight_watch.py 실행)
    │   └── flight_monitor2.py# /flight_monitor2/* (유연 일정 모니터 대시보드)
    ├── templates/           # 페이지별 HTML
    ├── static/              # 정적 파일 (sortable.min.js)
    └── data/
        ├── flights.db       # 항공 관측/스캔 이력 (observations, scans, journey_scans)
        ├── strategy.db      # 전략 공용 시장/매크로 DB (assets, daily_prices, macro_observations, cash_rates)
        ├── card_games.db    # 카드게임 생성 job 이력
        ├── card_games/      # 생성된 단일 HTML 게임 (job_id/game.html)
        └── stock_all.db     # 기타 데이터
```

---

## 서버 실행

```bash
./run.sh        # 기본 포트 8932 (PORT 환경변수로 변경)
```

cron:
- Flight Monitor 1: 매일 8/12/20시에 `scripts/flight_watch.sh` 실행
- Flight Monitor 2: 매일 7/14/20시에 `scripts/flight_watch2.sh` 실행 (flights2.yaml 기준)

---

## 새 기능 추가 패턴

1. `app/routers/` 에 새 라우터 파일 생성
2. `app/templates/<이름>/` 에 대응하는 HTML 템플릿 추가
3. `main.py` 에서 `app.include_router(...)` 로 등록
4. 크롤링 등 헤비 작업은 `scripts/` 의 독립 스크립트로 분리하고,
   서버에서는 BackgroundTasks + subprocess 로 실행 (flight_monitor 패턴 참고)
5. 외부 에이전트 헤드리스 실행은 card_game 패턴 참고:
   BackgroundTasks + subprocess 로 `opencode run --archived --auto "<프롬프트>"` 실행
   (cwd=작업 디렉토리, timeout 600s, 동시 1건 잠금, 산출물 검증 후 결과 파일 생성)
