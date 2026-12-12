#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""音乐频谱提取与基础显示 Demo（测试工具，不属于产品 UI）。

用法::

    python tests/demo/spectrum_demo.py                    # 自动合成一段测试音频
    python tests/demo/spectrum_demo.py D:\\music\\a.mp3     # 指定音频文件
    python tests/demo/spectrum_demo.py a.mp3 --force      # 忽略缓存，强制重新生成
    python tests/demo/spectrum_demo.py a.mp3 --no-gui     # 只提取并打印统计，不开窗
    python tests/demo/spectrum_demo.py a.mp3 --cache-dir D:\\tmp\\spectrum

窗口内容：

1. 顶部信息：文件、哈希、来源（cache / generated）、帧数、时长、帧率、频带数、耗时
2. 中部：全曲频谱热力图 + 播放头（鼠标点击/拖动可 seek）
3. 底部：当前位置的 64 段频带柱状图
4. 控制：播放/暂停、位置滑块、强制重新生成

说明：本脚本只是测试工具，因此直接用 Qt 基础控件自绘，未使用 styled 组件；
产品内若要展示频谱，需按项目规范走 styled 组件或先评审新组件。
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
import wave
from pathlib import Path
from typing import Optional

import numpy as np
from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from sopeek.services.music_spectrum_service import (  # noqa: E402
    BAND_COUNT,
    FRAME_RATE,
    MusicSpectrumService,
    SpectrumResult,
)

#: 热力图最大列数（帧数过多时等距降采样，避免建超大 QImage）。
_MAX_HEATMAP_COLUMNS = 1200
#: 播放推进定时器周期（毫秒）。
_TICK_MS = 16


def synth_demo_wav(path: str, seconds: float = 8.0) -> str:
    """合成一段带扫频与低频脉冲的测试音频。

    Args:
        path: 输出 WAV 路径。
        seconds: 时长（秒）。

    Returns:
        str: 输出路径。
    """
    sample_rate = 44100
    t = np.arange(int(sample_rate * seconds)) / sample_rate
    sweep = np.sin(2 * np.pi * (200.0 + 3800.0 * (t / seconds) ** 2) * t)
    kick = np.sin(2 * np.pi * 60.0 * t) * np.exp(-((t * 2.0) % 1.0) * 18.0)
    # 幅度控制在 ±0.7 以内，避免削波产生大量谐波掩盖真实的扫频轨迹
    samples = np.clip(0.3 * sweep + 0.4 * kick, -0.7, 0.7)
    pcm = (samples * 32767).astype("<i2")
    with wave.open(path, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm.tobytes())
    return path


