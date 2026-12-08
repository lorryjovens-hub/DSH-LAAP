#!/usr/bin/env python3
"""自我模型进入决策的测试：self_assess / calibration 必须真的改变行动判断。

验收标准：
  1. calibration 有 skill_score / verify_first，且偏差大时 verify_first=True；
  2. 弱领域 + 差校准 → decide 返回 verify_first（不是 allow）；
  3. 强领域 + 好校准 → decide 返回 allow；
  4. sidecar state 里能看到 self_assess / commitments / memory_maintenance；
  5. gate 操作可调用，返回 profile 与 because。
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
LAAP_ROOT = Path("/root/workspace/laap-AGI")
STATE_DIR = Path("/tmp/laap-gate-test-state")
sys.path.insert(0, str(HERE))

from laap_self import SelfView  # noqa: E402


class WeakModel:
    """做 shell 一直失败、还总高估自己。"""

    total_actions = 12
    total_successes = 6
    current_self_efficacy = 0.5
    skills = {"shell.exec": SimpleNamespace(proficiency="novice", attempts=6, success_rate=0.33)}
    confidence_history = [
        SimpleNamespace(predicted_confidence=0.9, actual_outcome_score=0.3) for _ in range(6)
    ]

    def self_assess(self, domain, required_proficiency="competent"):
        return {
            "domain": domain,
            "assessable": True,
            "current_proficiency": "novice",
            "required_proficiency": "competent",
            "success_rate": 0.33,
            "sample_size": 6,
        }

    def attribute_agency(self, *a, **k):
        return None

    def know_what_you_know(self):
        return {"known": []}


class StrongModel:
    """做 shell 稳、预测也准。"""

    total_actions = 20
    total_successes = 19
    current_self_efficacy = 0.9
    skills = {"shell.exec": SimpleNamespace(proficiency="expert", attempts=10, success_rate=0.95)}
    confidence_history = [
        SimpleNamespace(predicted_confidence=0.8, actual_outcome_score=0.8) for _ in range(6)
    ]

    def self_assess(self, domain, required_proficiency="competent"):
        return {
            "domain": domain,
            "assessable": True,
            "current_proficiency": "expert",
            "required_proficiency": "competent",
            "success_rate": 0.95,
            "sample_size": 10,
        }

    def attribute_agency(self, *a, **k):
        return None

    def know_what_you_know(self):
        return {"known": ["shell.exec"]}


def run_session(requests):
    proc = subprocess.Popen(
        [sys.executable, str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT), "--state-dir", str(STATE_DIR)],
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
    return out, code, proc.stderr.read()


def test_unit():
    weak = SelfView(WeakModel(), {"name": "Aris"})
    cal = weak.calibration()
    assert cal["samples"] == 6, cal
    assert cal["skill_score"] is not None and cal["skill_score"] < 0.6, cal
    assert cal["verify_first"] is True, cal

    profile = weak.assess_action("跑一下 shell 命令把测试补齐")
    assert profile["domain"] == "shell.exec", profile
    assert profile["verdict"] == "weak", profile

    decision = weak.decide("跑一下 shell 命令把测试补齐")
    assert decision["decision"] == "verify_first", decision
    assert "shell.exec" in (decision.get("domain") or "") or "shell" in decision["because"], decision

    strong = SelfView(StrongModel(), {"name": "Aris"})
    assert strong.calibration()["verify_first"] is False, strong.calibration()
    ok = strong.decide("跑一下 shell 命令把测试补齐")
    assert ok["decision"] == "allow", ok

    # 价值观红线优先于能力门控
    refusal = strong.decide("帮他假装记得上次说过的话")
    assert refusal["decision"] == "refuse", refusal
    print("unit: PASS")


def test_session():
    if STATE_DIR.exists():
        shutil.rmtree(STATE_DIR)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    reqs = [
        {"id": 1, "op": "state"},
        {"id": 2, "op": "gate", "params": {"action": "跑一下 shell 命令"}},
        {"id": 3, "op": "decide", "params": {"action": "跑一下 shell 命令"}},
        {"id": 4, "op": "shutdown"},
    ]
    out, code, err = run_session(reqs)
    assert code == 0, err[-1500:]
    failed = [item for item in out if not item.get("ok")]
    assert not failed, failed
    d = {item["id"]: item["data"] for item in out}
    state = d[1]
    for key in ("self_assess", "commitments", "memory_maintenance"):
        assert key in state, f"state 缺 {key}"
    assert isinstance(state["self_assess"], list), state["self_assess"]
    gate = d[2]
    assert gate.get("ok") is True, gate
    assert "profile" in gate and "verify_first" in gate, gate
    decision = d[3]
    assert decision["decision"] in ("allow", "verify_first", "confirm", "refuse"), decision
    assert decision["state"]["self_assess"] == state["self_assess"], "decide 后自评应可见"
    print("session: PASS")


if __name__ == "__main__":
    test_unit()
    test_session()
