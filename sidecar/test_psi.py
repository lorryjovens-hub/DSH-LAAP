#!/usr/bin/env python3
"""PSI 需求闭环测试：剥夺、满足、来源归因、承诺满足、关键词弱化。"""
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from laap_core import (  # noqa: E402
    FLOOR,
    KEYWORD_BOOSTS,
    NEEDS,
    SETPOINT,
    CoreDynamics,
    SetpointPsiEngine,
)
from laap_drive import DriveEngine  # noqa: E402


def test_core_deprivation_and_edge():
    now = 1_000.0
    core = CoreDynamics(needs={k: .5 for k in NEEDS}, last_update=now)
    hours = core.advance(now + 3600 * 5)
    assert hours == 5.0, hours
    # 低于设定点的需求向地板衰减；高于设定点的向设定点回归
    assert core.needs["autonomy"] < .5, core.needs
    assert core.needs["autonomy"] >= FLOOR
    assert core.urgency("autonomy") > 0.05, core.urgencies()
    assert core.dominant() in NEEDS
    snap = core.snapshot()
    assert set(snap["needs"]) == set(NEEDS)
    assert snap["emotion"] in {
        "joyful", "curious", "anxious", "contemplative", "concerned", "neutral", "restless",
    }, snap["emotion"]
    # 边际递减：越接近 1，同样的满足越不管用
    low = CoreDynamics(needs={"competence": .2}, last_update=now)
    gain_low = low.satisfy("competence", .1, quality=1.0)
    low.needs["competence"] = .95
    gain_high = low.satisfy("competence", .1, quality=1.0)
    assert gain_low > gain_high > 0, (gain_low, gain_high)
    assert low.frustrate("competence", .05) > 0
    # 快照形状兼容 sidecar 的 _state 访问
    engine = SetpointPsiEngine({"needs": {k: .5 for k in NEEDS}, "last_update": time.time()})
    engine._update_needs("帮我实现一下")
    assert engine._state.needs_map["competence"] >= .5
    assert engine._state.emotion in {
        "joyful", "curious", "anxious", "contemplative", "concerned", "neutral", "restless",
    }


def test_keywords_are_weak_and_not_autonomy():
    assert all(need != "autonomy" for need, _, _ in KEYWORD_BOOSTS), KEYWORD_BOOSTS
    core = CoreDynamics(needs={"autonomy": .3, "relatedness": .5}, last_update=1_000.0)
    gains = core.apply_keywords("你自己 你选择 你觉得 你的看法")
    assert core.needs["autonomy"] == .3, gains
    core.apply_keywords("想你 在乎")
    assert core.needs["relatedness"] > .5
    # 关键词不是满足事件：单次命中增益很小
    gain = core.needs["relatedness"] - .5
    assert 0 < gain < .02, gain


def test_drive_commit_close_satisfies_autonomy():
    now = time.time()
    core = CoreDynamics(
        needs={"autonomy": .05, "competence": 1.0, "certainty": 1.0,
               "growth": 1.0, "relatedness": 1.0},
        last_update=now,
    )
    drive = DriveEngine(core)
    candidates = drive.candidates(now)
    assert any(item.drive == "freedom" for item in candidates), candidates
    winner = drive.compete(candidates, now)
    assert winner is not None and winner.drive == "freedom", winner
    drive.tick(now)
    assert drive.pending and drive.pending["drive"] == "freedom", drive.pending
    before_commit = core.needs["autonomy"]
    committed = drive.commit(drive.pending, "自己选定的一个小任务")
    cid = committed["commitment"]["id"]
    assert core.needs["autonomy"] > before_commit, (
        before_commit, core.needs["autonomy"],
    )
    before = core.needs["autonomy"]
    result = drive.close(cid, outcome="done", note="独立核验通过")
    assert result["need_gain"] > 0, result
    assert core.needs["autonomy"] > before, (before, core.needs["autonomy"])


def test_pending_expiry_and_commit_due():
    now = time.time()
    core = CoreDynamics(
        needs={"autonomy": .05, "competence": 1.0, "certainty": 1.0,
               "growth": 1.0, "relatedness": 1.0},
        last_update=now,
    )
    drive = DriveEngine(core)
    drive.tick(now)
    assert drive.pending and drive.pending["drive"] == "freedom", drive.pending
    old_id = drive.pending["id"]
    later = now + 25 * 3600.0
    drive.tick(later)
    assert any(item.get("kind") == "expired" for item in drive.history), drive.history[-3:]
    assert drive.pending is not None and drive.pending["created_at"] > now
    assert drive.pending["id"] != old_id or drive.pending["created_at"] > now
    due = later + 3600.0
    result = drive.commit(drive.pending, "带到期时间的小任务", due=due)
    assert result["commitment"]["due"] == due, result["commitment"]
    assert result["commitment"]["status"] == "open"


def test_emotion_appraisal_restless():
    now = time.time()
    core = CoreDynamics(
        needs={"autonomy": .05, "competence": 1.0, "certainty": 1.0,
               "growth": 1.0, "relatedness": 1.0},
        last_update=now,
    )
    assert core.urgency("autonomy") >= .65, core.urgencies()
    assert core.arousal() >= .55, core.arousal()
    # 四维饱和不能把主导缺口平均成 neutral
    assert core.emotion() == "restless", (core.valence(), core.arousal(), core.emotion())


def test_outcome_attribution_by_basis():
    now = time.time()
    base = {k: .5 for k in NEEDS}

    verified = CoreDynamics(needs=dict(base), last_update=now)
    gains_v = DriveEngine(verified).apply_outcome(True, basis="independent")
    growth_before = .5
    assert verified.needs["growth"] == growth_before, verified.needs
    assert "growth" not in gains_v, gains_v
    assert gains_v["competence"] > 0 and gains_v["certainty"] > 0, gains_v

    unverified = CoreDynamics(needs=dict(base), last_update=now)
    gains_u = DriveEngine(unverified).apply_outcome(True, basis="unverified_execution_ok")
    assert 0 < gains_u["competence"] < gains_v["competence"], gains_u
    assert 0 < gains_u["certainty"] < gains_v["certainty"], gains_u

    reported = CoreDynamics(needs=dict(base), last_update=now)
    gains_r = DriveEngine(reported).apply_outcome(True, basis="self_report")
    assert 0 < gains_r["competence"] < gains_v["competence"], gains_r
    assert "growth" not in gains_r, gains_r

    failed = CoreDynamics(needs=dict(base), last_update=now)
    gains_f = DriveEngine(failed).apply_outcome(False, basis="independent")
    assert gains_f.get("competence", 0) < 0 and gains_f.get("certainty", 0) < 0, gains_f

    weak_fail = CoreDynamics(needs=dict(base), last_update=now)
    gains_wf = DriveEngine(weak_fail).apply_outcome(False, basis="self_report")
    assert abs(gains_wf["competence"]) < abs(gains_f["competence"]), gains_wf


def test_setpoint_values_sane():
    assert set(SETPOINT) == set(NEEDS)
    assert all(0 < v < 1 for v in SETPOINT.values())
    assert FLOOR < min(SETPOINT.values())


def main():
    for fn in (
        test_core_deprivation_and_edge,
        test_keywords_are_weak_and_not_autonomy,
        test_drive_commit_close_satisfies_autonomy,
        test_pending_expiry_and_commit_due,
        test_emotion_appraisal_restless,
        test_outcome_attribution_by_basis,
        test_setpoint_values_sane,
    ):
        fn()
        print(fn.__name__, "PASS")
    print("test_psi PASS")


if __name__ == "__main__":
    main()
