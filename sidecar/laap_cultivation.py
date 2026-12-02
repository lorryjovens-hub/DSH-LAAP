#!/usr/bin/env python3
"""P3 养成系记忆：对话沉淀 → 语义事实 → 人格三要素。

人格不来自 prompt，而来自三样可计算、可审计、随时间累积的东西。本模块只负责
其中「养成存储」这一层，独立落盘，不接线（接线由 sidecar / index.js 一方做）：

    turns.jsonl  情节层：每轮对话原文截断 + 情绪 + 需求（只增）
    facts.jsonl  语义层：巩固出的主题事实，带 evidence 计数与 first_seen
                （只增；同一 key 的修订也追加一行，读取时按 key 合并取最新）
    state.json   统计元数据：turns / first_seen / last_seen / user_chars / topics

对外三类可计算物（全部确定性、可复现，不含随机数）：

    values_hint  三个维度权重 honesty / curiosity / relatedness（0-1）
                 由互动量、对话深度、主题广度、校准质量与亲密度加权推导
    calibration  吃掉 self_model 传来的统计（actions / success_rate /
                 self_efficacy / samples / ece / bias / verdict）
    bond         吃掉羁绊摘要（sidecar state()["bond"]，summary 是文本时解析
                 "亲密度 N/100" 与阶段；缺数据时按互动量外推）

落盘一律原子（tmp + os.replace）；jsonl 只增。重开实例按 turns.jsonl 校验，
丢失或落后的 state.json 会从情节层重放重建，因此天数/次数能读回一致。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

STATE_VERSION = 1

MAX_USER_CHARS = 480
MAX_ASSISTANT_CHARS = 320
MAX_TOPICS = 200
MAX_FACTS_PER_RUN = 24

# 语义事实被当成"她真的记住的东西"的最低证据轮数（consolidate 的默认门槛）。
# life_line 只展示 evidence 达到这个门槛的已巩固事实，绝不拿一次出现的原始
# 2-gram 冒充偏好。
DEFAULT_MIN_EVIDENCE = 3

# 只保留汉字串，再从串里切 2-gram；英文/数字/标点天然成为切分边界。
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")

# 单字停用词：任何含有它们的 2-gram 都不算主题（"我的""是你""这就"全淘汰）。
# 只放虚词/语气词：放"想""知""会""能""要""看""说"这类字会误杀 思想/知识/社会/
# 能力/重要/看法 这类真主题词，所以它们只出现在双字停用词表里。
_STOP_CHARS = set(
    "的了吗呢吧啊哦嗯呀嘛哇哈嘿着过地"
    "就都而及与也这那有和是在我你您他她它之其些么"
    "把被让给从对向往跟最更还只但或个们于很太又再才刚"
)

# 双字停用词：高频虚词/功能词组合，不构成主题。
_STOP_BIGRAMS = set(
    "我们 你们 他们 她们 它们 自己 什么 这个 那个 这些 那些 这样 那样 怎么 为什 多少 可以 "
    "没有 就是 不是 这么 那么 因为 所以 但是 如果 现在 时候 觉得 真的 非常 已经 还是 只是 "
    "知道 应该 可能 东西 事情 一直 有点 比较 其实 然后 而且 虽然 当然 一起 一样 有些 一点 "
    "一下 一些 怎样 如何 为何 之后 之前 起来 出来 进去 上来 下去 认为 喜欢 想要 需要 或者 "
    "并且 于是 因此 而已 罢了 不过 只有 还要 也是 你好 谢谢 再见 好的 为了 以为 作为 很多 "
    "不同 一切 无论 不管 还有 只是 聊天 上下 上午 下午 中间 以上 以下 其中 之中".split()
)


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _sat(value: float) -> float:
    """线性饱和到 0-1，用于把任意尺度的统计压成权重因子。"""
    return _clamp01(float(value))


def _round3(value: float) -> float:
    return round(float(value), 3)


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _iso_from_epoch(ts: float) -> str:
    if not ts:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(float(ts)))


def _epoch_from_iso(text: str) -> float:
    text = str(text or "").strip()
    if not text:
        return 0.0
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return time.mktime(time.strptime(text, fmt))
        except ValueError:
            continue
    return 0.0


def topic_tokens(text: str) -> List[str]:
    """简单中文分词：汉字串的 2-gram，去停用词，同一段内去重。

    按「轮」计频（同一轮里重复出现只算一次），所以主题的 count 就等于
    提到它的轮数，也就是这条语义事实的证据数。
    """
    out: List[str] = []
    seen = set()
    for run in _CJK_RUN.findall(str(text or "")):
        for index in range(len(run) - 1):
            gram = run[index : index + 2]
            if gram in seen:
                continue
            if gram in _STOP_BIGRAMS:
                continue
            if any(char in _STOP_CHARS for char in gram):
                continue
            seen.add(gram)
            out.append(gram)
    return out


def _calibration_from(self_model: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把 sidecar state()["self"] 或 self_view.calibration 归一成校准快照。"""
    data: Dict[str, Any] = {}
    if isinstance(self_model, dict):
        data = dict(self_model)
        nested = data.get("calibration")
        if isinstance(nested, dict):
            merged = dict(data)
            merged.update(nested)
            data = merged
    samples = int(_as_float(data.get("samples"), 0.0))
    ece = data.get("ece")
    bias = data.get("bias")
    verdict = str(data.get("verdict") or ("insufficient_data" if samples <= 0 else "unknown"))
    return {
        "actions": int(_as_float(data.get("actions"), 0.0)),
        "success_rate": _round3(_as_float(data.get("success_rate"), 0.0)),
        "self_efficacy": _round3(_as_float(data.get("self_efficacy"), 0.5)),
        "stability": _round3(_as_float(data.get("stability"), 0.5)),
        "samples": samples,
        "ece": None if ece is None else _round3(_as_float(ece, 0.0)),
        "bias": None if bias is None else _round3(_as_float(bias, 0.0)),
        "verdict": verdict,
    }


