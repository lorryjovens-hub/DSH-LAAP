#!/usr/bin/env python3
"""LAAP 身体图式自测（LAAP-BODY-SCHEMA.md §6 验收）。

覆盖：登记默认身体 = 11 个能力 → 记录 2 次动作（1 成功 1 失败）→ 本体感/痛觉
正确 → 三种失败 recovery_plan 选择正确（瞬时→retry/compensate、权限→escalate、
L3 不可逆→confirm）→ 连续同类失败 3 次→replan → 重开实例身体状态还在 →
wiring 非空且引用真实 capability id → 无数据时 reliability=insufficient_data。

单独运行（不需要 pytest）：
    /root/workspace/.venv-laap/bin/python sidecar/test_body.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from laap_body import BodySchema, _classify_error  # noqa: E402


def main() -> int:
    # 0. 失败分类：只做疑似归类，用于挑恢复路径
    assert _classify_error("operation timed out") == "transient"
    assert _classify_error("permission denied by policy") == "permission"
    assert _classify_error("state inconsistent after write") == "state"
    assert _classify_error("命令执行失败") == "unknown"
    assert _classify_error("") == "unknown"

    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw) / "body"
        body = BodySchema(root)

        # 1. 空身体：不伪造
        empty = body.summary()
        assert empty["capabilities"] == 0, empty
        assert empty["reliability"] == "insufficient_data", empty
        assert empty["success_rate"] is None, empty
        assert empty["neuro"]["proprioception"] == 0, empty
        assert empty.get("note"), empty
        st0 = body.body_state()
        assert st0["proprioception"]["available"] is False, st0["proprioception"]
        assert st0["proprioception"]["success_rate"] is None
        assert st0["proprioception"]["reliability"] == "insufficient_data"
        assert st0["interoception"]["available"] is False, st0["interoception"]
        assert st0["exteroception"]["available"] is False, st0["exteroception"]
        assert st0["nociception"]["available"] is False, st0["nociception"]
        assert st0["energy"]["safety_budget"] == 1.0, st0["energy"]
        assert st0["energy"]["steps_used"] == 0, st0["energy"]

        # 2. 登记默认身体：11 个能力，风险分级照文档
        caps = body.register_default_dsh()
        assert len(caps) == 11, len(caps)
        assert body.summary()["capabilities"] == 11, body.summary()
        by_id = {cap["id"]: cap for cap in caps}
        expected_ids = {
            "conversation.reply",
            "memory.recall",
            "memory.remember",
            "memory.vault",
            "state.inspect",
            "world.query",
            "schedule.manage",
            "file.read",
            "file.write",
            "shell.exec",
            "notify.send",
        }
        assert set(by_id) == expected_ids, sorted(by_id)
        for cap_id, cap in by_id.items():
            for field in (
                "id",
                "kind",
                "risk",
                "reversible",
                "authorization",
                "preconditions",
                "effects",
                "cost",
                "latency_ms",
            ):
                assert field in cap, (cap_id, field)
            assert 0.0 <= cap["cost"] <= 1.0, cap
            assert isinstance(cap["reversible"], bool), cap
        assert by_id["conversation.reply"]["risk"] == "L0", by_id["conversation.reply"]
        assert by_id["file.write"]["risk"] == "L2", by_id["file.write"]
        assert by_id["shell.exec"]["risk"] == "L3", by_id["shell.exec"]
        assert by_id["shell.exec"]["reversible"] is False, by_id["shell.exec"]
        assert by_id["shell.exec"]["authorization"] == "owner", by_id["shell.exec"]
        assert by_id["file.write"]["authorization"] == "system", by_id["file.write"]
        assert by_id["notify.send"]["authorization"] == "user", by_id["notify.send"]
        # 幂等：二次登记仍是 11 个
        assert len(body.register_default_dsh()) == 11
        st = body.body_state()
        assert len(st["actuators"]) == 11, len(st["actuators"])
        assert st["permissions"]["shell.exec"] == "owner"
        assert st["permissions"]["file.write"] == "system"

        # 3. 记录 2 次动作：1 成功 1 失败 → 本体感 / 痛觉
        ok = body.record_action(
            "file.read", success=True, latency_ms=120, effects={"text_returned": True}
        )
        assert ok["ok"] is True and ok["success"] is True and ok["registered"] is True, ok
        assert ok["error_class"] == "", ok
        assert ok["energy"]["steps_used"] == 1, ok["energy"]
        bad = body.record_action(
            "file.write",
            success=False,
            latency_ms=900,
            error="permission denied by policy",
        )
        assert bad["success"] is False, bad
        assert bad["error_class"] == "permission", bad
        assert bad["registered"] is True, bad
        assert bad["energy"]["steps_used"] == 2, bad["energy"]
        assert bad["streak"] == 1, bad

        st = body.body_state()
        pro = st["proprioception"]
        assert pro["available"] is True
        assert pro["actions"] == 2 and pro["successes"] == 1 and pro["failures"] == 1, pro
        assert pro["success_rate"] == 0.5, pro
        # 2 条样本 < 5：如实说样本不足，不假装可靠
        assert pro["reliability"] == "low_sample", pro
        assert pro["latency_ms"]["samples"] == 2, pro["latency_ms"]
        assert pro["latency_ms"]["mean"] == 510.0, pro["latency_ms"]
        assert pro["last_action"]["capability_id"] == "file.write", pro["last_action"]
        assert pro["per_capability"]["file.read"]["success_rate"] == 1.0
        assert pro["per_capability"]["file.write"]["success_rate"] == 0.0
        assert pro["per_capability"]["file.read"]["last_effects"]["effects"] == {
            "text_returned": True
        }, pro["per_capability"]["file.read"]

        noci = st["nociception"]
        assert noci["available"] is True and noci["count"] == 1, noci
        record = noci["recent"][-1]
        assert record["capability_id"] == "file.write", record
        assert record["error_class"] == "permission", record
        assert "permission" in record["error"], record
        assert st["energy"]["steps_used"] == 2
        assert 0.0 <= st["energy"]["safety_budget"] < 1.0, st["energy"]

        sm = body.summary()
        assert sm["neuro"]["proprioception"] == 2, sm
        assert sm["neuro"]["nociception"] == 1, sm
        assert sm["failures"] == 1, sm
        assert sm["reliability"] == "low_sample", sm
        assert sm["success_rate"] == 0.5, sm
        assert sm["wiring_count"] >= 8, sm
        assert sm["energy"]["steps_used"] == 2, sm

        # 4. recovery_plan：三种失败的选择正确
        # 4.1 瞬时 / 超时 → retry（compensate）
        transient = body.recovery_plan({"capability_id": "file.read", "error": "operation timed out"})
        assert transient["action"] in ("retry", "compensate"), transient
        assert transient["strategy"] == "retry", transient
        assert transient["capability_id"] == "file.read", transient
        assert transient["error_class"] == "transient", transient
        # 4.2 权限被拒 → escalate（confirm），不是换参数重试
        denied = body.recovery_plan(
            {"capability_id": "file.write", "error": "permission denied by policy"}
        )
        assert denied["action"] == "confirm", denied
        assert denied["strategy"] == "escalate", denied
        # 4.3 不可逆 / L3 → confirm
        risky = body.recovery_plan({"capability_id": "shell.exec", "error": "命令执行失败"})
        assert risky["action"] == "confirm", risky
        assert risky["strategy"] == "irreversible_confirm", risky
        assert risky["risk"] == "L3", risky
        assert risky["reversible"] is False, risky
        # 4.4 连续同类失败 >= 3 → replan
        for _ in range(3):
            body.record_action(
                "conversation.reply", success=False, latency_ms=300, error="timed out"
            )
        replan = body.recovery_plan({"capability_id": "conversation.reply", "error": "timed out"})
        assert replan["action"] == "replan", replan
        assert replan["consecutive_same_failure"] >= 3, replan
        # 4.5 状态可疑 → checkpoint
        suspicious = body.recovery_plan(
            {"capability_id": "file.write", "error_class": "state", "error": "state inconsistent"}
        )
        assert suspicious["action"] == "checkpoint", suspicious
        # 4.6 效果可疑且可逆 → rollback；不可逆则仍然 confirm
        uncertain = body.recovery_plan(
            {"capability_id": "file.write", "error": "unknown failure", "effects_uncertain": True}
        )
        assert uncertain["action"] == "rollback", uncertain
        irreversible_uncertain = body.recovery_plan(
            {"capability_id": "shell.exec", "error": "unknown failure", "effects_uncertain": True}
        )
        assert irreversible_uncertain["action"] == "confirm", irreversible_uncertain

        # 5. 重开实例：身体状态（能力/动作/痛觉/能量）都还在
        reopened = BodySchema(root)
        st2 = reopened.body_state()
        assert reopened.summary()["capabilities"] == 11, reopened.summary()
        assert st2["proprioception"]["actions"] == 5, st2["proprioception"]  # 2 + 3
        assert st2["proprioception"]["successes"] == 1, st2["proprioception"]
        assert st2["proprioception"]["failures"] == 4, st2["proprioception"]
        assert st2["proprioception"]["success_rate"] == 0.2, st2["proprioception"]
        assert st2["proprioception"]["reliability"] == "low", st2["proprioception"]
        assert st2["nociception"]["count"] == 4, st2["nociception"]
        assert st2["energy"]["steps_used"] == 5, st2["energy"]
        assert len(st2["actuators"]) == 11, len(st2["actuators"])
        assert not list(root.glob("*.tmp")), list(root.glob("*.tmp"))
        disk = json.loads((root / "body.json").read_text(encoding="utf-8"))
        assert disk["version"] == 1, disk.get("version")
        assert len(disk["capabilities"]) == 11, len(disk["capabilities"])

        # 6. wiring：至少 8 条，字段齐全，引用真实 capability id
        routes = reopened.wiring()
        assert len(routes) >= 8, len(routes)
        cap_ids = set(reopened.capability_ids())
        assert len(cap_ids) == 11, sorted(cap_ids)
        for route in routes:
            for field in ("signal", "producer", "consumer", "latency"):
                assert str(route.get(field) or "").strip(), (field, route)
            ref = route.get("capability")
            if ref:
                assert ref in cap_ids, (ref, route)
        referenced = [route["capability"] for route in routes if route.get("capability")]
        assert len(referenced) >= 3, referenced
        assert {"tool.result", "tool.error", "user.message"} <= {
            route["signal"] for route in routes
        }, routes

        # 7. 四感接线：未接线时 available=False，喂入真实数据才可用
        assert reopened.body_state()["interoception"]["available"] is False
        assert reopened.body_state()["exteroception"]["available"] is False
        assert reopened.sync_interoception()["available"] is False  # 空输入不假装有数据
        fed = reopened.sync_interoception({"certainty": 0.3, "relatedness": 0.8}, source="psi")
        assert fed["available"] is True, fed
        assert fed["needs"]["certainty"] == 0.3, fed
        assert reopened.body_state()["interoception"]["available"] is True
        assert reopened.body_state()["interoception"]["needs"]["relatedness"] == 0.8
        ext = reopened.record_external("user.message", "你好")
        assert ext["available"] is True and ext["count"] == 1, ext
        assert reopened.body_state()["exteroception"]["available"] is True
        assert reopened.body_state()["exteroception"]["count"] == 1

        # 8. 能量可由内核侧同步（P2 已有 safety_budget）
        synced = reopened.sync_energy(safety_budget=0.42, steps_used=9)
        assert synced["safety_budget"] == 0.42, synced
        assert synced["steps_used"] == 9, synced
        assert reopened.body_state()["energy"]["safety_budget"] == 0.42
        again = BodySchema(root)
        assert again.body_state()["energy"]["safety_budget"] == 0.42, again.body_state()
        assert again.body_state()["interoception"]["available"] is True

        # 9. 声明校验：非法声明被拒绝
        try:
            reopened.register(
                {"id": "x.bad", "kind": "tool", "risk": "L9", "reversible": True, "authorization": "user"}
            )
            raise AssertionError("非法 risk 未被拒绝")
        except ValueError:
            pass
        try:
            reopened.register({"id": "x.missing"})
            raise AssertionError("缺必填字段未被拒绝")
        except ValueError:
            pass
        try:
            reopened.register(
                {"id": "x.auth", "kind": "tool", "risk": "L1", "reversible": True, "authorization": "root"}
            )
            raise AssertionError("非法 authorization 未被拒绝")
        except ValueError:
            pass

        # 10. 未登记能力的真实动作也如实记录（动作是事实，声明是知识）
        unknown = reopened.record_action("mystery.act", success=True, latency_ms=50)
        assert unknown["registered"] is False, unknown
        assert unknown["warning"], unknown
        assert "mystery.act" not in reopened.capability_ids()
        assert reopened.body_state()["proprioception"]["per_capability"]["mystery.act"]["actions"] == 1

        # 11. 工具名 → capability 映射（给 sidecar 接线用；认不出就返回空，不硬凑）
        assert reopened.capability_for_tool("bash") == "shell.exec"
        assert reopened.capability_for_tool("Read") == "file.read"
        assert reopened.capability_for_tool("schedule_create") == "schedule.manage"
        assert reopened.capability_for_tool("laap_state") == "state.inspect"
        assert reopened.capability_for_tool("no_such_tool") == ""
        assert reopened.capability_for_tool("") == ""

        print("PASS: BodySchema（11 能力 → 四感 → 恢复策略 → 接线表 → 重开一致）")
        print(
            "  默认身体 =",
            len(caps),
            "个能力；shell.exec risk =",
            by_id["shell.exec"]["risk"],
            "reversible =",
            by_id["shell.exec"]["reversible"],
        )
        print(
            "  本体感：动作",
            pro["actions"],
            "成功率",
            pro["success_rate"],
            "reliability",
            pro["reliability"],
            "延迟均值",
            pro["latency_ms"]["mean"],
            "ms",
        )
        print(
            "  痛觉：失败",
            noci["count"],
            "条 → recovery_plan 瞬时/权限/L3 =",
            transient["action"],
            "/",
            denied["action"],
            "/",
            risky["action"],
            "；连续 3 次 →",
            replan["action"],
        )
        print(
            "  接线表 =",
            len(routes),
            "条；重开后动作",
            st2["proprioception"]["actions"],
            "次、nociception",
            st2["nociception"]["count"],
            "条都在",
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