def build_heatmap_image(bands: np.ndarray) -> Optional[QImage]:
    """把 ``[frames, bands]`` 频谱数组转成热力图 ``QImage``。

    Args:
        bands: 频谱数组，取值 ``[0, 1]``。

    Returns:
        Optional[QImage]: 行=频带（低频在下）、列=时间；无数据时返回 ``None``。
    """
    if bands is None or bands.size == 0:
        return None
    data = np.asarray(bands, dtype=np.float32)
    frame_count = data.shape[0]
    if frame_count > _MAX_HEATMAP_COLUMNS:
        step = max(1, frame_count // _MAX_HEATMAP_COLUMNS)
        data = data[::step]
    data = data.T[::-1]  # 行=频带（低频在下）

    red = np.clip(data * 3.0, 0.0, 1.0)
    green = np.clip(data * 3.0 - 1.0, 0.0, 1.0)
    blue = np.clip(data * 3.0 - 2.0, 0.0, 1.0)
    pixels = np.zeros((data.shape[0], data.shape[1], 4), dtype=np.uint8)
    pixels[..., 0] = (blue * 255).astype(np.uint8)
    pixels[..., 1] = (green * 255).astype(np.uint8)
    pixels[..., 2] = (red * 255).astype(np.uint8)
    pixels[..., 3] = 255

    image = QImage(
        pixels.data, pixels.shape[1], pixels.shape[0], QImage.Format_RGB32
    )
    return image.copy()  # 拷贝出独立缓冲，避免 numpy 数组被回收


class SpectrogramCanvas(QWidget):
    """全曲频谱热力图 + 播放头；点击/拖动可 seek。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(220)
        self._image: Optional[QImage] = None
        self._duration = 0.0
        self._position = 0.0
        self._on_seek = None

    def set_result(self, result: Optional[SpectrumResult]) -> None:
        """载入频谱结果并重建热力图。

        Args:
            result: 频谱结果；``None`` 表示清空。
        """
        self._image = build_heatmap_image(result.bands if result else None)
        self._duration = result.duration if result and result.ok else 0.0
        self._position = 0.0
        self.update()

    def set_position(self, position: float) -> None:
        """更新播放头位置（秒）。"""
        self._position = max(0.0, min(float(position), self._duration))
        self.update()

    def set_seek_callback(self, callback) -> None:
        """注册 seek 回调 ``callback(position_seconds)``。"""
        self._on_seek = callback

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 事件命名
        self._emit_seek(event.position().x())

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 事件命名
        if event.buttons() & Qt.LeftButton:
            self._emit_seek(event.position().x())

    def _emit_seek(self, x: float) -> None:
        if self._duration <= 0.0 or self._on_seek is None:
            return
        ratio = max(0.0, min(1.0, x / max(1, self.width())))
        self._on_seek(ratio * self._duration)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 事件命名
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(18, 18, 22))
        if self._image is None:
            painter.setPen(QColor(150, 150, 150))
            painter.drawText(self.rect(), Qt.AlignCenter, "无频谱数据")
            return
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.drawImage(QRectF(self.rect()), self._image)
        if self._duration > 0.0:
            x = self._position / self._duration * self.width()
            painter.setPen(QPen(QColor(255, 255, 255), 2))
            painter.drawLine(int(x), 0, int(x), self.height())


class SpectrumBarCanvas(QWidget):
    """当前位置的频带柱状图。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(180)
        self._frame: Optional[np.ndarray] = None

    def set_frame(self, frame: Optional[np.ndarray]) -> None:
        """设置当前帧（``[band_count]``，取值 ``[0, 1]``）。"""
        self._frame = frame
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 事件命名
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(18, 18, 22))
        frame = self._frame
        if frame is None or frame.size == 0:
            painter.setPen(QColor(150, 150, 150))
            painter.drawText(self.rect(), Qt.AlignCenter, "无频谱帧")
            return

        count = int(frame.size)
        width = self.width() / count
        for index in range(count):
            value = float(frame[index])
            height = value * (self.height() - 4)
            color = QColor(
                int(255 * min(1.0, value * 1.6)),
                int(200 * min(1.0, value * 1.2)),
                int(90 + 120 * value),
            )
            painter.fillRect(
                QRectF(
                    index * width + width * 0.15,
                    self.height() - height,
                    max(1.0, width * 0.7),
                    height,
                ),
                color,
            )


class SpectrumDemoWindow(QWidget):
    """频谱提取与基础显示的主窗口。"""

    def __init__(self, file_path: str, cache_dir: Optional[str]) -> None:
        super().__init__()
        self.setWindowTitle("Sopeek 频谱提取 / 显示 Demo")
        self.resize(980, 720)
        self._file_path = file_path
        self._service = MusicSpectrumService(cache_dir)
        self._service.initialize()
        self._result: Optional[SpectrumResult] = None
        self._position = 0.0
        self._playing = False
        self._last_tick = 0.0

        self._info = QLabel("正在提取频谱…")
        self._info.setWordWrap(True)
        self._heatmap = SpectrogramCanvas()
        self._bars = SpectrumBarCanvas()
        self._slider = QSlider(Qt.Horizontal)
        self._slider.setRange(0, 1000)
        self._play_button = QPushButton("播放")
        self._force_button = QPushButton("强制重新生成")
        self._time_label = QLabel("0.00 / 0.00 s")

        layout = QVBoxLayout(self)
        layout.addWidget(self._info)
        layout.addWidget(self._heatmap, 3)
        layout.addWidget(self._bars, 2)
        controls = QHBoxLayout()
        controls.addWidget(self._play_button)
        controls.addWidget(self._slider, 1)
        controls.addWidget(self._time_label)
        controls.addWidget(self._force_button)
        layout.addLayout(controls)

        self._play_button.clicked.connect(self._toggle_play)
        self._force_button.clicked.connect(lambda: self._load(force=True))
        self._slider.valueChanged.connect(self._on_slider)
        self._heatmap.set_seek_callback(self._seek_to)

        self._timer = QTimer(self)
        self._timer.setInterval(_TICK_MS)
        self._timer.timeout.connect(self._on_tick)

        self._load(force=False)

    # ── 数据加载 ─────────────────────────────────────────────────────

    def _load(self, *, force: bool) -> None:
        """提取（或读取缓存）频谱并刷新界面。"""
        self._playing = False
        self._timer.stop()
        self._play_button.setText("播放")

        started = time.perf_counter()
        result = self._service.prepare(self._file_path, force=force)
        elapsed_ms = (time.perf_counter() - started) * 1000.0

        if self._result is not None:
            self._result.release()
        self._result = result if result.ok else None
        self._heatmap.set_result(self._result)
        self._position = 0.0
        self._refresh_frame()

        if result.ok:
            self._info.setText(
                f"文件：{self._file_path}\n"
                f"哈希：{result.file_hash[:16]}…    来源：{result.source}"
                f"    耗时：{elapsed_ms:.1f} ms\n"
                f"帧数：{result.frame_count}    时长：{result.duration:.2f} s"
                f"    帧率：{FRAME_RATE:.2f} fps    频带：{BAND_COUNT}"
            )
        else:
            self._info.setText(
                f"文件：{self._file_path}\n频谱不可用（已降级，播放不受影响）：{result.error}"
            )

    # ── 播放与取帧 ───────────────────────────────────────────────────

    def _toggle_play(self) -> None:
        if self._result is None:
            return
        self._playing = not self._playing
        self._play_button.setText("暂停" if self._playing else "播放")
        if self._playing:
            self._last_tick = time.perf_counter()
            self._timer.start()
        else:
            self._timer.stop()

    def _on_tick(self) -> None:
        now = time.perf_counter()
        step = now - self._last_tick
        self._last_tick = now
        position = self._position + step
        if self._result is not None and position >= self._result.duration:
            position = 0.0
        self._seek_to(position)

    def _on_slider(self, value: int) -> None:
        if self._result is None or self._result.duration <= 0.0:
            return
        self._seek_to(self._result.duration * value / 1000.0)

    def _seek_to(self, position: float) -> None:
        """跳到指定位置并立即取帧（验证 seek 无断流）。"""
        self._position = max(0.0, float(position))
        self._refresh_frame()

    def _refresh_frame(self) -> None:
        result = self._result
        frame = result.frame_at(self._position) if result is not None else None
        self._bars.set_frame(frame)
        self._heatmap.set_position(self._position)
        if result is not None and result.duration > 0.0:
            self._slider.blockSignals(True)
            self._slider.setValue(int(self._position / result.duration * 1000))
            self._slider.blockSignals(False)
            self._time_label.setText(
                f"{self._position:.2f} / {result.duration:.2f} s"
            )
        else:
            self._time_label.setText("0.00 / 0.00 s")

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 事件命名
        self._timer.stop()
        if self._result is not None:
            self._result.release()
            self._result = None
        self._service.dispose()
        super().closeEvent(event)


