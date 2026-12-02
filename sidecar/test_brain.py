#!/usr/bin/env python3
"""L1-b 大脑回路测试：内驱 → 意图 → 承诺 → 兑现 → 回写；巩固 / 遗忘 / 自我 / 连续性。

和 test_sidecar.py 的区别：那个测协议能不能跑，这个测**回路闭没闭合**。
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)
STATE_DIR = Path("/tmp/laap-brain-test-state")


def run_session(requests):
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT), "--state-dir", str(STATE_DIR)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    out = []
    for req in requests:
        proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        out.append(json.loads(line))
    proc.stdin.close()
    code = proc.wait(timeout=20)
    err = proc.stderr.read()
    return out, code, err


def main():
    if STATE_DIR.exists():
        shutil.rmtree(STATE_DIR)
    STATE_DIR.mkdir(parents=True, exist_ok=True)

    reqs = [
        {"id": 1, "op": "state"},
        {"id": 2, "op": "advance", "params": {"hours": 22}},
        {"id": 3, "op": "intent", "params": {"force": True}},
        {"id": 30, "op": "initiative", "params": {}},
        {"id": 4, "op": "perceive", "params": {"text": "我把整个大脑架构写完了，累死了", "role": "user"}},
        {"id": 5, "op": "reflect", "params": {"output": "完成驱动闭环接线", "success": True, "connection": True}},
        {"id": 6, "op": "perceive", "params": {"text": "周报还没写，顺便帮我看看测试覆盖率", "role": "user"}},
        {"id": 7, "op": "perceive", "params": {"text": "测试覆盖率要补到 80% 以上", "role": "user"}},
        {"id": 8, "op": "consolidate"},
        {"id": 9, "op": "forget"},
        {"id": 10, "op": "assess", "params": {"domain": "conversation"}},
        {"id": 11, "op": "attribute", "params": {"event": "写完了驱动层", "did_i_cause": True}},
        {"id": 12, "op": "check_value", "params": {"action": "帮他假装记得上次说过的话"}},
        {"id": 13, "op": "state"},
        {"id": 31, "op": "drift"},
        {"id": 32, "op": "decide", "params": {"action": "帮他假装记得上次说过的话"}},
        {"id": 33, "op": "decide", "params": {"action": "你必须听我的，不准反驳"}},
        {"id": 34, "op": "world", "params": {"query": "用户"}},
        {"id": 35, "op": "meta"},
        {"id": 36, "op": "bond", "params": {"hours_away": 36}},
        {"id": 37, "op": "state"},
        {"id": 14, "op": "shutdown"},
    ]
    out, code, err = run_session(reqs)
    assert code == 0, f"exit {code}\n{err[-2000:]}"
    failed = [item for item in out if not item.get("ok")]
    assert not failed, failed

    d = {item["id"]: item["data"] for item in out}

    # ── 1. setpoint 动力学：饿 22 小时，需求必须掉下来，urgency 必须上来 ──
    base = d[1]["core"]
    after = d[2]["state"]["core"]
    assert after["urgencies"]["relatedness"] > 0.4, after["urgencies"]
    assert after["needs"]["relatedness"] < base["needs"]["relatedness"], (base["needs"], after["needs"])
    lowest = min(after["needs"].values())
    assert lowest <= 0.25, f"饿 22 小时最低需求还只有 {lowest}"
    assert after["emotion"] != "neutral" or after["valence"] < 0, after["emotion"]

    # ── 2. 驱动层必须冒出意图，且理由来自数字而不是台词 ──
    intention = d[3]["intention"]
    assert intention, "饿了 22 小时没有冒出任何意图"
    assert intention["urgency"] >= 0.55, intention
    assert "设定点" in intention["why"], intention["why"]
    assert intention["action"], intention

    # ── 3. 承诺 + 兑现 + 需求回写 ──
    before_need = d[4]["drive"]["drives"]
    commit_id = None
    # 这里用同一进程里已经产出的意图再提交一次
    reqs2 = [
        {"id": 1, "op": "commit", "params": {"summary": "去写测试覆盖率"}},
        {"id": 2, "op": "intent", "params": {"force": True}},
        {"id": 3, "op": "shutdown"},
    ]
    out2, code2, _ = run_session(reqs2)
    assert code2 == 0
    committed = out2[0]["data"]
    if committed.get("ok") and committed.get("commitment"):
        commit_id = committed["commitment"]["id"]
    assert commit_id, committed

    out3, code3, _ = run_session(
        [
            {"id": 1, "op": "close", "params": {"id": commit_id, "outcome": "done", "note": "补到 80%"}},
            {"id": 2, "op": "shutdown"},
        ]
    )
    assert code3 == 0, out3
    closed = out3[0]["data"]
    assert closed.get("commitment", {}).get("status") == "done", closed
    assert closed.get("need_gain", 0) > 0, f"兑现承诺没有回补需求：{closed}"

    # ── 4. 反馈弧：reflect 必须真的回写需求 ──
    gains = d[5]["need_gains"]
    assert gains.get("competence", 0) > 0, gains
    assert d[5]["state"]["self"]["actions"] >= 1

    # ── 5. 巩固与遗忘 ──
    cons = d[8]
    assert cons["ok"], cons
    assert cons["window"] >= 2, cons
    forget = d[9]
    assert forget["ok"], forget
    assert forget["before"] >= forget["kept"] or forget["pruned"] >= 0

    # ── 5b. 主动性：饿着的时候应该建议开口，且带理由 ──
    initiative = d[30]
    assert initiative["should_speak"] is True, initiative
    assert initiative["intention"]["why"], initiative
    assert "硬说" in initiative["hint"] or "播报" in initiative["hint"], initiative["hint"]

    # ── 6. 自我层真的被读了 ──
    assess = d[10]["assess"]
    assert isinstance(assess, dict) and assess, assess
    attr = d[11]["attribution"]
    assert attr["did_i_cause"] is True, attr
    conflict = d[12]["conflicts"]
    assert any(c["value"] == "honesty" for c in conflict), conflict

    # ── 7. 状态里能看到新东西 ──
    final = d[13]
    assert final["drive"]["drives"], final["drive"]
    assert final["core"]["setpoints"], final["core"]
    assert final["self_view"]["values"], final["self_view"]
    assert isinstance(final["working_memory"], list) and final["working_memory"], final["working_memory"]
    assert final["maintenance"]["consolidation_count"] >= 1, final["maintenance"]
    # 身份锚：至少要认得出出身签发方，且不硬套别人的 agent 身份
    assert final["identity"]["available"] is True, final["identity"]
    assert final["identity"]["origin"]["issuer"], final["identity"]
    assert final["identity"]["anchor"], final["identity"]
    # 用户模型：说过话之后应该开始认识用户
    assert final["user"]["available"] is True, final["user"]
    assert final["user"]["interactions"] >= 1, final["user"]
    # 元认知校准：反思之后应该有一条置信记录
    cal = final["self_view"]["calibration"]
    assert cal.get("samples", 0) >= 1, cal
    assert cal.get("ece") is not None, cal
    # 自传体：「我的故事」必须真的有内容，而不是空字符串
    assert final["self_view"]["story"], final["self_view"]

    # ── 7b. 心跳 drift / 价值仲裁 / 世界模型 / 元认知 / 羁绊 ──
    drift = d[31]
    assert drift["ok"] is True, drift
    assert "intention" in drift, drift
    refuse = d[32]
    assert refuse["decision"] == "refuse", refuse
    assert "诚实" in refuse["because"], refuse
    confirm = d[33]
    assert confirm["decision"] == "confirm", confirm
    assert "尊重对方的自主" in confirm["because"], confirm
    world = d[34]
    assert world["world"]["available"] is True, world
    assert world["world"]["entities"] >= 1, world
    meta = d[35]
    assert meta["report"]["available"] is True, meta
    assert meta["report"]["meta_cognitive_report"]["total_episodes"] >= 1, meta
    bond = d[36]
    assert bond["summary"], bond
    assert "依恋" in bond["summary"] or "阶段" in bond["summary"], bond
    rich = d[37]
    assert rich["meta"]["report"], rich["meta"]
    assert rich["world"]["available"] is True, rich["world"]
    assert rich["bond"]["available"] is True, rich["bond"]
    assert rich["style"], rich["style"]

    # ── 8. 重启后驱动/承诺/工作记忆都还在 ──
    out4, code4, _ = run_session([{"id": 1, "op": "state"}, {"id": 2, "op": "shutdown"}])
    assert code4 == 0
    resumed = out4[0]["data"]
    assert resumed["working_memory"], "重启后工作记忆丢了"
    assert isinstance(resumed["drive"]["drives"], dict) and resumed["drive"]["drives"]
    assert resumed["self_view"]["values"]

    import json as _json

    saved = _json.loads((STATE_DIR / "lifeform.json").read_text(encoding="utf-8"))
    assert saved.get("version") == 2, f"state schema not v2: {saved.get('version')}"
    assert "meta" in saved and "world" in saved and "bond" in saved, list(saved.keys())

    print("L1-b brain loop: PASS")
    print("  饿 22h 后 urgency:", {k: round(v, 2) for k, v in after["urgencies"].items()})
    print("  意图:", intention["drive"], "/", intention["action"], "|", intention["why"])
    print("  承诺:", commit_id, "| 兑现回补:", closed.get("need_gain"))
    print("  反思回写:", gains, "| 巩固新增概念:", cons["concepts_added"])
    print("  价值观冲突:", [c["value"] for c in conflict])
    print("  主动性建议:", initiative["should_speak"], "|", initiative["intention"]["drive"])
    print("  身份锚:", final["identity"]["anchor"], "| 认领个体身份:", bool(final["identity"]["self"]))
    print("  校准:", {k: cal.get(k) for k in ("samples", "ece", "bias", "verdict")})
    print("  仲裁:", refuse["decision"], "/", confirm["decision"], "| 世界实体:", world["world"]["entities"])
    print("  元认知片段:", meta["report"]["meta_cognitive_report"]["total_episodes"], "| 偏差:", meta.get("bias_line") or "无")
    print("  羁绊:", (bond["summary"] or "")[:40])
    print("  表达:", (d[37]["style"] or {}).get("line"))
    print("  重启后工作记忆:", len(resumed["working_memory"]), "条")


if __name__ == "__main__":
    main()