def _stage_from_closeness(closeness: float) -> str:
    if closeness < 0.15:
        return "初识"
    if closeness < 0.35:
        return "熟悉"
    if closeness < 0.60:
        return "亲近"
    if closeness < 0.85:
        return "亲密"
    return "相依"


def _bond_from(
    bond: Optional[Dict[str, Any]], *, turns: int, days: int
) -> Dict[str, Any]:
    """吃羁绊摘要。sidecar 的 state()["bond"] = {available, summary(str), miss}。

    摘要里能解析出「亲密度 8/100」就用它，解析不到就按互动量外推；
    无论哪条路径都是确定性的（同一份输入 → 同一份输出）。
    """
    text = ""
    closeness: Optional[float] = None
    level: Any = None
    stage = ""
    available = False

    if isinstance(bond, dict):
        available = bool(bond.get("available"))
        raw_summary = bond.get("summary")
        if isinstance(raw_summary, dict):
            for key in ("closeness", "intimacy", "strength", "bond_strength", "attachment"):
                if raw_summary.get(key) is not None:
                    closeness = _as_float(raw_summary.get(key), 0.0)
                    break
            for key in ("stage", "stage_label", "stage_name"):
                if raw_summary.get(key):
                    stage = str(raw_summary.get(key))
                    break
            if raw_summary.get("level") is not None:
                level = raw_summary.get("level")
        elif isinstance(raw_summary, str):
            text = raw_summary.strip()[:200]
        if level is None and bond.get("level") is not None:
            level = bond.get("level")
        if not stage and bond.get("stage"):
            stage = str(bond.get("stage"))

    if closeness is None and text:
        match = re.search(r"亲密度\s*[:：]?\s*(\d+(?:\.\d+)?)\s*/\s*100", text)
        if match is None:
            match = re.search(r"(\d+(?:\.\d+)?)\s*/\s*100", text)
        if match is not None:
            closeness = _as_float(match.group(1), 0.0) / 100.0
        if not stage:
            # sidecar 的真实格式是「依恋阶段: 初识 (亲密度 8/100)…」，前缀里也
            # 含「依恋」，所以先按「阶段: X」结构取，取不到再退回最后一次登记词
            # 匹配（findall 取最后一个，"依恋…初识" 会拿到「初识」而不是「依恋」）。
            stage_match = re.search(r"阶段\s*[:：]\s*([^\s(（:：,，。;；]+)", text)
            if stage_match is not None:
                stage = stage_match.group(1)
            else:
                stage_hits = re.findall(r"(初识|熟悉|亲近|亲密|依恋|深爱|挚爱|相依)", text)
                if stage_hits:
                    stage = stage_hits[-1]

    source = "provided" if (closeness is not None or text) else "derived"
    if closeness is None:
        closeness = 0.05 + 0.25 * _sat(turns / 20.0) + 0.10 * _sat(days / 30.0)
    closeness = _clamp01(closeness)
    if not stage:
        stage = _stage_from_closeness(closeness)
    if level is None:
        level = int(round(closeness * 100))
    return {
        "closeness": _round3(closeness),
        "level": level,
        "stage": stage,
        "available": available,
        "source": source,
        "summary": text,
    }