def run_headless(file_path: str, cache_dir: Optional[str], *, force: bool) -> int:
    """不开窗，只提取频谱并打印统计（用于快速验证提取链路）。

    Args:
        file_path: 音频路径。
        cache_dir: 缓存目录；``None`` 使用应用默认缓存目录。
        force: 是否强制重新生成。

    Returns:
        int: 进程退出码（0 成功，1 失败）。
    """
    service = MusicSpectrumService(cache_dir)
    service.initialize()
    started = time.perf_counter()
    result = service.prepare(file_path, force=force)
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    print(f"文件      : {file_path}")
    print(f"哈希      : {result.file_hash}")
    print(f"来源      : {result.source}")
    print(f"耗时      : {elapsed_ms:.1f} ms")
    print(f"帧数/时长 : {result.frame_count} 帧 / {result.duration:.2f} s")
    print(f"帧率/频带 : {FRAME_RATE:.2f} fps / {BAND_COUNT} 段")
    if not result.ok:
        print(f"失败原因  : {result.error}")
        return 1

    for position in (0.0, result.duration * 0.25, result.duration * 0.5, result.duration):
        frame = result.frame_at(position)
        peak = int(np.argmax(frame)) if frame is not None else -1
        peak_value = float(frame.max()) if frame is not None else 0.0
        print(
            f"  t={position:7.2f}s  frame={'OK' if frame is not None else 'None'}"
            f"  峰值频带={peak:2d}  峰值={peak_value:.3f}"
        )
    result.release()
    service.dispose()
    return 0


def main() -> int:
    """命令行入口。

    Returns:
        int: 进程退出码。
    """
    parser = argparse.ArgumentParser(description="Sopeek 频谱提取与显示 Demo")
    parser.add_argument("file", nargs="?", help="音频文件路径；省略则合成测试音频")
    parser.add_argument("--cache-dir", default=None, help="频谱缓存目录")
    parser.add_argument("--force", action="store_true", help="忽略缓存强制重新生成")
    parser.add_argument("--no-gui", action="store_true", help="只打印统计，不开窗")
    args = parser.parse_args()

    if args.file:
        file_path = args.file
    else:
        file_path = synth_demo_wav(
            os.path.join(tempfile.gettempdir(), "sopeek-spectrum-demo.wav")
        )
        print(f"未指定音频，已合成测试音频：{file_path}")

    if args.no_gui:
        return run_headless(file_path, args.cache_dir, force=args.force)

    app = QApplication(sys.argv)
    window = SpectrumDemoWindow(file_path, args.cache_dir)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
