"""RelayQueue：旁路中继的原子队列状态机（queued → delivered / cancelled）。"""

from __future__ import annotations

import threading
import time
from copy import deepcopy

_MAX_KEEP_PER_TARGET = 100


class RelayQueue:
    def __init__(self):
        self._lock = threading.RLock()
        self._by_id: dict[str, dict] = {}
        self._order: dict[str, list[str]] = {}
        self._seq = 0

    def propose(self, target: str, text: str) -> dict:
        target = str(target or "").strip()
        text = str(text or "").strip()
        if not target:
            return {"ok": False, "error": "目标会话为空"}
        if not text:
            return {"ok": False, "error": "转述内容为空，请先向用户问清楚要传达什么"}
        with self._lock:
            ids = self._order.setdefault(target, [])
            for rid in ids:
                it = self._by_id[rid]
                if it["status"] == "queued" and it["text"] == text:
                    return {"ok": True, "relay_id": rid, "status": "queued", "duplicate": True, "item": deepcopy(it)}
            self._seq += 1
            rid = f"r{self._seq}"
            item = {"id": rid, "target": target, "text": text, "status": "queued",
                    "created_at": time.time(), "delivered_at": None, "cancelled_at": None,
                    "delivery_info": {}, "note": ""}
            self._by_id[rid] = item
            ids.append(rid)
            self._trim_locked(target)
            return {"ok": True, "relay_id": rid, "status": "queued", "duplicate": False, "item": deepcopy(item)}

    def cancel(self, target: str, relay_id: str) -> dict:
        with self._lock:
            item = self._by_id.get(str(relay_id or ""))
            if not item or item["target"] != str(target or ""):
                return {"ok": False, "reason": "not_found", "error": "找不到这条中继记录"}
            if item["status"] == "delivered":
                return {"ok": False, "reason": "already_delivered", "status": "delivered",
                        "error": "对方已经取走了这条消息，无法撤回；如需纠正可以再发一条补充说明", "item": deepcopy(item)}
            if item["status"] == "cancelled":
                return {"ok": False, "reason": "already_cancelled", "status": "cancelled",
                        "error": "这条消息之前已经撤销了", "item": deepcopy(item)}
            item["status"] = "cancelled"
            item["cancelled_at"] = time.time()
            return {"ok": True, "status": "cancelled", "item": deepcopy(item)}

    def drain(self, target: str, info: dict | None = None) -> list[str]:
        info = dict(info or {})
        with self._lock:
            ids = self._order.get(str(target or ""), [])
            out = []
            for rid in ids:
                item = self._by_id[rid]
                if item["status"] == "queued":
                    item["status"] = "delivered"
                    item["delivered_at"] = time.time()
                    item["delivery_info"] = dict(info)
                    out.append(item["text"])
            return out

    def list_items(self, target: str, limit: int = 30) -> list[dict]:
        with self._lock:
            ids = self._order.get(str(target or ""), [])[-int(limit):]
            return [deepcopy(self._by_id[rid]) for rid in ids]

    def snapshot(self, target: str, active: bool = False) -> dict:
        with self._lock:
            items = self.list_items(target, 40)
            pending = sum(1 for it in items if it["status"] == "queued")
            return {"active": bool(active), "pending": pending, "seq": self._seq, "items": items}

    def export_target(self, target: str) -> dict:
        with self._lock:
            ids = self._order.get(str(target or ""), [])
            items = [deepcopy(self._by_id[rid]) for rid in ids]
            max_n = max([int(r[1:]) for r in ids] or [0])
            return {"seq": max_n, "items": items}

    def import_target(self, target: str, data: dict) -> None:
        with self._lock:
            tkey = str(target)
            for old_rid in self._order.get(tkey, []):
                self._by_id.pop(old_rid, None)
            self._order[tkey] = []
            for it in (data or {}).get("items") or []:
                if not isinstance(it, dict) or not it.get("id"):
                    continue
                cp = deepcopy(it)
                cp["target"] = tkey
                rid = str(cp["id"])
                while rid in self._by_id:
                    self._seq += 1
                    rid = f"r{self._seq}"
                cp["id"] = rid
                self._by_id[rid] = cp
                self._order[tkey].append(rid)
            self._seq = max(self._seq, int((data or {}).get("seq") or 0),
                            max([int(r[1:]) for r in self._order[str(target)] if r.startswith("r") and r[1:].isdigit()] or [0]))
            self._trim_locked(str(target))

    def _trim_locked(self, target: str) -> None:
        ids = self._order.get(target, [])
        while len(ids) > _MAX_KEEP_PER_TARGET:
            drop_idx = next((i for i, rid in enumerate(ids) if self._by_id[rid]["status"] != "queued"), 0)
            rid = ids.pop(drop_idx)
            self._by_id.pop(rid, None)
