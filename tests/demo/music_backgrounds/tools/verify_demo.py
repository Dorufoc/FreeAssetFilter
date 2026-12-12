#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自动化验证演示（Playwright + Chromium）。

逐个切换效果并检查：

1. 页面没有 JS 报错（``console.error`` / 未捕获异常）；
2. 画面非空（量化后的颜色数量与亮度方差）；
3. 画面在动（相隔 300 ms 的两帧内容不同）；
4. 帧率与单帧绘制耗时；
5. 暂停音频后（待机状态）效果依然能正常渲染。

用法::

    python tools/verify_demo.py                          # 全部效果
    python tools/verify_demo.py --only neon-synthwave,aurora
    python tools/verify_demo.py --seconds 3 --shots D:/tmp/shots
    python tools/verify_demo.py --quality high           # 固定画质档位
    python tools/verify_demo.py --headed                 # 有头模式（真实显示器 + GPU）

注意：无头 Chromium 使用软件光栅化，帧率普遍低于真实环境；
``--headed`` 或 ``--channel chrome`` 更接近用户实际体验。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]

#: 在页面内把主画布缩小到 96×54 后统计颜色与亮度分布。
PROBE_JS = """
() => {
  const src = document.getElementById('stage');
  const probe = document.createElement('canvas');
  probe.width = 96;
  probe.height = 54;
  const g = probe.getContext('2d', { willReadFrequently: true });
  g.drawImage(src, 0, 0, 96, 54);
  const data = g.getImageData(0, 0, 96, 54).data;
  let sum = 0;
  let sumSq = 0;
  let hash = 0;
  const colors = new Set();
  for (let i = 0; i < data.length; i += 4) {
    const r = data[i];
    const gg = data[i + 1];
    const b = data[i + 2];
    const lum = 0.2126 * r + 0.7152 * gg + 0.0722 * b;
    sum += lum;
    sumSq += lum * lum;
    hash = (hash * 31 + r * 3 + gg * 5 + b * 7) >>> 0;
    colors.add(((r >> 4) << 8) | ((gg >> 4) << 4) | (b >> 4));
  }
  const n = data.length / 4;
  const mean = sum / n;
  return {
    colors: colors.size,
    mean: mean,
    variance: sumSq / n - mean * mean,
    hash: hash
  };
}
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="验证音乐动态背景演示")
    parser.add_argument("--only", default="", help="只验证这些效果 id（逗号分隔）")
    parser.add_argument("--seconds", type=float, default=2.0, help="每个效果的测量时长（秒）")
    parser.add_argument("--width", type=int, default=1600, help="视口宽度")
    parser.add_argument("--height", type=int, default=900, help="视口高度")
    parser.add_argument("--quality", default="", help="固定画质档位：high/medium/low/minimal")
    parser.add_argument("--min-fps", type=float, default=55.0, help="平均帧率下限")
    parser.add_argument("--max-render-ms", type=float, default=8.0, help="单帧绘制耗时上限（毫秒）")
    parser.add_argument("--shots", default="", help="把每个效果的截图保存到该目录")
    parser.add_argument("--headed", action="store_true", help="有头模式（需要真实显示器）")
    parser.add_argument("--channel", default="", help="使用系统浏览器渠道，如 chrome / msedge")
    parser.add_argument("--skip-idle", action="store_true", help="跳过暂停状态检查")
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("未安装 playwright：python -m pip install playwright", file=sys.stderr)
        return 2

    shots_dir: Optional[Path] = Path(args.shots) if args.shots else None
    if shots_dir:
        shots_dir.mkdir(parents=True, exist_ok=True)

    only = {item.strip() for item in args.only.split(",") if item.strip()}
    url = (ROOT / "index.html").as_uri() + "?autoplay=1"

    failures: List[str] = []
    warnings: List[str] = []
    rows: List[Dict[str, object]] = []

    with sync_playwright() as p:
        launch_kwargs = {
            "headless": not args.headed,
            "args": ["--autoplay-policy=no-user-gesture-required"],
        }
        if args.channel:
            launch_kwargs["channel"] = args.channel
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page(viewport={"width": args.width, "height": args.height})

        load_errors: List[str] = []
        live_errors: List[str] = []
        page.on(
            "console",
            lambda msg: (load_errors if not live_errors and not rows else live_errors).append(msg.text)
            if msg.type == "error"
            else None,
        )
        page.on("pageerror", lambda exc: live_errors.append(str(exc)))

        page.goto(url)
        try:
            page.wait_for_function(
                "() => window.MusicViz && MusicViz.app && MusicViz.app.engine.tracks.length > 0",
                timeout=30000,
            )
        except Exception as exc:  # noqa: BLE001 - 需要把失败原因原样展示
            print(f"页面初始化失败：{exc}", file=sys.stderr)
            for text in load_errors + live_errors:
                print(f"  [console] {text}", file=sys.stderr)
            browser.close()
            return 1

        if load_errors:
            for text in load_errors:
                warnings.append(f"加载期控制台报错：{text}")

        if args.quality:
            page.evaluate("(q) => MusicViz.app.stage.setQualityMode(q)", args.quality)

        # 页面带 ?autoplay=1 且浏览器允许自动播放时会直接开始；否则用脚本触发播放
        if not page.evaluate("() => MusicViz.app.engine.playing"):
            page.evaluate("() => MusicViz.app.play()")
        try:
            page.wait_for_function(
                "() => MusicViz.app.engine.playing && MusicViz.app.analyzer.level > 0.02",
                timeout=15000,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"音频未能播放：{exc}", file=sys.stderr)
            browser.close()
            return 1

        effects = page.evaluate(
            "() => MusicViz.app.effects().map((d) => ({ id: d.id, name: d.name, index: d.index }))"
        )
        if only:
            effects = [item for item in effects if item["id"] in only]
        if not effects:
            print("没有匹配到任何效果", file=sys.stderr)
            browser.close()
            return 1

        print(f"共 {len(effects)} 个效果，视口 {args.width}×{args.height}，测量 {args.seconds:.1f}s/个")
        print("-" * 96)
        print(
            f"{'#':>3} {'id':<22}{'fps':>7}{'fpsMin':>8}{'msAvg':>8}{'msMax':>8}"
            f"{'colors':>8}{'anim':>6}{'err':>5}  结果"
        )
        print("-" * 96)

        for item in effects:
            live_errors.clear()
            page.evaluate("(id) => MusicViz.app.setEffect(id, { immediate: true })", item["id"])
            page.wait_for_timeout(400)
            page.evaluate("() => MusicViz.app.stage.resetStats()")
            page.wait_for_timeout(int(args.seconds * 1000))

            stats = page.evaluate("() => MusicViz.app.stats()")
            probe_a = page.evaluate(PROBE_JS)
            page.wait_for_timeout(300)
            probe_b = page.evaluate(PROBE_JS)

            if shots_dir:
                page.screenshot(path=str(shots_dir / f"{item['index']:02d}-{item['id']}.png"))

            animated = probe_a["hash"] != probe_b["hash"]
            blank = probe_a["colors"] < 4 or probe_a["variance"] < 1.0
            problems: List[str] = []
            if blank:
                problems.append("画面空白")
            if not animated:
                problems.append("画面静止")
            if stats["errors"]:
                problems.append(f"渲染异常×{stats['errors']}")
            if live_errors:
                problems.append("控制台报错")
            if stats["fps"] < args.min_fps:
                problems.append(f"帧率 {stats['fps']:.1f} < {args.min_fps:.0f}")
            if stats["renderMsAvg"] > args.max_render_ms:
                problems.append(f"绘制 {stats['renderMsAvg']:.1f}ms > {args.max_render_ms:.1f}ms")

            status = "OK" if not problems else "FAIL"
            for problem in problems:
                failures.append(f"{item['id']}: {problem}")
            for text in live_errors:
                failures.append(f"{item['id']}: console → {text}")

            print(
                f"{item['index']:>3} {item['id']:<22}{stats['fps']:>7.1f}{stats['fpsMin']:>8.1f}"
                f"{stats['renderMsAvg']:>8.2f}{stats['renderMsMax']:>8.2f}{probe_a['colors']:>8}"
                f"{('是' if animated else '否'):>6}{len(live_errors):>5}  {status}"
                + ("（" + "；".join(problems) + "）" if problems else "")
            )
            rows.append(item)

        # 待机（暂停）状态：所有效果仍应正常渲染且无报错
        if not args.skip_idle:
            page.evaluate("() => MusicViz.app.pause()")
            page.wait_for_timeout(600)
            idle_bad: List[str] = []
            for item in effects:
                live_errors.clear()
                page.evaluate("(id) => MusicViz.app.setEffect(id, { immediate: true })", item["id"])
                page.wait_for_timeout(350)
                probe = page.evaluate(PROBE_JS)
                stats = page.evaluate("() => MusicViz.app.stats()")
                if probe["colors"] < 3 or probe["variance"] < 0.5:
                    idle_bad.append(f"{item['id']}: 待机画面空白")
                if stats["errors"] or live_errors:
                    idle_bad.append(f"{item['id']}: 待机报错")
            print("-" * 96)
            if idle_bad:
                for text in idle_bad:
                    failures.append(text)
                    print(f"待机检查 FAIL  {text}")
            else:
                print(f"待机检查 OK    {len(effects)} 个效果在暂停状态下均正常渲染")

        browser.close()

    print("-" * 96)
    for text in warnings:
        print(f"警告：{text}")
    if failures:
        print(f"验证失败：{len(failures)} 项")
        for text in failures:
            print(f"  - {text}")
        return 1
    print(f"验证通过：{len(rows)} 个效果全部正常")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
