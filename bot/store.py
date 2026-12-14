"""插件侧状态持久化：群绑定、提醒去重。JSON 单文件，读写带锁。"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path


class Store:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._data: dict = {"bindings": {}, "reminded": {}}
        self._load()

    def _load(self) -> None:
        try:
            if self._path.exists():
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._data.update(raw)
        except Exception:
            # 损坏时从空状态起步，不阻断启动
            pass

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            tmp.replace(self._path)
        except Exception:
            pass

    # ---------------- 群绑定 ----------------

    def bind(self, umo: str, project_id: int, pid: str, name: str) -> None:
        with self._lock:
            self._data["bindings"][umo] = {
                "project_id": int(project_id), "pid": pid, "name": name,
            }
            self._save()

    def unbind(self, umo: str) -> bool:
        with self._lock:
            existed = umo in self._data["bindings"]
            self._data["bindings"].pop(umo, None)
            if existed:
                self._save()
            return existed

    def binding(self, umo: str) -> dict | None:
        with self._lock:
            return self._data["bindings"].get(umo)

    def bindings_for_project(self, project_id: int) -> list[tuple[str, dict]]:
        with self._lock:
            return [(umo, info) for umo, info in self._data["bindings"].items()
                    if int(info.get("project_id") or 0) == int(project_id)]

    # ---------------- 提醒去重 ----------------

    def reminded(self, project_id: int, occurrence_id: int) -> bool:
        key = f"{int(project_id)}:{int(occurrence_id)}"
        with self._lock:
            return key in self._data["reminded"]

    def mark_reminded(self, project_id: int, occurrence_id: int) -> None:
        key = f"{int(project_id)}:{int(occurrence_id)}"
        with self._lock:
            self._data["reminded"][key] = int(time.time())
            # 保留最近 500 条，防膨胀
            items = sorted(self._data["reminded"].items(), key=lambda kv: kv[1])[-500:]
            self._data["reminded"] = dict(items)
            self._save()
