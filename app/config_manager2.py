"""
config_manager2.py — flights2.yaml CRUD (Flight Monitor 2)

- 여정(출발 가능 기간 + 여행 기간 + 출발/도착지 + 직항여부) 관리
- 원자적 쓰기 (tmp + rename) + fcntl 잠금으로 동시성 보호
- ID 기반 CRUD (추가, 목록 조회, 삭제)
"""
from __future__ import annotations
import fcntl
import os
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

import yaml

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "flights2.yaml"


@dataclass
class Journey:
    id: str
    origin: str
    dest: str
    start_date: str
    end_date: str
    duration_days: int
    direct_only: bool = True
    note: str = ""
    created_at: str = ""

    def generate_date_pairs(self) -> list[tuple[str, str]]:
        """출발 가능 시작일~종료일까지 각 날짜에 대해 (출발일, 귀국일) 쌍을 생성.
        귀국일 = 출발일 + duration_days
        """
        try:
            start = datetime.strptime(self.start_date, "%Y-%m-%d").date()
            end = datetime.strptime(self.end_date, "%Y-%m-%d").date()
        except Exception:
            return []
        if start > end:
            return []
        pairs = []
        curr = start
        while curr <= end:
            out_d = curr.strftime("%Y-%m-%d")
            ret_d = (curr + timedelta(days=self.duration_days)).strftime("%Y-%m-%d")
            pairs.append((out_d, ret_d))
            curr += timedelta(days=1)
        return pairs


# ── 프로세스 간 잠금 (flock) ───────────────────────────────────────────
@contextmanager
def _file_lock(path: Path):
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


# ── 읽기 ───────────────────────────────────────────────────────────────
def _load_unlocked(path: Path) -> list[Journey]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    items = raw.get("journeys", []) or []
    out: list[Journey] = []
    for it in items:
        try:
            out.append(Journey(
                id=str(it.get("id") or ""),
                origin=str(it["origin"]).upper().strip(),
                dest=str(it["dest"]).upper().strip(),
                start_date=str(it["start_date"]).strip(),
                end_date=str(it["end_date"]).strip(),
                duration_days=int(it["duration_days"]),
                direct_only=bool(it.get("direct_only", True)),
                note=str(it.get("note", "") or ""),
                created_at=str(it.get("created_at", "") or ""),
            ))
        except (KeyError, TypeError, ValueError) as e:
            import sys
            print(f"[config_manager2] skip invalid entry {it!r}: {e}", file=sys.stderr)
    return out


def load(path: Path | str = DEFAULT_PATH) -> list[Journey]:
    p = Path(path)
    with _file_lock(p):
        return _load_unlocked(p)


def find(journey_id: str, path: Path | str = DEFAULT_PATH) -> Journey | None:
    for j in load(path):
        if j.id == journey_id:
            return j
    return None


# ── 쓰기 ───────────────────────────────────────────────────────────────
def _save_unlocked(items: list[Journey], path: Path) -> None:
    raw = {"journeys": [asdict(j) for j in items]}
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        yaml.safe_dump(raw, f, allow_unicode=True, sort_keys=False, default_flow_style=False)
    os.replace(tmp, path)


def add(item: Journey, path: Path | str = DEFAULT_PATH) -> Journey:
    p = Path(path)
    if not item.id:
        base_slug = f"{item.origin}_{item.dest}_{item.duration_days}d_{item.start_date.replace('-', '')}_{item.end_date.replace('-', '')}"
        item.id = f"{base_slug}_{uuid.uuid4().hex[:6]}"
    if not item.created_at:
        item.created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with _file_lock(p):
        items = _load_unlocked(p)
        # ID 중복 방지
        if any(j.id == item.id for j in items):
            item.id = f"{item.id}_{uuid.uuid4().hex[:4]}"
        items.append(item)
        _save_unlocked(items, p)
    return item


def delete(journey_id: str, path: Path | str = DEFAULT_PATH) -> bool:
    p = Path(path)
    with _file_lock(p):
        items = _load_unlocked(p)
        new = [j for j in items if j.id != journey_id]
        if len(new) == len(items):
            return False
        _save_unlocked(new, p)
    return True
