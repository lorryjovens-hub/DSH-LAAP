"""外部真值层（G2）：不靠自评，用可独立复核的本地证据给行动打分。

原则：
- 只有在存在与"模型报告的成功/失败"无关的证据时才给分；
- 给不出独立证据时返回 ``score=None``，绝不把模型自报当成真值；
- 每条判定都留下 evidence 字符串，可被审计。

能独立复核的：
- 文件类工具：行动前记下路径/大小/哈希，行动后重新读盘比对（写了没变＝假成功）；
- shell 类工具：从输出里读真实退出码；
- 测试类命令：从输出里读 passed/failed 计数。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

FILE_TOOLS = {
    "read": "read",
    "read_file": "read",
    "write": "write",
    "write_file": "write",
    "edit": "edit",
    "edit_file": "edit",
    "create": "write",
    "multi_edit": "edit",
}
SHELL_TOOLS = {"bash", "shell", "exec", "run", "command", "terminal_run"}
EXIT_RE = re.compile(r"\[?exit[ _-]?code[:\s]+(-?\d+)\]?", re.I)
PASSED_RE = re.compile(r"(\d+)\s+passed", re.I)
FAILED_RE = re.compile(r"(\d+)\s+failed", re.I)
PATH_KEYS = ("file_path", "path", "target", "filename", "file")


def _sha1(path: Path, limit: int = 1 << 20) -> str:
    h = hashlib.sha1()
    try:
        with open(path, "rb") as fh:
            remaining = limit
            while remaining > 0:
                chunk = fh.read(min(65536, remaining))
                if not chunk:
                    break
                h.update(chunk)
                remaining -= len(chunk)
    except Exception:  # noqa: BLE001
        return ""
    return h.hexdigest()[:16]


def _path_from(args: Any) -> str:
    if not isinstance(args, dict):
        return ""
    for key in PATH_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _output_text(output: Any, limit: int = 4000) -> str:
    if output is None:
        return ""
    if isinstance(output, str):
        return output[:limit]
    try:
        return json.dumps(output, ensure_ascii=False)[:limit]
    except Exception:  # noqa: BLE001
        return str(output)[:limit]


def resolve_outcome(verdict: Optional[Dict[str, Any]], tool_ok: bool) -> Dict[str, Any]:
    """Collapse independent truth and the tool-layer OK flag into one outcome.

    The DSH hook's ``ok`` means "the tool call completed without a tool-layer
    error", not "the semantic action succeeded" (a shell command may exit
    non-zero while the call itself is not an error). An independent verdict is
    authoritative when present; otherwise an execution failure is authoritative
    and execution-layer OK is recorded as an unverified success.
    """
    verdict = verdict if isinstance(verdict, dict) else {}
    score = verdict.get("score")
    independent = bool(verdict.get("independent")) and isinstance(score, (int, float))
    if independent:
        success = float(score) >= 0.5
        basis = "independent"
    elif not tool_ok:
        success = False
        basis = "execution_failure"
    else:
        success = True
        basis = "unverified_execution_ok"
    return {
        "success": success,
        "basis": basis,
        "independent": independent,
        "score": float(score) if independent else (1.0 if success else 0.0),
    }


class GroundTruth:
    """给每个行动判真值：independent=True 时才拿来校准。"""

    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir) / "ground_truth"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.dir / "verdicts.jsonl"
        self.stats_path = self.dir / "stats.json"
        self.verdicts: List[Dict[str, Any]] = []
        self.stats: Dict[str, Any] = {
            "n": 0,
            "independent": 0,
            "agreed": 0,
            "disagreed": 0,
            "file_checks": 0,
            "exit_codes": 0,
        }
        self._load()

    # ── 持久化 ─────────────────────────────────────────────────────────
    def _load(self) -> None:
        try:
            if self.stats_path.exists():
                data = json.loads(self.stats_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self.stats.update({k: data.get(k, v) for k, v in self.stats.items()})
        except Exception:  # noqa: BLE001
            pass
        try:
            if self.log_path.exists():
                lines = self.log_path.read_text(encoding="utf-8").splitlines()[-400:]
                for line in lines:
                    if line.strip():
                        self.verdicts.append(json.loads(line))
        except Exception:  # noqa: BLE001
            self.verdicts = []

    def _save(self) -> None:
        try:
            self.stats_path.write_text(json.dumps(self.stats, ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    # ── 行动前快照 ─────────────────────────────────────────────────────
    def snapshot(self, tool: str, args: Any) -> Dict[str, Any]:
        """行动前记录可复核的现场（只读盘，不改任何东西）。"""
        snap: Dict[str, Any] = {"tool": str(tool or ""), "at": time.time()}
        path = _path_from(args)
        if not path:
            return snap
        try:
            file_path = Path(path)
            snap["path"] = str(file_path)
            if file_path.exists() and file_path.is_file():
                snap["exists"] = True
                snap["size"] = file_path.stat().st_size
                snap["mtime"] = file_path.stat().st_mtime
                snap["sha1"] = _sha1(file_path)
            else:
                snap["exists"] = False
        except Exception:  # noqa: BLE001
            pass
        return snap

    # ── 行动后判定 ─────────────────────────────────────────────────────
    def adjudicate(
        self,
        tool: str,
        args: Any,
        ok: bool,
        output: Any = "",
        pre: Optional[Dict[str, Any]] = None,
        capability: str = "",
    ) -> Dict[str, Any]:
        tool = str(tool or "")
        pre = pre or {}
        text = _output_text(output)
        evidence: List[str] = []
        score: Optional[float] = None
        independent = False

        # 1) 文件类：重新读盘，不信工具自报
        if tool in FILE_TOOLS and pre.get("path"):
            file_path = Path(str(pre["path"]))
            exists = False
            try:
                exists = file_path.exists() and file_path.is_file()
            except Exception:  # noqa: BLE001
                exists = False
            kind = FILE_TOOLS[tool]
            size = file_path.stat().st_size if exists else 0
            sha = _sha1(file_path) if exists else ""
            changed = exists and (not pre.get("exists") or sha != str(pre.get("sha1") or ""))
            if kind == "write":
                score = 1.0 if changed else 0.0
                evidence.append(
                    f"文件{'已变更' if changed else '未变更'}（size {pre.get('size')}→{size}）"
                )
                independent = True
                self.stats["file_checks"] += 1
            elif kind == "edit":
                score = 1.0 if changed else 0.0
                evidence.append(
                    f"文件{'已变更' if changed else '未变更'}（sha {str(pre.get('sha1'))[:8]}→{sha[:8]}）"
                )
                independent = True
                self.stats["file_checks"] += 1
            elif kind == "read":
                score = 1.0 if exists else 0.0
                evidence.append(f"目标文件{'存在' if exists else '不存在'}")
                independent = True
                self.stats["file_checks"] += 1

        # 2) shell 类：读真实退出码
        if score is None and tool in SHELL_TOOLS:
            match = EXIT_RE.search(text)
            if match:
                code = int(match.group(1))
                score = 1.0 if code == 0 else 0.0
                evidence.append(f"退出码 {code}")
                independent = True
                self.stats["exit_codes"] += 1
            else:
                failed = FAILED_RE.search(text)
                passed = PASSED_RE.search(text)
                if failed is not None and passed is not None:
                    nf = int(failed.group(1))
                    np_ = int(passed.group(1))
                    score = 1.0 if nf == 0 and np_ > 0 else 0.0
                    evidence.append(f"测试结果 passed={np_} failed={nf}")
                    independent = True

        # 3) 主机自己报的错误本身就是环境证据（不是模型自评）
        if score is None and not ok:
            score = 0.0
            evidence.append("执行层报错（环境证据）")
            independent = True

        # 4) 声明成功但没有任何独立证据 → 不下结论
        if score is None:
            evidence.append("无独立证据，不判真值")

        # 一致性：独立证据 vs 工具自报
        agreed = None
        if independent and score is not None:
            agreed = (score >= 0.5) == bool(ok)
            self.stats["independent"] += 1
            if agreed:
                self.stats["agreed"] += 1
            else:
                self.stats["disagreed"] += 1
                evidence.append("与执行层报告不一致")

        verdict = {
            "at": time.time(),
            "tool": tool,
            "capability": capability,
            "ok": bool(ok),
            "score": score,
            "independent": independent,
            "agreed": agreed,
            "evidence": evidence,
        }
        self.stats["n"] += 1
        self.verdicts = (self.verdicts + [verdict])[-200:]
        try:
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(verdict, ensure_ascii=False) + "\n")
        except Exception:  # noqa: BLE001
            pass
        self._save()
        return verdict

    # ── 读数 ───────────────────────────────────────────────────────────
    def stats_view(self) -> Dict[str, Any]:
        n = max(1, int(self.stats.get("n") or 0))
        independent = int(self.stats.get("independent") or 0)
        return {
            "n": int(self.stats.get("n") or 0),
            "independent": independent,
            "independent_rate": round(independent / n, 3),
            "agreement": round(int(self.stats.get("agreed") or 0) / max(1, independent), 3)
            if independent
            else None,
            "disagreements": int(self.stats.get("disagreed") or 0),
            "last": self.verdicts[-3:],
        }
