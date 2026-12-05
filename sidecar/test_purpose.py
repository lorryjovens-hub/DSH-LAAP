"""目的机制的行为测试：驱动上涨、静默时段、配额、间隔、话题去重、过期、反馈闭环。"""

import calendar

from laap_purpose import (
    CHANNELS,
    PurposeEngine,
    in_quiet_hours,
    topic_key,
)


def at_utc(hour: int, minute: int = 0, day: int = 1) -> float:
    return float(calendar.timegm((2026, 3, day, hour, minute, 0, 0, 0, 0)))


def make_engine(now: float, **state):
    base = {
        "started_at": now - 10000,
        "last_tick_at": now,
        "day": "",
    }
    base.update(state)
    engine = PurposeEngine(base, tz_offset=0.0)
    engine.started_at = float(base["started_at"])
    engine.last_tick_at = float(base["last_tick_at"])
    return engine


def test_drive_rise_per_hour():
    now = at_utc(12)
    engine = make_engine(now - 3600)
    before = engine.drives["curious"]
    engine.tick(now)
    assert abs(engine.drives["curious"] - (before + 0.018)) < 0.002, engine.drives
    # 分享比好奇涨得慢
    assert engine.drives["curious"] > engine.drives["share"] + 0.005 or engine.drives["share"] > 0.4
    print("rise ok", {k: round(v, 4) for k, v in engine.drives.items()})


def test_quiet_hours():
    assert in_quiet_hours(at_utc(23, 45), "23:30", "08:30")
    assert in_quiet_hours(at_utc(7, 0), "23:30", "08:30")
    assert not in_quiet_hours(at_utc(12, 0), "23:30", "08:30")
    engine = make_engine(at_utc(23, 45), drives={ch: 0.95 for ch in CHANNELS})
    assert engine.candidates(at_utc(23, 45)) == [], "静默时段不该开口"
    print("quiet ok")


def test_first_delay():
    now = at_utc(12)
    engine = make_engine(now, started_at=now, drives={ch: 0.95 for ch in CHANNELS})
    assert engine.candidates(now) == [], "启动后 30 分钟内不主动"
    later = now + 3600
    engine.tick(later)
    assert engine.candidates(later), "过了启动延迟应能开口"
    print("first delay ok")


def test_quota_and_gap():
    now = at_utc(12)
    engine = make_engine(now, drives={ch: 0.95 for ch in CHANNELS})
    fired = 0
    t = now
    for _ in range(6):
        item = engine.dispatch("curious", f"话题{fired}", now=t)
        if item:
            fired += 1
        t += 4000  # 大于最小间隔 1h
    assert fired == 4, f"每日配额应为 4，实际 {fired}"
    assert engine.count_today == 4
    # 间隔：发完立刻再试会被档
    engine2 = make_engine(now, drives={ch: 0.95 for ch in CHANNELS})
    assert engine2.dispatch("curious", "a", now=now) is not None
    assert engine2.dispatch("curious", "b", now=now + 600) is None, "1 小时内不该连发"
    print("quota+gap ok fired=", fired)


def test_pending_expiry():
    now = at_utc(12)
    engine = make_engine(now, drives={ch: 0.95 for ch in CHANNELS})
    item = engine.dispatch("share", "画画", now=now)
    assert item and len(engine.pending) == 1
    engine.tick(now + 7300)
    assert engine.pending == [], "超过 2 小时未处理的目的应过期"
    print("pending expiry ok")


def test_topic_repeat():
    now = at_utc(12)
    engine = make_engine(now, drives={ch: 0.95 for ch in CHANNELS})
    engine.dispatch("share", "昨晚那幅画的构图", now=now)
    assert topic_key("昨晚那幅画的构图") == topic_key("昨晚那幅画的构图！！")
    assert engine.topic_blocked("昨晚那幅画的构图", now=now + 3600), "6 小时内同话题不该重复"
    assert not engine.topic_blocked("昨晚那幅画的构图", now=now + 7 * 3600), "过了窗口可以再提"
    print("topic repeat ok")


def test_feedback_loop():
    now = at_utc(12)
    engine = make_engine(now, drives={ch: 0.95 for ch in CHANNELS})
    item = engine.dispatch("share", "分享件事", now=now)
    drive_before = engine.drives["share"]
    result = engine.resolve(item["id"], accepted=True, note="她爱听这个")
    assert result and result["accepted"] is True
    assert engine.drives["share"] > drive_before, "被接受应抬一点驱动"
    assert engine.pending == []

    engine2 = make_engine(now, drives={ch: 0.95 for ch in CHANNELS})
    item2 = engine2.dispatch("ask", "问问天气", now=now)
    before2 = engine2.drives["ask"]
    engine2.resolve(item2["id"], accepted=False, note="时机不对")
    assert engine2.drives["ask"] < before2, "被拒绝应压一点驱动"
    print("feedback ok")


def test_persist_roundtrip():
    import time as _time
    now = _time.time()
    engine = make_engine(now, drives={ch: 0.95 for ch in CHANNELS})
    engine.dispatch("invite", "一起看片", now=now)
    restored = PurposeEngine(engine.to_dict(), tz_offset=0.0)
    assert restored.count_today == engine.count_today
    assert abs(restored.drives["invite"] - engine.drives["invite"]) < 1e-6
    assert len(restored.pending) == 1
    print("persist ok")


if __name__ == "__main__":
    test_drive_rise_per_hour()
    test_quiet_hours()
    test_first_delay()
    test_quota_and_gap()
    test_pending_expiry()
    test_topic_repeat()
    test_feedback_loop()
    test_persist_roundtrip()
    print("PURPOSE ALL PASS")
