# CLAUDE.md

## 프로젝트 개요

**Portal** — FastAPI 기반 마케팅 SaaS 랜딩 플랫폼.
현재 **Doddle** (AI 기반 마케팅 자동화 서비스) 페이지를 호스팅한다.

---

## 기술 스택

| 레이어 | 기술 |
|--------|------|
| 백엔드 | Python 3.12, FastAPI 0.135, Uvicorn |
| 템플릿 | Jinja2 (서버사이드 렌더링) |
| 프론트엔드 | 바닐라 HTML/CSS/JS (빌드 스텝 없음) |
| DB | SQLite (`app/data/stock_all.db`) |
| 환경 관리 | venv (`./venv/`) |

---

## 디렉토리 구조

```
portal/
├── main.py                  # FastAPI 앱 진입점, 라우터 등록
├── run.sh                   # 서버 시작 스크립트
├── show_exchange_st.py      # Streamlit 환율 대시보드 (독립 스크립트)
└── app/
    ├── routers/
    │   └── doddle.py        # /doddle/* 엔드포인트
    ├── templates/
    │   └── doddle/
    │       ├── index.html   # 랜딩 페이지
    │       └── demo.html    # 데모 예약 폼
    ├── static/              # 정적 파일 (현재 비어 있음)
    └── data/
        └── stock_all.db    # SQLite DB
```

---

## API 엔드포인트

| 메서드 | 경로 | 설명 |
|--------|------|------|
| GET | `/health` | 헬스체크 |
| GET | `/doddle/` | Doddle 랜딩 페이지 |
| GET | `/doddle/demo` | 데모 예약 페이지 |
| — | `/static/` | 정적 파일 마운트 |

---

## 서버 실행

```bash
./run.sh
# uvicorn main:app --host 0.0.0.0 --port 8932 --reload
```

---

## 새 기능 추가 패턴

1. `app/routers/` 에 새 라우터 파일 생성
2. `app/templates/` 에 대응하는 HTML 템플릿 추가
3. `main.py` 에서 `app.include_router(...)` 로 등록

---

<!-- 여기에 추가 내용을 계속 작성하세요 -->
