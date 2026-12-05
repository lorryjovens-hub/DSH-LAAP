"""竖屏视频流水线（ffmpeg 版，零 Python 依赖）。

为什么不用 OpenMotion：本机缺 Chromium，OpenMotion 的导出链路跑不起来；
ffmpeg 6.1.1 有，中文字体有，先用它把「图片/字幕/配音 → 竖屏成片」跑通。

对外能力：
  make_slide_video(images, out, seconds_per, audio=None, caption=None)
  probe(path) → 时长/分辨率

约束（写死，防手滑）：最多 8 张图、单张 1–15 秒、输出固定竖屏 1080×1920。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from typing import Any, Dict, List, Optional

SIZE = (1080, 1920)
FONT_CANDIDATES = (
    "/system/fonts/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
)
MAX_IMAGES = 8
MIN_SECONDS = 1.0
MAX_SECONDS = 15.0


def ffmpeg_available() -> bool:
    return bool(shutil.which("ffmpeg"))


def _font() -> str:
    for path in FONT_CANDIDATES:
        import os

        if os.path.exists(path):
            return path
    return ""


def _hex_escape(text: str) -> str:
    """drawtext 的 text= 里冒号/反斜杠要转义，中文直接放没问题。"""
    return str(text).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def build_slide_command(
    images: List[str],
    out: str,
    seconds_per: float = 4.0,
    audio: Optional[str] = None,
    caption: Optional[str] = None,
    size: tuple = SIZE,
) -> List[str]:
    """拼 ffmpeg 参数；单独抽出来方便单测（不真的转码）。"""
    if not images:
        raise ValueError("至少需要一张图")
    if len(images) > MAX_IMAGES:
        raise ValueError(f"最多 {MAX_IMAGES} 张图")
    seconds = max(MIN_SECONDS, min(MAX_SECONDS, float(seconds_per)))
    width, height = size
    cmd: List[str] = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for image in images:
        cmd += ["-loop", "1", "-t", f"{seconds:.2f}", "-i", image]
    if audio:
        cmd += ["-i", audio]
    filters: List[str] = []
    for idx in range(len(images)):
        filters.append(
            f"[{idx}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps=30[v{idx}]"
        )
    concat_inputs = "".join(f"[v{idx}]" for idx in range(len(images)))
    filters.append(f"{concat_inputs}concat=n={len(images)}:v=1:a=0[vcat]")
    last = "vcat"
    if caption:
        font = _font()
        draw = (
            f"drawtext=text='{_hex_escape(caption)}':fontsize={max(28, width // 28)}:fontcolor=white:"
            f"box=1:boxcolor=black@0.45:boxborderw=18:x=(w-text_w)/2:y=h-text_h-90"
        )
        if font:
            draw = f"drawtext=fontfile='{font}':" + draw[len("drawtext=") :]
        filters.append(f"[{last}]{draw}[vout]")
        last = "vout"
    cmd += ["-filter_complex", ";".join(filters), "-map", f"[{last}]"]
    if audio:
        cmd += ["-map", f"{len(images)}:a", "-shortest", "-c:a", "aac", "-b:a", "128k"]
    cmd += [
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        out,
    ]
    return cmd


def make_slide_video(
    images: List[str],
    out: str,
    seconds_per: float = 4.0,
    audio: Optional[str] = None,
    caption: Optional[str] = None,
) -> Dict[str, Any]:
    if not ffmpeg_available():
        return {"ok": False, "error": "ffmpeg 不可用"}
    cmd = build_slide_command(images, out, seconds_per=seconds_per, audio=audio, caption=caption)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        return {"ok": False, "error": (proc.stderr or "")[-800:], "cmd": cmd}
    return {"ok": True, "out": out, "probe": probe(out)}


def probe(path: str) -> Dict[str, Any]:
    """ffprobe 一段：时长、分辨率、有无音轨。"""
    if not shutil.which("ffprobe"):
        return {"available": False}
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-show_entries",
        "stream=codec_type,width,height",
        "-of",
        "json",
        path,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        return {"available": False, "error": (proc.stderr or "")[-300:]}
    try:
        data = json.loads(proc.stdout or "{}")
    except Exception:  # noqa: BLE001
        return {"available": False, "error": "bad ffprobe output"}
    duration = float((data.get("format") or {}).get("duration") or 0.0)
    video = next((s for s in data.get("streams") or [] if s.get("codec_type") == "video"), {})
    audio = next((s for s in data.get("streams") or [] if s.get("codec_type") == "audio"), {})
    return {
        "available": True,
        "duration": round(duration, 3),
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "has_audio": bool(audio),
    }
