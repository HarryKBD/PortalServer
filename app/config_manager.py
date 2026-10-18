"""
config_manager.py — flights.yaml CRUD

- 스캐너 / UI / FastAPI 가 공유하는 단일 진입점
- 원자적 쓰기 (tmp + rename) + fcntl 잠금으로 동시성 보호
- (origin, dest, out_date, return_date) 4-tuple 이 자연 키

주의 (macOS):
  flock(2) 은 OFD(Open File Description) 단위라서 같은 프로세스 안에서
  같은 파일을 두 번 open() 하면 서로 다른 락으로 취급됨 → 데드락.
  따라서 락 보유 안에서 다시 load()를 부를 때는 _load_unlocked 를 써야 한다.
"""
from __future__ import annotations
import fcntl
import os
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "flights.yaml"


@dataclass
class Search:
    origin: str
    dest: str
    out_date: str
    return_date: str
    target_krw: int = 500_000
    note: str = ""
    enabled: bool = True
    direct_only: bool = True

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (self.origin, self.dest, self.out_date, self.return_date)

    @property
    def slug(self) -> str:
        return f"{self.origin}-{self.dest}-{self.out_date}-{self.return_date}"


# ── 프로세스 간 잠금 (flock) ───────────────────────────────────────────
@contextmanager
def _file_lock(path: Path):
    """flock 으로 다른 프로세스(스캐너·cron·UI)와 직렬화."""
    lock_path = path.with_suffix(path.suffix + ".lock")
    lock_path.touch(exist_ok=True)
    fd = os.open(str(lock_path), os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


# ── 읽기 (락 보유 컨텍스트에서만 호출!) ───────────────────────────────
def _load_unlocked(path: Path) -> list[Search]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    items = raw.get("searches", []) or []
    out: list[Search] = []
    for it in items:
        try:
            out.append(Search(
                origin=it["origin"].upper(),
                dest=it["dest"].upper(),
                out_date=str(it["out_date"]),
                return_date=str(it["return_date"]),
                target_krw=int(it.get("target_krw", 500_000) or 500_000),
                note=str(it.get("note", "") or ""),
                enabled=bool(it.get("enabled", True)),
                direct_only=bool(it.get("direct_only", True)),
            ))
        except (KeyError, TypeError, ValueError) as e:
            import sys
            print(f"[config_manager] skip invalid entry {it!r}: {e}", file=sys.stderr)
    return out


def load(path: Path | str = DEFAULT_PATH) -> list[Search]:
    p = Path(path)
    with _file_lock(p):
        return _load_unlocked(p)


def load_enabled(path: Path | str = DEFAULT_PATH) -> list[Search]:
    return [s for s in load(path) if s.enabled]


def find(origin: str, dest: str, out_date: str, return_date: str,
         path: Path | str = DEFAULT_PATH) -> Search | None:
    k = (origin.upper(), dest.upper(), out_date, return_date)
    for s in load(path):
        if s.key == k:
            return s
    return None


# ── 쓰기 ───────────────────────────────────────────────────────────────
def _save_unlocked(items: list[Search], path: Path) -> None:
    raw = {"searches": [asdict(s) for s in items]}
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        yaml.safe_dump(raw, f, allow_unicode=True, sort_keys=False, default_flow_style=False)
    os.replace(tmp, path)


def save_all(items: list[Search], path: Path | str = DEFAULT_PATH) -> None:
    p = Path(path)
    with _file_lock(p):
        _save_unlocked(items, p)


def add(item: Search, path: Path | str = DEFAULT_PATH) -> Search:
    p = Path(path)
    with _file_lock(p):
        items = _load_unlocked(p)
        if any(s.key == item.key for s in items):
            raise ValueError(f"이미 등록된 검색입니다: {item.key}")
        items.append(item)
        _save_unlocked(items, p)
    return item


def update(item: Search, path: Path | str = DEFAULT_PATH) -> Search:
    p = Path(path)
    with _file_lock(p):
        items = _load_unlocked(p)
        for i, s in enumerate(items):
            if s.key == item.key:
                items[i] = item
                _save_unlocked(items, p)
                return item
        raise ValueError(f"존재하지 않는 검색입니다: {item.key}")


def delete(origin: str, dest: str, out_date: str, return_date: str,
           path: Path | str = DEFAULT_PATH) -> bool:
    p = Path(path)
    with _file_lock(p):
        items = _load_unlocked(p)
        k = (origin.upper(), dest.upper(), out_date, return_date)
        new = [s for s in items if s.key != k]
        if len(new) == len(items):
            return False
        _save_unlocked(new, p)
    return True


def reorder(keys: list[tuple[str, str, str, str]],
            path: Path | str = DEFAULT_PATH) -> list[Search]:
    """검색 카드 순서를 keys 순서대로 재배치해 저장.

    keys 는 새 순서대로 정렬된 (origin, dest, out_date, return_date) 튜플 목록.
    현재 등록된 검색 목록과 정확히 일치해야 한다(누락·중간·추가 모두 거부) —
    실수로 항목을 잃지 않도록 하기 위함.
    """
    p = Path(path)
    with _file_lock(p):
        items = _load_unlocked(p)
        if sorted(keys) != sorted(s.key for s in items):
            raise ValueError("reorder keys 가 현재 검색 목록과 일치하지 않습니다")
        index = {s.key: s for s in items}
        new = [index[k] for k in keys]
        _save_unlocked(new, p)
        return new


def toggle(origin: str, dest: str, out_date: str, return_date: str,
           path: Path | str = DEFAULT_PATH) -> Search | None:
    p = Path(path)
    with _file_lock(p):
        items = _load_unlocked(p)
        k = (origin.upper(), dest.upper(), out_date, return_date)
        for s in items:
            if s.key == k:
                s.enabled = not s.enabled
                _save_unlocked(items, p)
                return s
    return None