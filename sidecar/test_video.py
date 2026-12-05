"""竖屏视频流水线测试：命令拼装 + 真跑一段小片（ffmpeg 不在就跳过）。"""

import os
import subprocess
import tempfile

from laap_video import build_slide_command, ffmpeg_available, make_slide_video, probe


def make_png(path, color="0x1b6ca8"):
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", f"color=c={color}:s=720x1280:d=1", "-frames:v", "1", path],
        check=True, timeout=60,
    )
    return path


def test_command_shape():
    cmd = build_slide_command(["a.png", "b.png"], "out.mp4", seconds_per=3, caption="数字生命", size=(1080, 1920))
    assert cmd[0] == "ffmpeg"
    assert "-filter_complex" in cmd and "-c:v" in cmd and "libx264" in cmd
    joined = " ".join(cmd)
    assert "concat=n=2" in joined
    assert "drawtext=" in joined
    assert "1080:1920" in joined
    assert cmd.count("-loop") == 2
    print("command shape ok")


def test_guard_limits():
    try:
        build_slide_command([], "x.mp4")
        raise AssertionError("空图应报错")
    except ValueError:
        pass
    try:
        build_slide_command([f"{i}.png" for i in range(9)], "x.mp4")
        raise AssertionError("超过 8 张应报错")
    except ValueError:
        pass
    cmd = build_slide_command(["a.png"], "x.mp4", seconds_per=99)
    assert "15.00" in cmd, "单张秒数应被截到 15"
    print("guards ok")


def test_real_render():
    if not ffmpeg_available():
        print("skip real render (no ffmpeg)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        img1 = make_png(os.path.join(tmp, "1.png"), "0x1b6ca8")
        img2 = make_png(os.path.join(tmp, "2.png"), "0xb8422e")
        out = os.path.join(tmp, "out.mp4")
        res = make_slide_video([img1, img2], out, seconds_per=2, caption="大肥鱼")
        assert res["ok"] is True, res.get("error")
        info = res["probe"]
        assert info["width"] == 1080 and info["height"] == 1920, info
        assert abs(info["duration"] - 4.0) < 1.0, info
        assert os.path.getsize(out) > 1000
        print("real render ok", info)


if __name__ == "__main__":
    test_command_shape()
    test_guard_limits()
    test_real_render()
    print("VIDEO ALL PASS")
