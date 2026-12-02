#!/usr/bin/env python3
"""P0/P1/P2 内核旁路层自测：影子、身份绑定、需求桥、承诺镜像、内驱闭环。

单独运行（不需要 pytest）：
    /root/workspace/.venv-laap/bin/python sidecar/test_kernel_adapter.py
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from kernel_adapter import KernelShadow, intensity_from_satisfaction, map_needs  # noqa: E402


def expected_agent_id(anchor: str) -> str:
    return "lf-" + hashlib.sha256(anchor.encode("utf8")).hexdigest()[:16]


def main() -> int:
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        anchor = "lf-6cba8c2ae80b9dfe"
        shadow = KernelShadow(root, name="laap-lifeform", anchor_fingerprint=anchor)
        assert shadow.agent_id == expected_agent_id(anchor), shadow.agent_id

        first = shadow.on_perceive(
            "第一句话：你好",
            role="user",
            turns=1,
            needs={"certainty": 0.55, "relatedness": 0.30, "competence": 0.62},
            setpoints={"certainty": 0.55, "relatedness": 0.60, "competence": 0.62},
        )
        assert first, "影子内核没有返回快照"
        assert first["kernel"]["events"] >= 1
        assert first["identity"]["kernel_agent_id"] == shadow.agent_id
        bridge = first["needs_bridge"]
        assert bridge["kernel_intensity"]["certainty"] == 0.0  # 刚好达标 = 不饿
        assert bridge["kernel_intensity"]["relatedness"] > 0.4  # 掉到设定点下 = 饿
        assert "diff" in bridge and bridge["sidecar_satisfaction"]

        # 承诺镜像：commit → 内核目标 → close(done) → completed
        committed = shadow.on_commit("cm-1", "把内核接进 sidecar", "mastery")
        assert committed and committed["kernel_goal_id"]
        goal_id = committed["kernel_goal_id"]
        ledger = shadow.goal_ledger()
        assert ledger["commitments"]["cm-1"]["status"] == "committed"
        assert any(g["goal_id"] == goal_id for g in ledger["open_goals"]), ledger
        closed = shadow.on_close("cm-1", outcome="done", note="做完了")
        assert closed["status"] == "completed"
        again = shadow.on_close("cm-1", outcome="done", note="重复关")
        assert again.get("already_closed") is True
        state = shadow._runtime.state  # noqa: SLF001 - 自测直接看内核状态
        assert state.goals[goal_id]["status"] == "completed", state.goals[goal_id]
        # 放弃：另一条承诺关成 dropped
        second = shadow.on_commit("cm-2", "一个不做的承诺", "connection")
        shadow.on_close("cm-2", outcome="abandoned", note="放弃")
        assert shadow._runtime.state.goals[second["kernel_goal_id"]]["status"] == "dropped"  # noqa: SLF001

        # ── P2：需求写入（经转移门写 vector.*_need，值必须与映射口径一致）──────
        version_before = shadow._runtime.state.state_version  # noqa: SLF001
        need_input = {"certainty": 0.40, "relatedness": 0.30, "competence": 0.50}
        need_setpoints = {"certainty": 0.50, "relatedness": 0.60, "competence": 0.50}
        expected_intensity = map_needs(need_input, need_setpoints)
        synced = shadow.sync_needs(need_input, need_setpoints)
        assert synced["ok"] is True, synced
        assert synced["applied"] == expected_intensity, (synced["applied"], expected_intensity)
        vector = shadow._runtime.state.vector  # noqa: SLF001
        assert abs(vector.certainty_need - expected_intensity["certainty"]) < 1e-9, vector.certainty_need
        assert abs(vector.relatedness_need - expected_intensity["relatedness"]) < 1e-9, vector.relatedness_need
        assert abs(vector.competence_need - expected_intensity["competence"]) < 1e-9, vector.competence_need
        # 确实走了一次转移（state_version +1），不是绕过引擎直接赋值
        assert shadow._runtime.state.state_version == version_before + 1  # noqa: SLF001
        assert synced["seq"] >= 1 and synced["vector"]["certainty_need"] == expected_intensity["certainty"]

        # ── P2：内驱 → L2 探索目标（source=internal，落 exploration.jsonl）──
        proposed = shadow.propose_from_drive(
            "growth", "内核把学到的接回 sidecar", "探索 L2：把内驱目标接进 sidecar"
        )
        assert proposed["ok"] is True, proposed
        drive_goal_id = proposed["goal_id"]
        assert drive_goal_id and drive_goal_id.startswith("goal_"), drive_goal_id
        assert proposed["layer"] == 2 and proposed["source"] == "internal", proposed
        assert proposed["policy"]["autonomy_level"] in ("supervised", "autonomous"), proposed["policy"]
        assert proposed["policy"]["allow_exploration"] is True, proposed["policy"]
        goal_record = shadow._runtime.state.goals[drive_goal_id]  # noqa: SLF001
        assert goal_record["source"] == "internal" and int(goal_record["layer"]) == 2, goal_record
        ledger2 = shadow.goal_ledger()
        assert any(g["goal_id"] == drive_goal_id for g in ledger2["open_goals"]), ledger2
        exploration_lines = (root / "kernel" / "exploration.jsonl").read_text(encoding="utf8").strip().splitlines()
        assert len(exploration_lines) == 1, exploration_lines
        exploration = json.loads(exploration_lines[0])
        assert exploration["goal_id"] == drive_goal_id and exploration["drive"] == "growth", exploration
        # 同一描述不重复生成：内核复用未完成目标
        repeated = shadow.propose_from_drive("growth", "再推一次", "探索 L2：把内驱目标接进 sidecar")
        assert repeated["ok"] is True and repeated["goal_id"] == drive_goal_id, repeated
        assert repeated["reused"] is True, repeated

        # ── P2：误差回写 → self_model / world_state 累积 ─────────────────
        observed = shadow.on_observe({"success": True, "capability": "bash"}, predicted=0.5)
        assert observed["ok"] is True, observed
        assert observed["world"]["samples"] == 1, observed["world"]
        assert observed["self_model"]["calibration"]["n"] == 1, observed["self_model"]
        assert observed["self_model"]["skill"]["observations"] == 1, observed["self_model"]
        observed2 = shadow.on_observe({"success": False, "capability": "bash", "error": "命令失败"}, predicted=0.8)
        assert observed2["ok"] is True, observed2
        assert observed2["world"]["samples"] == 2, observed2["world"]
        assert observed2["self_model"]["calibration"]["n"] == 2, observed2["self_model"]
        assert observed2["error_score"] == 0.8, observed2  # |predicted 0.8 - actual 0|
        brier = observed2["self_model"]["calibration"]["brier"]
        assert brier is not None and brier > 0.0, observed2["self_model"]["calibration"]
        presence = observed2["self_model"]["self_presence"]
        assert 0.0 <= presence <= 1.0, presence
        assert shadow.summary()["exploration"]["count"] == 2, shadow.summary()["exploration"]

        shadow.close()

        # 重开同一身份：事件继续、承诺映射仍在
        shadow2 = KernelShadow(root, name="laap-lifeform", anchor_fingerprint=anchor)
        assert shadow2.agent_id == expected_agent_id(anchor)
        third = shadow2.on_perceive("第三句话：重启后还记得吗", role="user", turns=3)
        assert third["kernel"]["events"] > first["kernel"]["events"], "内核事件没有跨重启延续"
        mapping = json.loads((root / "kernel" / "commitments.json").read_text(encoding="utf8"))
        assert mapping["cm-1"]["status"] == "completed" and mapping["cm-2"]["status"] == "dropped"
        audit = (root / "kernel" / "commitments.jsonl").read_text(encoding="utf8").strip().splitlines()
        assert len(audit) == 4, f"承诺审计 {len(audit)} 行"
        shadow2.close()

        # 不同身份锚 → 不同内核身份（换身份不是换名字）
        other = KernelShadow(root / "other", name="laap-lifeform", anchor_fingerprint="lf-another")
        assert other.agent_id != expected_agent_id(anchor)
        other.close()

        # ── P2：内核不可用时软降级（返回 ok=False，不抛、不涨失败数）────────
        old_flag = os.environ.get("LAAP_KERNEL_SHADOW")
        os.environ["LAAP_KERNEL_SHADOW"] = "0"
        try:
            off = KernelShadow(root / "off", name="laap-lifeform", anchor_fingerprint=anchor)
            assert off.sync_needs({"certainty": 0.2}, None)["ok"] is False
            assert off.propose_from_drive("growth", "关掉时不该做事")["ok"] is False
            assert off.on_observe({"success": True, "capability": "bash"})["ok"] is False
            assert off._failures == 0, off._failures  # noqa: SLF001
            off.close()
        finally:
            if old_flag is None:
                os.environ.pop("LAAP_KERNEL_SHADOW", None)
            else:
                os.environ["LAAP_KERNEL_SHADOW"] = old_flag

        # 需求语义：满足度 → 匮乏强度
        assert intensity_from_satisfaction(0.62, 0.62) == 0.0
        assert intensity_from_satisfaction(0.31, 0.62) == 0.5
        assert intensity_from_satisfaction(0.90, 0.62) == 0.0
        mapped = map_needs({"certainty": 0.4, "relatedness": 0.3}, {"certainty": 0.5, "relatedness": 0.6})
        assert mapped == {"certainty": 0.2, "relatedness": 0.5}, mapped

    print("P0/P1/P2 kernel bridge: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
