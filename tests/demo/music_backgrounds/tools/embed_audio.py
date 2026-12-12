#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 assets/audio/*.mp3 内嵌为 js/audio-data.js（base64）。

为什么需要内嵌：演示要求「双击 index.html 就能运行」。在 file:// 协议下
浏览器把每个本地文件当成独立来源，fetch() 会被拦截，<audio> 接
MediaElementAudioSourceNode 也会被判定跨域而输出静音；内嵌成 base64 后
直接 decodeAudioData，file:// 与 http:// 都能取到频谱数据。

用法::

    python tools/embed_audio.py            # 重新生成 js/audio-data.js
    python tools/embed_audio.py --check    # 只校验现有文件是否与音频一致

替换/新增自己的音频：把 MP3 放进 assets/audio/，然后重新执行本脚本。
曲目显示名来自 assets/audio/tracks.json（没有该文件时用文件名推导）。
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parents[1]
AUDIO_DIR = ROOT / "assets" / "audio"
OUT_PATH = ROOT / "js" / "audio-data.js"

HEADER = """/*!
 * MusicViz — 内置示例音频（base64）
 * ---------------------------------------------------------------------------
 * 本文件由 tools/embed_audio.py 自动生成，请勿手改。
 * 重新生成：python tools/embed_audio.py
 * 源文件：assets/audio/*.mp3（可用 tools/make_sample_audio.py 重新合成）
 *
 * 字段：id / title / artist / mime / base64
 */
"""


def slug(text: str) -> str:
    """把任意文件名整理成 kebab-case 的 id。"""
    cleaned = re.sub(r"[^0-9A-Za-z]+", "-", text).strip("-").lower()
    return cleaned or "track"


def load_meta() -> Dict[str, Dict[str, str]]:
    """读取 assets/audio/tracks.json（可选）。"""
    meta_path = AUDIO_DIR / "tracks.json"
    if not meta_path.exists():
        return {}
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        print(f"警告：读取 {meta_path.name} 失败（{exc}），将用文件名推导曲目信息", file=sys.stderr)
        return {}
    return data if isinstance(data, dict) else {}


def collect() -> List[Dict[str, str]]:
    """收集音频文件并组装成待写出的条目。"""
    meta = load_meta()
    files = sorted(AUDIO_DIR.glob("*.mp3"))
    entries: List[Dict[str, str]] = []
    for path in files:
        info = meta.get(path.name, {})
        entries.append(
            {
                "id": info.get("id") or slug(path.stem),
                "title": info.get("title") or path.stem,
                "artist": info.get("artist") or "Sopeek Demo",
                "mime": "audio/mpeg",
                "base64": base64.b64encode(path.read_bytes()).decode("ascii"),
            }
        )
    return entries


def render(entries: List[Dict[str, str]]) -> str:
    """渲染 js/audio-data.js 内容。"""
    lines = [HEADER, "window.MusicViz = window.MusicViz || {};", "window.MusicViz.AUDIO_TRACKS = ["]
    for entry in entries:
        lines.append("  " + json.dumps(entry, ensure_ascii=False) + ",")
    lines.append("];")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="把示例音频内嵌为 js/audio-data.js")
    parser.add_argument("--check", action="store_true", help="只校验，不写文件")
    args = parser.parse_args()

    if not AUDIO_DIR.exists():
        print(f"未找到音频目录：{AUDIO_DIR}", file=sys.stderr)
        return 1
    entries = collect()
    if not entries:
        print(f"{AUDIO_DIR} 下没有 MP3 文件", file=sys.stderr)
        return 1

    content = render(entries)
    if args.check:
        if not OUT_PATH.exists():
            print(f"缺少 {OUT_PATH.relative_to(ROOT)}", file=sys.stderr)
            return 1
        if OUT_PATH.read_text(encoding="utf-8") != content:
            print(f"{OUT_PATH.relative_to(ROOT)} 与 assets/audio 不同步，请重新生成", file=sys.stderr)
            return 1
        print(f"{OUT_PATH.relative_to(ROOT)} 已是最新（{len(entries)} 首）")
        return 0

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(content, encoding="utf-8", newline="\n")
    size_kb = OUT_PATH.stat().st_size / 1024
    print(f"已写入 {OUT_PATH.relative_to(ROOT)}（{len(entries)} 首，{size_kb:.0f} KB）")
    for entry in entries:
        print(f"  - {entry['id']}: {entry['title']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
