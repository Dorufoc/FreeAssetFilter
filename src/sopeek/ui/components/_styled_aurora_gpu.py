"""QRhi renderer for the styled aurora spectrum background.

Sopeek - 多功能文件预览与管理工具
Copyright (c) 2026 Dorufoc <dorofoc@outlook.com>

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
GNU Affero General Public License for more details.

遵循与 ``_styled_fluid_gpu.py`` 相同的 QRhiWidget 非原生合成架构：
- 非原生（不设 ``WA_NativeWindow``），参与顶层窗口 RHI 合成，窗口缩放无错位闪烁；
- 渲染尺寸一律取 ``colorTexture().pixelSize()``；
- ``initialize()`` 幂等，尺寸变化不重建管线/着色器；
- 着色器为 ``shaders/aurora.vert.qsb`` 与 ``shaders/aurora.frag.qsb``；
- std140 uniform block 大小固定为 208 字节（52 个 float），含 5 色调色板、
  4 维音频指标（bass/mid/treble/pulse）与 16 频段实时频谱。
"""

from __future__ import annotations

import logging
import struct
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import (
    QColor,
    QRhiBuffer,
    QRhiDepthStencilClearValue,
    QRhiGraphicsPipeline,
    QRhiShaderResourceBinding,
    QRhiShaderResourceBindings,
    QRhiShaderStage,
    QRhiVertexInputAttribute,
    QRhiVertexInputBinding,
    QRhiVertexInputLayout,
    QRhiViewport,
    QShader,
)
from PySide6.QtWidgets import QRhiWidget, QWidget

__all__ = ["_AuroraGPUShaderWidget"]

logger = logging.getLogger(__name__)

#: 全屏两个三角形（归一化设备坐标），每顶点 3 个 float。
_VERTEX_DATA = struct.pack(
    "18f",
    -1.0, 1.0, 0.0,
    -1.0, -1.0, 0.0,
    1.0, -1.0, 0.0,
    -1.0, 1.0, 0.0,
    1.0, -1.0, 0.0,
    1.0, 1.0, 0.0,
)

_VERTEX_STRIDE = 12
_QSB_VERT_NAME = "aurora.vert.qsb"
_QSB_FRAG_NAME = "aurora.frag.qsb"


def _qsb_path(name: str) -> Path:
    """返回编译后的着色器路径（源码态与 PyInstaller 冻结态同构）。"""
    from sopeek._paths import shaders_dir

    return shaders_dir() / name


