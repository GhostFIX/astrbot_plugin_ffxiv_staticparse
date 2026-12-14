"""访问内嵌 FastAPI 实例的轻量客户端（文字降级路径用，与出图页同一份数据口径）。"""

from __future__ import annotations

import json
import urllib.error
import urllib.request


class InternalClient:
    def __init__(self, port: int, timeout: float = 15.0) -> None:
        self.base = f"http://127.0.0.1:{int(port)}/api/v1"
        self.timeout = timeout

    def get(self, path: str) -> dict | list | None:
        url = self.base + path
        req = urllib.request.Request(url)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                text = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                payload = json.loads(exc.read().decode("utf-8"))
                detail = payload.get("detail", "") if isinstance(payload, dict) else ""
            except Exception:
                pass
            raise RuntimeError(detail or f"HTTP {exc.code}") from exc
        return json.loads(text) if text else None

    def post(self, path: str, body: dict) -> dict | list | None:
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data,
                                     headers={"Content-Type": "application/json"},
                                     method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                text = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                payload = json.loads(exc.read().decode("utf-8"))
                detail = payload.get("detail", "") if isinstance(payload, dict) else ""
            except Exception:
                pass
            raise RuntimeError(detail or f"HTTP {exc.code}") from exc
        return json.loads(text) if text else None
