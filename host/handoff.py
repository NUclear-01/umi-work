"""分段开发接续（handoff）：把上游任务会话的声明产物/输入文件显式交接到下游会话。"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import time
from pathlib import Path

from host.session_store import SessionStore, check_sid

_SKIP_NAMES = {"session.json", "events.jsonl", ".task.lock"}
_TS_RE = re.compile(r"^(?P<base>.+)_(?P<stamp>\d{8}-\d{6})(?:_\d+)?$")


def _clean_name(name: str) -> str:
    s = str(name or "").strip()
    if not s or s in (".", "..") or "/" in s or "\\" in s:
        raise ValueError(f"交接文件名必须是纯文件名：{name!r}")
    return s


def canonical_handoff_name(name: str, strip_ts: bool = True) -> tuple[str, str]:
    """把带宿主时间戳的产物名还原成原名，返回 (归一化名, 时间戳串)。"""
    if not strip_ts:
        return name, ""
    p = Path(name)
    m = _TS_RE.match(p.stem)
    if not m:
        return name, ""
    return m.group("base") + p.suffix, m.group("stamp")


def _input_spec(manifest: dict) -> tuple[list[str], list[str], str, bool]:
    raw = (manifest or {}).get("inputs")
    if not isinstance(raw, dict):
        return [], [], "", False
    files = [_clean_name(x) for x in (raw.get("files") or [])]
    patterns = [str(x).strip() for x in (raw.get("patterns") or []) if str(x).strip()]
    for p in patterns:
        if "/" in p or "\\" in p or ".." in p:
            raise ValueError(f"inputs.patterns 只允许文件名通配符：{p!r}")
    return (files, patterns, str(raw.get("description") or ""),
            bool(raw.get("strip_timestamp", False)))


def input_presets(manifest: dict) -> list[dict]:
    raw = (manifest or {}).get("inputs")
    if not isinstance(raw, dict):
        return []
    out = []
    for p in raw.get("presets") or []:
        if isinstance(p, dict) and p.get("id") and p.get("label"):
            out.append({
                "id": str(p["id"]), "label": str(p["label"]),
                "description": str(p.get("description") or ""),
                "files": [str(x) for x in (p.get("files") or [])],
                "patterns": [str(x) for x in (p.get("patterns") or [])],
            })
    return out


class HandoffService:
    def __init__(self, store: SessionStore, manifest_provider):
        self.store = store
        self.manifest_provider = manifest_provider

    def _search_dirs(self, kind: str, sid: str, meta: dict) -> list[Path]:
        base = self.store.dir_for(kind, sid)
        dirs = [base / "outputs", base / "uploads"]
        wname = str(meta.get("workdir") or "").strip()
        if wname and "/" not in wname and "\\" not in wname:
            dirs.append(base / wname)
        for sub in sorted(base.iterdir()) if base.is_dir() else []:
            if sub.is_dir() and sub.name.endswith("_work") and sub not in dirs:
                dirs.append(sub)
        return [d for d in dirs if d.is_dir()]

    @staticmethod
    def _pick_latest(paths: list[Path]) -> Path:
        def key(p: Path):
            _canon, stamp = canonical_handoff_name(p.name, True)
            mtime = p.stat().st_mtime if p.exists() else 0.0
            return (stamp, mtime, p.name)
        return max(paths, key=key)

    def _find_file(self, name: str, search_dirs: list[Path], strip_ts: bool = False) -> tuple[str, Path | None]:
        canon_target = canonical_handoff_name(name, strip_ts)[0]
        for d in search_dirs:
            p = d / canon_target
            if p.is_file():
                return canon_target, p
        if not strip_ts:
            return canon_target, None
        cands = [p for d in search_dirs for p in d.iterdir()
                 if p.is_file() and canonical_handoff_name(p.name, True)[0] == canon_target]
        return canon_target, (self._pick_latest(cands) if cands else None)

    def _find_pattern(self, pattern: str, search_dirs: list[Path],
                      strip_ts: bool = False) -> list[tuple[str, Path]]:
        by_target: dict[str, list[Path]] = {}
        order: list[str] = []
        for d in search_dirs:
            for p in sorted(d.iterdir()):
                if not p.is_file() or p.name in _SKIP_NAMES:
                    continue
                canon = canonical_handoff_name(p.name, strip_ts)[0]
                if fnmatch.fnmatch(canon, pattern):
                    if canon not in by_target:
                        by_target[canon] = []
                        order.append(canon)
                    if p not in by_target[canon]:
                        by_target[canon].append(p)
        out = []
        for canon in order:
            paths = by_target[canon]
            out.append((canon, self._pick_latest(paths) if strip_ts else paths[0]))
        return out

    def _match_for_manifest(self, manifest: dict, kind: str, sid: str, meta: dict) -> tuple[list[str], list[str], int]:
        files_req, pats_req, _desc, strip_ts = _input_spec(manifest)
        search_dirs = self._search_dirs(kind, sid, meta)
        found_names: list[str] = []
        missing: list[str] = []
        for name in files_req:
            target, hit = self._find_file(name, search_dirs, strip_ts)
            if hit:
                if target not in found_names:
                    found_names.append(target)
            else:
                missing.append(name)
        for pat in pats_req:
            hits = self._find_pattern(pat, search_dirs, strip_ts)
            if not hits:
                missing.append(pat)
            for target, _h in hits:
                if target not in found_names:
                    found_names.append(target)
        outputs_dir = self.store.dir_for(kind, sid) / "outputs"
        out_count = len([p for p in outputs_dir.iterdir() if p.is_file() and p.name not in _SKIP_NAMES]) if outputs_dir.is_dir() else 0
        return found_names, missing, out_count

    def _preset_match_map(self, presets: list[dict], search_dirs: list[Path],
                          strip_ts: bool) -> dict:
        out = {}
        for p in presets:
            chosen = {}
            missing = []
            for name in p["files"]:
                target, hit = self._find_file(name, search_dirs, strip_ts)
                if hit:
                    chosen[target] = hit
                else:
                    missing.append(name)
            for pat in p["patterns"]:
                hits = self._find_pattern(pat, search_dirs, strip_ts)
                if not hits:
                    missing.append(pat)
                for target, h in hits:
                    chosen.setdefault(target, h)
            out[p["id"]] = {"ok": not missing, "missing": missing, "matched": sorted(chosen.keys())}
        return out

    def candidates(self, target_task_id: str, *, variant: str = "",
                   owner: str | None = None, include_all: bool = False,
                   limit: int = 30) -> list[dict]:
        target_manifest = self.manifest_provider(target_task_id, variant)
        if not target_manifest:
            raise ValueError(f"未知任务：{target_task_id}")
        files_req, pats_req, desc, strip_ts = _input_spec(target_manifest)
        presets = input_presets(target_manifest)
        sessions = self.store.list_sessions("task", owner=owner, include_all=include_all, limit=100)
        out = []
        for s in sessions:
            src_kind, src_dir = self.store.find_dir(s["sid"])
            if src_kind != "task":
                continue
            meta = self.store.read_meta("task", s["sid"])
            found, missing, out_count = self._match_for_manifest(target_manifest, src_kind, s["sid"], meta)
            has_req = bool(files_req or pats_req)
            match_ok = (not missing and bool(found)) if has_req else (out_count > 0)
            preset_match = self._preset_match_map(
                presets, self._search_dirs(src_kind, s["sid"], meta), strip_ts) if presets else {}
            if presets:
                match_ok = any(pm["ok"] for pm in preset_match.values())
            out.append({
                "sid": s["sid"], "task_id": s.get("task_id") or "",
                "title": s.get("title") or "", "owner": s.get("owner") or "",
                "status": s.get("status") or "", "updated_at": s.get("updated_at") or 0,
                "matched_files": found, "missing_files": missing, "outputs_count": out_count,
                "match_ok": match_ok, "preset_match": preset_match,
                "requirements": desc or ("、".join(files_req + pats_req) or "上游任务交付物"),
            })
        out.sort(key=lambda c: (0 if c["match_ok"] else 1, len(c["missing_files"]), -float(c["updated_at"] or 0)))
        return out[:int(limit)]

    def apply_handoff(self, target_sid: str, source_sid: str,
                      *, files: list[str] | None = None, preset: str | None = None) -> dict:
        check_sid(target_sid)
        check_sid(source_sid)
        if target_sid == source_sid:
            raise ValueError("不能把会话交接给它自己")
        t_kind, t_dir = self.store.find_dir(target_sid)
        s_kind, s_dir = self.store.find_dir(source_sid)
        if t_kind != "task" or s_kind != "task":
            raise ValueError("分段交接只在任务会话之间进行（目标与来源都必须是任务会话）")
        t_meta = self.store.read_meta("task", target_sid)
        s_meta = self.store.read_meta("task", source_sid)
        manifest = self.manifest_provider(str(t_meta.get("task_id") or ""), str(t_meta.get("variant") or "")) or {}
        files_req, pats_req, _desc, strip_ts = _input_spec(manifest)
        presets = input_presets(manifest)
        if preset and not presets:
            raise ValueError("目标会话尚未指定支持继承档位的任务类型（task_id 为空或不支持 presets），请先在弹窗选择已明确任务类型的任务会话")
        preset_id = ""
        preset_label = ""
        preset_obj = None
        if presets:
            preset_id = str(preset or presets[0]["id"])
            preset_obj = next((p for p in presets if p["id"] == preset_id), None)
            if preset_obj is None:
                raise ValueError(f"未知的接续继承档位：{preset_id!r}（可选：{'、'.join(p['id'] for p in presets)}）")
            preset_label = preset_obj["label"]
            files_req, pats_req = list(preset_obj["files"]), list(preset_obj["patterns"])
        search_dirs = self._search_dirs("task", source_sid, s_meta)

        chosen: dict[str, Path] = {}
        matched_targets: set[str] = set()
        has_req = bool(files_req or pats_req)
        if files is not None:
            for raw_name in files:
                target, hit = self._find_file(_clean_name(raw_name), search_dirs, strip_ts)
                if hit:
                    chosen[target] = hit
                    matched_targets.add(target)
        elif has_req:
            for name in files_req:
                target, hit = self._find_file(name, search_dirs, strip_ts)
                if hit:
                    chosen[target] = hit
                    matched_targets.add(target)
            for pat in pats_req:
                hits = self._find_pattern(pat, search_dirs, strip_ts)
                for target, h in hits:
                    chosen.setdefault(target, h)
                    matched_targets.add(target)
        else:
            out_dir = s_dir / "outputs"
            if out_dir.is_dir():
                for p in sorted(out_dir.iterdir()):
                    if p.is_file() and p.name not in _SKIP_NAMES:
                        chosen[p.name] = p

        uploads = t_dir / "uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        # 清理上一次 handoff 拷入、但这次所选继承档位不再需要的旧文件（只清理记录里的 handoff 文件，不碰用户手动上传）
        old_handoff = set(t_meta.get("handoff_files") or [])
        for stale in sorted(old_handoff - set(chosen.keys())):
            sp = uploads / _clean_name(stale)
            if sp.is_file():
                try:
                    sp.unlink()
                except OSError:
                    pass

        copied = []
        for name, src in sorted(chosen.items()):
            dst = uploads / name
            tmp = uploads / (name + ".handoff.tmp")
            shutil.copyfile(src, tmp)
            os.replace(tmp, dst)
            copied.append(name)

        choice_file = uploads / ".handoff_choice.json"
        if presets or preset:
            ctmp = uploads / ".handoff_choice.json.tmp"
            ctmp.write_text(json.dumps({"preset": preset_id, "label": preset_label, "ts": time.time()},
                                       ensure_ascii=False), encoding="utf-8")
            os.replace(ctmp, choice_file)
        elif choice_file.is_file():
            try:
                choice_file.unlink()
            except OSError:
                pass

        if files is not None:
            missing = []
        else:
            missing = [n for n in files_req if canonical_handoff_name(n, strip_ts)[0] not in matched_targets]
            missing += [pat for pat in pats_req
                        if not any(fnmatch.fnmatch(c, pat) for c in matched_targets)]
        entry = {"from_sid": source_sid, "from_task": s_meta.get("task_id") or "",
                 "from_title": s_meta.get("title") or "", "files": copied, "ts": time.time()}
        lineage = list(t_meta.get("lineage") or [])
        lineage.append(entry)
        self.store.update_meta("task", target_sid, lineage=lineage[-50:], handoff_files=copied)
        return {"ok": True, "copied": copied, "missing": missing, "lineage": entry,
                "preset": preset_id, "preset_label": preset_label}
