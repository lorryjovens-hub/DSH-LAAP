#!/usr/bin/env python3
"""回归测试：用户自己说“我叫X”不能被学成“你喜欢叫我X”。

来源：2026-12-15 对照预实验（laap-ab/REPORT.md 第 3 节）——
用户说“我叫阿澈”，laap_usermodel._extract_calling_name 用 `叫(?:你)?X`
误把“阿澈”存成 calling_name，注入了“你喜欢叫我阿澈”。

单独运行（不需要 pytest）：
    /root/workspace/.venv-laap/bin/python sidecar/test_usermodel_name.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ARIS_BRAIN = Path("/root/workspace/laap-AGI/aris_brain")
if str(ARIS_BRAIN) not in sys.path:
    sys.path.insert(0, str(ARIS_BRAIN))

import laap_usermodel as um  # noqa: E402


def test_self_intro_is_not_a_calling_name():
    """“我叫X”是用户的名字，不是 ta 对助手的称呼。"""
    assert um._extract_calling_name("我叫阿澈，最近在做一个叫潮汐的桌面应用。") is None


def test_explicit_call_you_still_works():
    """“我就叫你X”仍然能学到 ta 怎么称呼助手。"""
    assert um._extract_calling_name("以后我就叫你阿澈") == "阿澈"


def test_aris_still_detected():
    assert um._extract_calling_name("早，Aris") == "Aris"


def main() -> int:
    test_self_intro_is_not_a_calling_name()
    test_explicit_call_you_still_works()
    test_aris_still_detected()
    print("usermodel calling-name regression: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