def _values_hint(
    *, turns: int, depth: float, topics: int, calibration: Dict[str, Any], closeness: float
) -> Dict[str, float]:
    """三样可计算物里的 values：纯统计推导，0-1，加权、可复现、无随机。

    relatedness  互动次数 0.18 + 单轮深度 0.18 + 亲密度 0.34，底 0.30
    curiosity    主题广度 0.25 + 互动次数 0.20 + 单轮深度 0.20，底 0.35
    honesty      校准质量 0.30 - |bias| 惩罚 0.25 + 样本量 0.10，底 0.45
    """
    relatedness = (
        0.30
        + 0.18 * _sat(turns / 30.0)
        + 0.18 * _sat(depth / 120.0)
        + 0.34 * _clamp01(closeness)
    )
    curiosity = (
        0.35
        + 0.25 * _sat(topics / 12.0)
        + 0.20 * _sat(turns / 40.0)
        + 0.20 * _sat(depth / 160.0)
    )
    verdict = str(calibration.get("verdict") or "insufficient_data")
    quality = {
        "calibrated": 0.90,
        "underconfident": 0.60,
        "overconfident": 0.30,
        "insufficient_data": 0.45,
    }.get(verdict, 0.45)
    bias_penalty = min(1.0, abs(_as_float(calibration.get("bias"), 0.0)))
    sample_factor = _sat(int(_as_float(calibration.get("samples"), 0.0)) / 20.0)
    honesty = 0.45 + 0.30 * quality - 0.25 * bias_penalty + 0.10 * sample_factor
    return {
        "honesty": _round3(max(0.05, min(0.95, honesty))),
        "curiosity": _round3(max(0.05, min(0.95, curiosity))),
        "relatedness": _round3(max(0.05, min(0.95, relatedness))),
    }