class _AuroraGPUShaderWidget(QRhiWidget):
    """GPU 极光光谱背景渲染器（QRhiWidget + .qsb 着色器）。"""

    _PALETTE_SIZE = 5
    _SPECTRUM_BINS = 16
    #: std140 uniform block 大小（字节），与 shaders/aurora.frag 布局一致：
    #: 4 * vec4 (64B) + 5 * vec4 palette (80B) + 4 * vec4 spectrum (64B) = 208B。
    _UNIFORM_BLOCK_SIZE = 208

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)

        self._time: float = 0.0
        self._noise_offset: tuple[float, float] = (0.0, 0.0)
        self._flow_phase: float = 0.0
        self._activity: float = 0.0
        self._overlay_color = QColor(0, 0, 0, 0)
        self._audio_metrics: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
        self._palette = [QColor(0, 0, 0, 255)] * self._PALETTE_SIZE
        self._spectrum = [0.0] * self._SPECTRUM_BINS

        self._vbuf: QRhiBuffer | None = None
        self._ubuf: QRhiBuffer | None = None
        self._srb: QRhiShaderResourceBindings | None = None
        self._pipeline: QRhiGraphicsPipeline | None = None
        self._initialized = False
        self._rhi = None
        self._render_pass = None
        self._uniform_version = 0
        self._drawn_key: tuple[int, int, int] | None = None

    def is_ready(self) -> bool:
        """渲染管线是否已成功创建。"""
        return self._initialized

    def _apply_texture_cap(self) -> None:
        """把颜色缓冲等比限制在内存档位上限内（复用流体纹理预算）。"""
        setter = getattr(self, "setFixedColorTextureSize", None)
        if setter is None:
            return
        try:
            from sopeek.core.memory_budget import get_memory_budget

            cap = int(get_memory_budget().tier.fluid_texture_max_px)
        except Exception:  # noqa: BLE001
            cap = 4096
        # 极光柔焦背景限制内部渲染长边 ≤960px，D3D11 硬件双线性上采样画质几乎无损，
        # 显著降低核显 344× 哈希/像素 的 EU 占用与 TDP 发热。
        cap = min(cap, 960)
        dpr = float(self.devicePixelRatioF())
        width = max(1, round(self.width() * dpr))
        height = max(1, round(self.height() * dpr))
        longest = max(width, height)
        try:
            if longest <= cap:
                setter(QSize())
                return
            scale = cap / longest
            setter(QSize(max(1, round(width * scale)), max(1, round(height * scale))))
        except (RuntimeError, TypeError):
            pass

    def resizeEvent(self, event: object) -> None:  # noqa: N802
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._apply_texture_cap()

    def showEvent(self, event: object) -> None:  # noqa: N802
        super().showEvent(event)  # type: ignore[arg-type]
        self._apply_texture_cap()

    def initialize(self, cb) -> None:  # noqa: ANN001
        """构建缓冲区、资源绑定与渲染管线（幂等）。"""
        rhi = self.rhi()
        if rhi is None:
            raise RuntimeError("QRhi is not available")

        render_target = self.renderTarget()
        if render_target is None:
            raise RuntimeError("QRhi 渲染目标不可用")
        render_pass = render_target.renderPassDescriptor()

        if self._initialized and self._rhi is rhi and self._render_pass is render_pass:
            self._drawn_key = None
            return

        self.releaseResources()

        vert_shader = self._load_shader(_QSB_VERT_NAME)
        frag_shader = self._load_shader(_QSB_FRAG_NAME)

        vbuf = rhi.newBuffer(
            QRhiBuffer.Type.Immutable, QRhiBuffer.UsageFlag.VertexBuffer, len(_VERTEX_DATA)
        )
        if not vbuf.create():
            raise RuntimeError("极光顶点缓冲区创建失败")
        rub = rhi.nextResourceUpdateBatch()
        rub.uploadStaticBuffer(vbuf, _VERTEX_DATA)
        cb.resourceUpdate(rub)

        ubuf = rhi.newBuffer(
            QRhiBuffer.Type.Dynamic,
            QRhiBuffer.UsageFlag.UniformBuffer,
            self._UNIFORM_BLOCK_SIZE,
        )
        if not ubuf.create():
            raise RuntimeError("极光 uniform 缓冲区创建失败")

        srb = rhi.newShaderResourceBindings()
        srb.setBindings(
            [
                QRhiShaderResourceBinding.uniformBuffer(
                    0, QRhiShaderResourceBinding.StageFlag.FragmentStage, ubuf
                )
            ]
        )
        if not srb.create():
            raise RuntimeError("极光着色器资源绑定创建失败")

        layout = QRhiVertexInputLayout()
        layout.setBindings([QRhiVertexInputBinding(_VERTEX_STRIDE)])
        layout.setAttributes(
            [
                QRhiVertexInputAttribute(
                    0, 0, QRhiVertexInputAttribute.Format.Float3, 0
                )
            ]
        )

        pipeline = rhi.newGraphicsPipeline()
        pipeline.setShaderStages(
            [
                QRhiShaderStage(QRhiShaderStage.Type.Vertex, vert_shader),
                QRhiShaderStage(QRhiShaderStage.Type.Fragment, frag_shader),
            ]
        )
        pipeline.setVertexInputLayout(layout)
        pipeline.setShaderResourceBindings(srb)
        pipeline.setTopology(QRhiGraphicsPipeline.Topology.Triangles)
        pipeline.setSampleCount(1)
        pipeline.setTargetBlends([QRhiGraphicsPipeline.TargetBlend()])
        pipeline.setRenderPassDescriptor(render_pass)
        import time as _time

        _t0 = _time.perf_counter()
        if not pipeline.create():
            raise RuntimeError("极光渲染管线创建失败")
        try:
            dev_info = rhi.driverInfo()
            dev_name = bytes(dev_info.deviceName).decode("utf-8", "replace")
            logger.info(
                "极光 QRhi 管线就绪：backend=%s device=%s (%.1fms)",
                rhi.backendName(),
                dev_name,
                (_time.perf_counter() - _t0) * 1000.0,
            )
        except Exception:  # noqa: BLE001 - 仅用于诊断日志
            logger.debug(
                "极光 QRhi 管线创建耗时: %.1fms",
                (_time.perf_counter() - _t0) * 1000.0,
            )

        self._vbuf = vbuf
        self._ubuf = ubuf
        self._srb = srb
        self._pipeline = pipeline
        self._rhi = rhi
        self._render_pass = render_pass
        self._initialized = True
        self._drawn_key = None

    @staticmethod
    def _load_shader(name: str) -> QShader:
        """加载并校验 ``.qsb`` 着色器。"""
        path = _qsb_path(name)
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise RuntimeError(f"极光着色器文件读取失败：{path}") from exc
        shader = QShader.fromSerialized(data)
        if not shader.isValid():
            raise RuntimeError(f"极光着色器反序列化失败：{path}")
        return shader

    def releaseResources(self) -> None:
        """释放 QRhi 资源。"""
        self._initialized = False
        for resource in (self._pipeline, self._srb, self._ubuf, self._vbuf):
            if resource is not None:
                try:
                    resource.destroy()
                except Exception:  # noqa: BLE001
                    pass
        self._pipeline = None
        self._srb = None
        self._ubuf = None
        self._vbuf = None
        self._rhi = None
        self._render_pass = None
        self._drawn_key = None

    def render(self, cb) -> None:  # noqa: ANN001
        """把极光光谱背景绘制到 QRhi 渲染目标。"""
        if not self._initialized or self._pipeline is None or self._ubuf is None:
            return
        if self.width() <= 0 or self.height() <= 0:
            return

        rhi = self.rhi()
        render_target = self.renderTarget()
        color_texture = self.colorTexture()
        if rhi is None or render_target is None or color_texture is None:
            return

        size = color_texture.pixelSize()
        physical_width = max(1, int(size.width()))
        physical_height = max(1, int(size.height()))

        key = (physical_width, physical_height, self._uniform_version)
        if key == self._drawn_key:
            return

        rub = rhi.nextResourceUpdateBatch()
        rub.updateDynamicBuffer(
            self._ubuf, 0, self._pack_uniforms(physical_width, physical_height)
        )

        cb.beginPass(
            render_target,
            QColor(0, 0, 0, 0),
            QRhiDepthStencilClearValue(1.0, 0),
            rub,
        )
        try:
            cb.setGraphicsPipeline(self._pipeline)
            cb.setViewport(QRhiViewport(0, 0, physical_width, physical_height))
            cb.setShaderResources()
            cb.setVertexInput(0, [(self._vbuf, 0)])
            cb.draw(6)
        finally:
            cb.endPass()
        self._drawn_key = key

    def _pack_uniforms(self, width: int, height: int) -> bytes:
        """按 std140 布局打包 uniform block（208 字节 / 52 floats）。"""
        values: list[float] = []
        # vec4 u_resolution_time
        values.extend((float(width), float(height), float(self._time), 0.0))
        # vec4 u_noise_offset (xy: noise, z: flow_phase, w: activity)
        values.extend(
            (
                float(self._noise_offset[0]),
                float(self._noise_offset[1]),
                float(self._flow_phase),
                float(self._activity),
            )
        )
        # vec4 u_overlay_color
        overlay = self._overlay_color
        values.extend(
            (overlay.redF(), overlay.greenF(), overlay.blueF(), overlay.alphaF())
        )
        # vec4 u_audio_metrics (bass, mid, treble, pulse)
        values.extend(
            (
                float(self._audio_metrics[0]),
                float(self._audio_metrics[1]),
                float(self._audio_metrics[2]),
                float(self._audio_metrics[3]),
            )
        )
        # vec4 u_palette[5]
        for color in self._palette[: self._PALETTE_SIZE]:
            values.extend((color.redF(), color.greenF(), color.blueF(), 0.0))
        # vec4 u_spectrum[4] (16 floats)
        for v in self._spectrum[: self._SPECTRUM_BINS]:
            values.append(float(v))
        return struct.pack(f"{len(values)}f", *values)

    def update_uniforms(
        self,
        *,
        time: float | None = None,
        noise_offset: tuple[float, float] | None = None,
        flow_phase: float | None = None,
        activity: float | None = None,
        overlay_color: QColor | None = None,
        audio_metrics: tuple[float, float, float, float] | None = None,
        palette: Sequence[QColor] | None = None,
        spectrum: Sequence[float] | None = None,
    ) -> None:
        """更新着色器 uniform 并请求重绘。"""
        if time is not None:
            self._time = float(time)
        if noise_offset is not None:
            self._noise_offset = (float(noise_offset[0]), float(noise_offset[1]))
        if flow_phase is not None:
            self._flow_phase = float(flow_phase)
        if activity is not None:
            self._activity = float(activity)
        if overlay_color is not None:
            self._overlay_color = QColor(overlay_color)
        if audio_metrics is not None and len(audio_metrics) >= 4:
            self._audio_metrics = (
                float(audio_metrics[0]),
                float(audio_metrics[1]),
                float(audio_metrics[2]),
                float(audio_metrics[3]),
            )
        if palette is not None:
            self._palette = self._normalize_palette(list(palette))
        if spectrum is not None:
            self._spectrum = self._normalize_spectrum(spectrum)

        self._uniform_version += 1
        self.update()

    def _normalize_palette(self, palette: list[QColor]) -> list[QColor]:
        normalized: list[QColor] = []
        last_valid = QColor(0, 0, 0, 255)
        for c in palette[: self._PALETTE_SIZE]:
            if isinstance(c, QColor) and c.isValid():
                last_valid = QColor(c)
                normalized.append(QColor(c))
            else:
                normalized.append(QColor(last_valid))
        while len(normalized) < self._PALETTE_SIZE:
            normalized.append(QColor(last_valid))
        return normalized

    def _normalize_spectrum(self, spectrum: Sequence[float]) -> list[float]:
        out = [max(0.0, min(1.2, float(v))) for v in spectrum[: self._SPECTRUM_BINS]]
        while len(out) < self._SPECTRUM_BINS:
            out.append(0.0)
        return out