class CultivationStore:
    """养成存储：情节层落盘 + 语义层巩固 + 人格三要素快照。"""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.turns_path = self.root / "turns.jsonl"
        self.facts_path = self.root / "facts.jsonl"
        self.state_path = self.root / "state.json"
        self._lock = threading.Lock()
        self._topics: Dict[str, Dict[str, Any]] = {}
        self._facts: Dict[str, Dict[str, Any]] = {}
        self._state: Dict[str, Any] = {
            "version": STATE_VERSION,
            "turns": 0,
            "first_seen": "",
            "last_seen": "",
            "first_seen_epoch": 0.0,
            "last_seen_epoch": 0.0,
            "user_chars": 0,
            "topics": self._topics,
            "facts": 0,
            "min_evidence": DEFAULT_MIN_EVIDENCE,
            "mood_last": "",
            "updated_at": "",
        }
        self._load()

    # ── 落盘基础 ─────────────────────────────────────────────────────
    def _read_json(self, path: Path) -> Any:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return None

    def _write_json_atomic(self, path: Path, payload: Any) -> None:
        tmp = path.with_name("%s.%s.tmp" % (path.name, os.getpid()))
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, sort_keys=True, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    def _append_jsonl(self, path: Path, payload: Dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _save_state(self) -> None:
        self._state["version"] = STATE_VERSION
        self._state["topics"] = self._topics
        self._state["facts"] = len(self._facts)
        self._state["updated_at"] = _iso_from_epoch(time.time())
        self._write_json_atomic(self.state_path, self._state)

    def _iter_turns(self):
        if not self.turns_path.exists():
            return
        try:
            with open(self.turns_path, "r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict):
                        yield entry
        except OSError:
            return

    def _count_turn_lines(self) -> int:
        return sum(1 for _ in self._iter_turns())

    # ── 读回 / 重建 ──────────────────────────────────────────────────
    def _load(self) -> None:
        saved = self._read_json(self.state_path)
        if not isinstance(saved, dict) or int(saved.get("version") or 0) != STATE_VERSION:
            saved = {}

        self._state = {
            "version": STATE_VERSION,
            "turns": int(saved.get("turns") or 0),
            "first_seen": str(saved.get("first_seen") or ""),
            "last_seen": str(saved.get("last_seen") or ""),
            "first_seen_epoch": _as_float(saved.get("first_seen_epoch"), 0.0),
            "last_seen_epoch": _as_float(saved.get("last_seen_epoch"), 0.0),
            "user_chars": int(saved.get("user_chars") or 0),
            "topics": {},
            "facts": 0,
            "min_evidence": int(saved.get("min_evidence") or DEFAULT_MIN_EVIDENCE),
            "mood_last": str(saved.get("mood_last") or ""),
            "updated_at": str(saved.get("updated_at") or ""),
        }

        self._topics = {}
        raw_topics = saved.get("topics") or {}
        if isinstance(raw_topics, dict):
            for word, meta in raw_topics.items():
                if isinstance(meta, dict):
                    self._topics[str(word)] = {
                        "count": int(meta.get("count") or 0),
                        "first_seen": str(meta.get("first_seen") or ""),
                        "first_seen_epoch": _as_float(meta.get("first_seen_epoch"), 0.0),
                    }
                else:
                    self._topics[str(word)] = {
                        "count": int(_as_float(meta, 0.0)),
                        "first_seen": "",
                        "first_seen_epoch": 0.0,
                    }

        self._facts = {}
        if self.facts_path.exists():
            try:
                with open(self.facts_path, "r", encoding="utf-8") as handle:
                    for line in handle:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            fact = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(fact, dict) and fact.get("key"):
                            self._facts[str(fact["key"])] = fact
            except OSError:
                self._facts = {}

        # state.json 可能落后（上次崩溃）或主题表丢失：以情节层为准重放。
        line_count = self._count_turn_lines()
        if line_count and (
            line_count != int(self._state.get("turns") or 0)
            or not self._topics
            or not self._state.get("first_seen_epoch")
        ):
            self._rebuild_from_turns()
        else:
            self._state["topics"] = self._topics
            self._state["facts"] = len(self._facts)

    def _rebuild_from_turns(self) -> None:
        self._state.update(
            turns=0,
            first_seen="",
            last_seen="",
            first_seen_epoch=0.0,
            last_seen_epoch=0.0,
            user_chars=0,
            mood_last="",
        )
        self._topics = {}
        for entry in self._iter_turns():
            self._apply_turn_stats(entry)
        self._state["topics"] = self._topics
        self._state["facts"] = len(self._facts)
        self._save_state()

    # ── 统计累积 ─────────────────────────────────────────────────────
    def _apply_turn_stats(self, entry: Dict[str, Any]) -> None:
        state = self._state
        ts_epoch = _as_float(entry.get("ts_epoch"), 0.0)
        if ts_epoch <= 0:
            ts_epoch = _epoch_from_iso(str(entry.get("ts") or ""))
        iso = str(entry.get("ts") or "") or _iso_from_epoch(ts_epoch)
        user_text = str(entry.get("user") or "")

        state["turns"] = int(state.get("turns") or 0) + 1
        state["user_chars"] = int(state.get("user_chars") or 0) + len(user_text)
        if ts_epoch > 0:
            first_epoch = _as_float(state.get("first_seen_epoch"), 0.0)
            if first_epoch <= 0 or ts_epoch < first_epoch:
                state["first_seen_epoch"] = ts_epoch
                state["first_seen"] = iso
            if ts_epoch >= _as_float(state.get("last_seen_epoch"), 0.0):
                state["last_seen_epoch"] = ts_epoch
                state["last_seen"] = iso
        else:
            if not state.get("first_seen"):
                state["first_seen"] = iso
            state["last_seen"] = iso
        state["mood_last"] = str(entry.get("mood") or "")
        self._learn_topics(user_text, iso, ts_epoch)

    def _learn_topics(self, text: str, iso: str, ts_epoch: float) -> None:
        for word in topic_tokens(text):
            meta = self._topics.get(word)
            if meta is None:
                self._topics[word] = {
                    "count": 1,
                    "first_seen": iso,
                    "first_seen_epoch": ts_epoch,
                }
            else:
                meta["count"] = int(meta.get("count") or 0) + 1
                if not meta.get("first_seen"):
                    meta["first_seen"] = iso
                    meta["first_seen_epoch"] = ts_epoch
        self._prune_topics()

    def _prune_topics(self) -> None:
        if len(self._topics) <= MAX_TOPICS:
            return
        kept = sorted(
            self._topics.items(),
            key=lambda kv: (
                -int(kv[1].get("count") or 0),
                str(kv[1].get("first_seen") or ""),
                kv[0],
            ),
        )[:MAX_TOPICS]
        self._topics = dict(kept)

    # ── 情节层：记录一轮 ─────────────────────────────────────────────
    def record_turn(
        self,
        turn_no: int,
        user_text: str,
        assistant_text: str,
        *,
        mood: str = "",
        needs: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """追加一轮情节记忆，并更新内存统计（turns / 首末时间 / 字数 / 主题词频）。"""
        ts = time.time()
        iso = _iso_from_epoch(ts)
        user = str(user_text or "").strip()
        assistant = str(assistant_text or "").strip()
        entry = {
            "ts": iso,
            "ts_epoch": round(ts, 3),
            "turn_no": int(turn_no),
            "user": user[:MAX_USER_CHARS],
            "assistant": assistant[:MAX_ASSISTANT_CHARS],
            "mood": str(mood or "")[:32],
            "needs": {
                str(key): round(float(value), 3)
                for key, value in (needs or {}).items()
                if isinstance(value, (int, float))
            },
        }
        with self._lock:
            self._append_jsonl(self.turns_path, entry)
            self._apply_turn_stats(entry)
            self._save_state()
            return {
                "ok": True,
                "turn_no": entry["turn_no"],
                "turns": int(self._state.get("turns") or 0),
                "topics": len(self._topics),
                "first_seen": self._state.get("first_seen") or "",
                "last_seen": self._state.get("last_seen") or "",
            }

    # ── 语义层：巩固事实 ─────────────────────────────────────────────
    def consolidate(self, min_count: int = 3) -> Dict[str, Any]:
        """把出现 >= min_count 轮的主题固化成语义事实（去重、留 evidence / first_seen）。"""
        min_count = max(1, int(min_count))
        with self._lock:
            iso = _iso_from_epoch(time.time())
            created = 0
            revised = 0
            appended = 0
            ordered = sorted(
                self._topics.items(),
                key=lambda kv: (-int(kv[1].get("count") or 0), kv[0]),
            )
            for word, meta in ordered:
                count = int(meta.get("count") or 0)
                if count < min_count:
                    continue
                if appended >= MAX_FACTS_PER_RUN:
                    break
                key = "topic:%s" % word
                previous = self._facts.get(key)
                first_seen = str(meta.get("first_seen") or iso)
                if previous is None:
                    fact = {
                        "key": key,
                        "kind": "topic",
                        "topic": word,
                        "text": "反复聊到「%s」" % word,
                        "evidence": count,
                        "first_seen": first_seen,
                        "last_seen": iso,
                        "updated_at": iso,
                    }
                    created += 1
                else:
                    old_evidence = int(previous.get("evidence") or 0)
                    if count <= old_evidence:
                        continue
                    fact = dict(previous)
                    fact["evidence"] = count
                    fact["last_seen"] = iso
                    fact["updated_at"] = iso
                    revised += 1
                self._append_jsonl(self.facts_path, fact)
                self._facts[key] = fact
                appended += 1

            self._state["facts"] = len(self._facts)
            # 记住本次巩固的门槛：life_line 只认 evidence 达标的已巩固事实。
            self._state["min_evidence"] = min_count
            self._save_state()
            return {
                "new_facts": created,
                "total_facts": len(self._facts),
                "revised": revised,
                "min_count": min_count,
            }

    # ── 人格三要素 ───────────────────────────────────────────────────
    def _days_known(self) -> int:
        first_epoch = _as_float(self._state.get("first_seen_epoch"), 0.0)
        last_epoch = _as_float(self._state.get("last_seen_epoch"), 0.0)
        if first_epoch <= 0:
            return 0
        try:
            first_day = date.fromtimestamp(first_epoch).toordinal()
            last_day = date.fromtimestamp(last_epoch or first_epoch).toordinal()
            return max(1, last_day - first_day + 1)
        except (OSError, OverflowError, ValueError):
            return 1

    def personality(
        self,
        self_model: Optional[Dict[str, Any]] = None,
        bond: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """确定性人格快照：values_hint / calibration / bond / days_known / turns。"""
        turns = int(self._state.get("turns") or 0)
        user_chars = int(self._state.get("user_chars") or 0)
        depth = user_chars / max(1, turns)
        days = self._days_known()
        calibration = _calibration_from(self_model)
        bond_view = _bond_from(bond, turns=turns, days=days)
        values = _values_hint(
            turns=turns,
            depth=depth,
            topics=len(self._topics),
            calibration=calibration,
            closeness=bond_view["closeness"],
        )
        return {
            "values_hint": values,
            "calibration": calibration,
            "bond": bond_view,
            "days_known": days,
            "turns": turns,
        }

    # ── 生命史与摘要 ─────────────────────────────────────────────────
    def top_topics(self, limit: int = 8) -> List[str]:
        limit = max(1, int(limit or 8))
        ordered = sorted(
            self._topics.items(),
            key=lambda kv: (
                -int(kv[1].get("count") or 0),
                str(kv[1].get("first_seen") or ""),
                kv[0],
            ),
        )
        return [
            word
            for word, meta in ordered[:limit]
            if int(meta.get("count") or 0) > 0
        ]

    def _preferred_topics(self, limit: int = 3) -> List[str]:
        """已巩固的语义事实（evidence 达到 consolidate 门槛），按证据降序。

        绝不退回原始 2-gram：没攒够证据的主题不算"她记住的东西"，避免把
        「塔可夫斯基」切成「可夫/塔可」这种一次出现的噪声当偏好说出来。
        """
        threshold = max(1, int(self._state.get("min_evidence") or DEFAULT_MIN_EVIDENCE))
        facts = [
            fact
            for fact in self._facts.values()
            if isinstance(fact, dict)
            and fact.get("kind") == "topic"
            and fact.get("topic")
            and int(fact.get("evidence") or 0) >= threshold
        ]
        if not facts:
            return []
        facts.sort(
            key=lambda fact: (
                -int(fact.get("evidence") or 0),
                str(fact.get("first_seen") or ""),
                str(fact.get("topic")),
            )
        )
        return [str(fact["topic"]) for fact in facts[:limit]]

    def _remembered_topics(self, limit: int = 3) -> List[str]:
        """life_line 专用：只取已巩固事实；取不到就返回空（不落回原始词频）。"""
        return self._preferred_topics(limit=limit)

    def life_line(self) -> str:
        """一句话生命史，直接用于 prompt 注入。

        只说真的沉淀下来的东西：展示 evidence 达标的已巩固事实；一条都没有时
        退化成只报天数/次数，不声称"我记住你在意…"（不把一次出现的词当记忆）。
        """
        turns = int(self._state.get("turns") or 0)
        days = self._days_known()
        if turns <= 0:
            return "我们还没真正说过话：这一页生命史刚刚开始。"
        preferred = self._remembered_topics(limit=3)
        if not preferred:
            return "我们相识 %d 天，聊过 %d 次。" % (days, turns)
        return "我们相识 %d 天，聊过 %d 次，我记住你在意：%s。" % (
            days,
            turns,
            "、".join(preferred),
        )

    def summary(self) -> Dict[str, Any]:
        snapshot = self.personality()
        return {
            "turns": int(self._state.get("turns") or 0),
            "facts": len(self._facts),
            "days": snapshot["days_known"],
            "topics": len(self._topics),
            "personality": snapshot,
            "life_line": self.life_line(),
        }
