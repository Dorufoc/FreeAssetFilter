"""文件选择器委托与储存池卡片的共享视觉内核回归测试。"""

from __future__ import annotations

import time
from typing import Any, Dict, List

import pytest
from PySide6.QtCore import QEvent, QObject, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

import sopeek.ui.components.styled_info_card as info_module
import sopeek.ui.components.file_card_delegate as delegate_module
from sopeek.ui.components import file_card_core as core
from sopeek.ui.components.file_card_core import (
    PreviewEffectRenderer,
    build_preview_palette,
    clear_card_text_caches,
    layout_card_title,
    make_preview_gradient,
    make_preview_sheen,
)
from sopeek.ui.components.file_card_delegate import FileCardDelegate
from sopeek.ui.components.styled_info_card import StyledInfoCard


class _ProgressScheduler:
    """测试用帧调度器：只记录订阅，不自行启动定时器。"""

    def __init__(self) -> None:
        self.callbacks: Dict[str, Any] = {}
        self.unsubscribed: List[str] = []

    def subscribe(self, key: str, callback: Any, **_kwargs: Any) -> None:
        self.callbacks[key] = callback

    def unsubscribe(self, key: str) -> None:
        self.callbacks.pop(key, None)
        self.unsubscribed.append(key)


def test_palette_hue_only_and_achromatic_fallback() -> None:
    """强调色只贡献色相；低饱和主题全部走 S=0 冷灰，不出现红偏色。"""
    accent = QColor.fromHslF(0.55, 1.0, 0.30)
    accent_hue = accent.hslHueF()
    for dark in (False, True):
        palette = build_preview_palette(accent, dark)
        # 锁定的 (S, L, alpha)；浅色高能主色与冰白尖端也各自固定，不从
        # 主题色继承饱和度/明度，且都不等于强调色的原始配色。
        if dark:
            expected = {
                28: (0.40, 0.75),
                75: (0.72, 0.60),
                135: (0.78, 0.64),
                195: (0.65, 0.78),
            }
        else:
            expected = {
                65: (0.60, 0.48),
                135: (0.78, 0.52),
                200: (0.85, 0.45),
                250: (0.90, 0.38),
                255: (0.80, 0.78),
            }
        for pos, color in palette["edge_stops"]:
            if 0.0 < pos < 1.0:
                if color.red() == color.green() == color.blue() == 255:
                    # 仅暗色模式 0.93 处为纯净白核，不参与 HSL 饱和度约束；
                    # 浅色 0.94 冰白尖端仍须走锁定 HSL（不能直接取纯白）。
                    assert dark and pos == 0.93
                    continue
                saturation, lightness = expected[color.alpha()]
                assert color.hslSaturationF() == pytest.approx(saturation, abs=0.03)
                assert color.lightnessF() == pytest.approx(lightness, abs=0.03)
                expected_hue = accent_hue
                if pos == 0.38:
                    expected_hue = (accent_hue + (0.10 if dark else 0.13)) % 1.0
                elif pos == 0.65:
                    expected_hue = (accent_hue + 0.05) % 1.0
                assert color.hslHueF() == pytest.approx(expected_hue, abs=0.03)
        assert [pos for pos, _ in palette["edge_stops"]] == (
            [0.0, 0.15, 0.38, 0.64, 0.84, 0.93, 1.0]
            if dark
            else [0.0, 0.15, 0.38, 0.65, 0.85, 0.94, 1.0]
        )
        assert palette["edge_stops"][0][1].alpha() == (28 if dark else 65)
        assert palette["edge_stops"][1][1].alpha() == (28 if dark else 65)
        assert palette["edge_stops"][-1][1].alpha() == (28 if dark else 65)
        if dark:
            # 0.93 纯净白核心（245）。
            assert palette["edge_stops"][5][1].getRgb() == (255, 255, 255, 245)
        else:
            # 0.85 深色高能主色 & 0.94 冰白尖端（255 alpha，但不取原始强调色）。
            high_energy = palette["edge_stops"][4][1]
            assert high_energy.alpha() == 250
            assert high_energy.lightnessF() == pytest.approx(0.38, abs=0.03)
            tip = palette["edge_stops"][5][1]
            assert tip.alpha() == 255
            assert tip.lightnessF() == pytest.approx(0.78, abs=0.03)
            assert tip.hslSaturationF() == pytest.approx(0.80, abs=0.03)
        # 双环焦点：隔离白环宽度/不透明度随明暗锁定。
        assert palette["isolation_ring_width"] == 1.5
        assert palette["isolation_ring_color"].getRgb() == (
            255, 255, 255, (45 if dark else 235)
        )
        if not dark:
            bg = palette["preview_bg"]
            assert bg.alpha() == 255
            assert bg.hslSaturationF() == pytest.approx(0.35, abs=0.03)
            assert bg.lightnessF() == pytest.approx(0.96, abs=0.03)
        else:
            assert palette["preview_bg"] is None
        peak = palette["sheen_stops"][1][1]
        assert peak.alpha() == (32 if dark else 175)
        assert peak.red() == peak.green() == peak.blue() == 255

    grey = build_preview_palette(QColor(128, 128, 128), False)
    for _, color in grey["edge_stops"] + grey["sheen_stops"]:
        assert color.hslSaturationF() == pytest.approx(0.0, abs=0.001)
    assert grey["preview_bg"].hslSaturationF() == pytest.approx(0.0, abs=0.001)
    dark_grey = build_preview_palette(QColor("#808080"), True)
    for _, color in dark_grey["edge_stops"]:
        assert color.hslSaturationF() == pytest.approx(0.0, abs=0.001)


def test_preview_renderer_caches_geometry_and_skips_silent_sheen(
    qapp: Any,
) -> None:
    """重复绘制复用路径对象；静默期不构造扫光渐变，活跃期才调用。"""
    palette = build_preview_palette(QColor("#3A7BD5"), True)
    renderer = PreviewEffectRenderer(lambda: palette)
    renderer.set_motion(2.0)  # 5.5s 周期中 1.35s 之后 = 静默期
    assert renderer.sheen_active is False
    image = QImage(320, 180, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    calls = {"edge": 0, "sheen": 0}

    def edge_factory(rect: QRectF, angle: float, opacity: float) -> Any:
        calls["edge"] += 1
        return make_preview_gradient(rect, angle, opacity, palette)

    def sheen_factory(rect: QRectF, progress: float) -> Any:
        calls["sheen"] += 1
        return make_preview_sheen(rect, progress, palette)

    painter = QPainter(image)
    rect = QRectF(0.0, 0.0, 160.0, 90.0)
    # 路径在进入 paint 前（resizeEvent）即可预计算；paint 只是命中缓存。
    renderer.ensure_paths(160.0, 90.0, 12.0)
    renderer.paint(
        painter, rect, 12.0, 1.0,
        gradient_factory=edge_factory, sheen_factory=sheen_factory,
    )
    first_clip = renderer.clip_path
    first_outer = renderer.outer_ring_path
    first_inner = renderer.isolation_ring_path
    assert first_clip is not None and first_outer is not None and first_inner is not None
    # 外环 2.0px 锥形主环，内环 1.5px 隔离线；无任何旧的多层 halo。
    assert not hasattr(renderer, "halo_bands")
    assert not hasattr(renderer, "edge_path")
    outer_rect = first_outer.boundingRect()
    inner_rect = first_inner.boundingRect()
    assert outer_rect.x() == pytest.approx(1.0, abs=0.01)
    assert outer_rect.width() == pytest.approx(160.0 - 2.0, abs=0.02)
    assert inner_rect.x() == pytest.approx(2.0 + 0.75, abs=0.01)
    assert inner_rect.width() == pytest.approx(160.0 - 5.5, abs=0.02)
    renderer.paint(
        painter, rect, 12.0, 1.0,
        gradient_factory=edge_factory, sheen_factory=sheen_factory,
    )
    assert renderer.clip_path is first_clip
    assert renderer.outer_ring_path is first_outer
    assert renderer.isolation_ring_path is first_inner
    assert calls == {"edge": 2, "sheen": 0}

    renderer.set_motion(0.5)  # 扫光激活
    renderer.paint(
        painter, rect, 12.0, 1.0,
        gradient_factory=edge_factory, sheen_factory=sheen_factory,
    )
    assert calls == {"edge": 3, "sheen": 1}
    assert renderer.outer_ring_path is first_outer
    assert renderer.isolation_ring_path is first_inner
    # 尺寸/圆角变化时才换缓存键。
    renderer.paint(painter, QRectF(0.0, 0.0, 120.0, 80.0), 10.0, 1.0)
    assert renderer.clip_path is not first_clip
    assert renderer.outer_ring_path is not first_outer
    assert renderer.isolation_ring_path is not first_inner
    painter.end()


def test_preview_ring_width_follows_theme_and_rebuilds_paths(qapp: Any) -> None:
    """明暗共用 1.5px 隔离环缓存；环宽变化时必须同步重建，不沿用旧缩进。"""
    dark = build_preview_palette(QColor("#3A7BD5"), True)
    light = build_preview_palette(QColor("#3A7BD5"), False)
    active = {"palette": dark}
    renderer = PreviewEffectRenderer(lambda: active["palette"])
    renderer.ensure_paths(200.0, 120.0, 16.0)
    dark_inner = renderer.isolation_ring_path
    assert dark_inner is not None
    assert dark_inner.boundingRect().x() == pytest.approx(2.75, abs=0.01)
    renderer.ensure_paths(200.0, 120.0, 16.0)
    assert renderer.isolation_ring_path is dark_inner
    active["palette"] = light
    renderer.ensure_paths(200.0, 120.0, 16.0)
    # 浅色与暗色均为 1.5px 隔离环：宽度键未变，直接复用同一路径缓存。
    assert renderer.isolation_ring_path is dark_inner
    # 若未来某主题单独加宽隔离环，宽度键变化必须触发重建。
    wider_light = dict(light)
    wider_light["isolation_ring_width"] = 2.0
    active["palette"] = wider_light
    renderer.ensure_paths(200.0, 120.0, 16.0)
    wider_inner = renderer.isolation_ring_path
    assert wider_inner is not None and wider_inner is not dark_inner
    assert wider_inner.boundingRect().x() == pytest.approx(3.0, abs=0.01)
    assert wider_inner.boundingRect().width() == pytest.approx(
        200.0 - 6.0, abs=0.02
    )


def test_resize_event_precomputes_shared_paths_for_card_widget(
    qapp: Any,
) -> None:
    """储存池卡片在 resizeEvent 中预计算双环与裁剪，而非首帧 paint 临时创建。"""
    card = StyledInfoCard(title="resize.png")
    card.resize(263, 141)
    card.show()
    qapp.processEvents()
    effect = card._preview_effect
    clip = effect.clip_path
    outer = effect.outer_ring_path
    inner = effect.isolation_ring_path
    assert clip is not None and outer is not None and inner is not None
    assert clip.boundingRect().width() == pytest.approx(float(card.width()), abs=0.01)
    assert clip.boundingRect().height() == pytest.approx(float(card.height()), abs=0.01)
    assert outer.boundingRect().x() == pytest.approx(1.0, abs=0.01)
    # 未触发 paint 时对象已存在；随后同尺寸 ensure 必须命中同一批对象。
    card._precache_preview_paths()
    assert effect.clip_path is clip
    assert effect.outer_ring_path is outer
    assert effect.isolation_ring_path is inner
    card.resize(300, 160)
    qapp.processEvents()
    assert effect.clip_path is not clip
    assert effect.clip_path.boundingRect().width() == pytest.approx(300.0, abs=0.01)
    card.close()
    card.deleteLater()
    qapp.processEvents()


def test_delegate_precomputes_paths_on_view_binding_and_resize(
    qapp: Any,
) -> None:
    """委托在绑定视图与 view/viewport resize 时即预热共享路径，设置变更同步更新。"""
    from PySide6.QtWidgets import QListView
    from PySide6.QtGui import QStandardItem, QStandardItemModel

    view = QListView()
    model = QStandardItemModel(view)
    model.appendRow(QStandardItem("resize.png"))
    view.setModel(model)
    delegate = FileCardDelegate()
    try:
        delegate.set_view(view)
        clip = delegate._preview_clip_path
        outer = delegate._preview_edge_path
        inner = delegate._preview_isolation_ring_path
        assert clip is not None and outer is not None and inner is not None
        expected_w, expected_h = delegate._calc_card_size(
            delegate_module.CARD_CONFIG, delegate._card_scale
        )
        assert clip.boundingRect().width() == pytest.approx(float(expected_w), abs=0.01)
        assert clip.boundingRect().height() == pytest.approx(float(expected_h), abs=0.01)
        view.resize(640, 400)
        qapp.processEvents()
        assert delegate._preview_clip_path is clip
        delegate.set_list_mode()
        list_clip = delegate._preview_clip_path
        assert list_clip is not None and list_clip is not clip
        delegate.set_card_scale(1.25)
        assert delegate._preview_clip_path is not None
        assert delegate._preview_clip_path is not list_clip
        # 配色信号到达但隔离宽度未变化时复用同一内环路径。
        old_inner = delegate._preview_isolation_ring_path
        delegate._on_preview_colors_changed()
        assert delegate._preview_isolation_ring_path is old_inner
    finally:
        delegate.set_view(None)
        view.close()
        view.deleteLater()
        delegate.deleteLater()
        qapp.processEvents()


def test_delegate_and_info_card_build_identical_preview_layers(qapp: Any) -> None:
    """同源委托与池卡拿到同一色板渲染出的渐变和文字算法。"""
    rect = QRectF(0.0, 0.0, 280.0, 120.0)
    delegate_gradient = FileCardDelegate._make_preview_gradient(rect, 30.0, 0.8)
    from sopeek.ui.components.file_card_delegate import _get_preview_palette

    expected_gradient = make_preview_gradient(
        rect, 30.0, 0.8, _get_preview_palette()
    )
    assert [c.alpha() for _, c in delegate_gradient.stops()] == [
        c.alpha() for _, c in expected_gradient.stops()
    ]
    delegate_sheen = FileCardDelegate._make_preview_sheen(rect, 0.4)
    expected_sheen = make_preview_sheen(rect, 0.4, _get_preview_palette())
    assert [c.alpha() for _, c in delegate_sheen.stops()] == [
        c.alpha() for _, c in expected_sheen.stops()
    ]
    info_card = StyledInfoCard(title="x")
    assert isinstance(delegate_sheen, type(info_card._preview_effect.make_sheen(rect, 0.4)))
    assert isinstance(info_card._preview_effect, PreviewEffectRenderer)
    # 标题算法与字体缓存为共享单一实现。
    shared = layout_card_title("一个比较长的文件名用于断行.png", 120, 9, 400)
    assert len(delegate_gradient.stops()) == 7
    assert len(shared) == 4
    clear_card_text_caches()
    info_card.deleteLater()


def test_info_card_preview_clock_lifecycle_visibility_and_minimize(
    qapp: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """隐藏不启动；显示才订阅；隐藏/最小化立即停表；退出淡出后停表。"""
    scheduler = _ProgressScheduler()
    monkeypatch.setattr(info_module, "frame_scheduler", lambda: scheduler)
    window = QWidget()
    window.resize(360, 240)
    card = StyledInfoCard(title="alpha.png")
    card._file_path = "alpha.png"
    card.setParent(window)
    card.setGeometry(10, 10, 300, 110)
    key = f"info_card.preview:{id(card)}"

    card.set_previewing(True)
    assert scheduler.callbacks == {}
    assert card._preview_anim_active is False

    window.show()
    QTest.qWait(380)
    qapp.processEvents()
    assert key in scheduler.callbacks
    assert card._preview_opacity == pytest.approx(1.0, abs=0.02)
    callback = scheduler.callbacks[key]
    start = card._preview_clock_origin
    time.sleep(0.03)
    callback()
    assert card._preview_angle == pytest.approx(
        ((time.perf_counter() - start) * 72.0) % 360.0, abs=3.0
    )

    # 退出预览：淡出期间仍订阅，300ms 左右完成后 unsubscribe。
    card.set_previewing(False)
    assert key in scheduler.callbacks
    QTest.qWait(390)
    qapp.processEvents()
    assert key not in scheduler.callbacks
    assert card._preview_anim_active is False
    assert card._preview_opacity == 0.0
    assert card._preview_angle == 0.0

    # 重新进入并最小化：立即停止，淡出计时器/帧订阅都不允许残留。
    card.set_previewing(True)
    QTest.qWait(380)
    qapp.processEvents()
    assert key in scheduler.callbacks
    window.showMinimized()
    QTest.qWait(40)
    qapp.processEvents()
    assert card._preview_anim_active is False
    assert card._preview_opacity == 0.0
    assert key not in scheduler.callbacks
    window.showNormal()
    QTest.qWait(380)
    qapp.processEvents()
    assert key in scheduler.callbacks

    # 卡片隐藏：立即停表且保留预览标记，重新显示后淡入恢复。
    card.hide()
    qapp.processEvents()
    assert card._preview_anim_active is False
    assert key not in scheduler.callbacks
    card.show()
    QTest.qWait(380)
    qapp.processEvents()
    assert key in scheduler.callbacks
    window.close()
    card.deleteLater()
    window.deleteLater()
    qapp.processEvents()


def test_preview_ring_and_overlay_slide_do_not_relayout_card(
    qapp: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """隔离白环/流光与 hover 滑入是纯绘制叠加：不移动内容、不逐帧重排。"""
    requests: List[Any] = []

    class _LayoutProbe(QObject):
        def eventFilter(self, watched: Any, event: Any) -> bool:
            if event.type() == QEvent.LayoutRequest:
                requests.append(watched)
            return False

    window = QWidget()
    window.resize(420, 220)
    card = StyledInfoCard(title="alpha.png", overlay_enabled=True)
    card._file_path = "alpha.png"
    card.setParent(window)
    card.setGeometry(20, 20, 320, 110)
    card.add_action("重命名", "", callback=lambda: None)
    window.show()
    QTest.qWait(30)
    qapp.processEvents()

    overlay = card._overlay_widget
    assert overlay is not None
    buttons = list(card._overlay_buttons)
    assert buttons
    # 模拟 hover 已展开动作层；首次显示产生的布局不属于动画期间的重复重排。
    card.overlay_opacity = 1.0
    QTest.qWait(30)
    qapp.processEvents()
    card_rect = card.geometry()
    overlay_rect = overlay.geometry()
    button_rects = [button.geometry() for button in buttons]
    effect = card._preview_effect

    probe = _LayoutProbe()
    watched_widgets = [window, card, overlay, *buttons]
    for widget in watched_widgets:
        widget.installEventFilter(probe)
    try:
        # 进入/退出预览：环是 paint 阶段叠加，控件几何和双环路径对象不变。
        card.set_previewing(True)
        QTest.qWait(360)
        qapp.processEvents()
        assert card._preview_opacity == pytest.approx(1.0, abs=0.02)
        assert card.geometry() == card_rect
        assert overlay.geometry() == overlay_rect
        assert [button.geometry() for button in buttons] == button_rects
        assert effect.isolation_ring_path is card._preview_effect.isolation_ring_path
        assert requests == []
        card.set_previewing(False)
        QTest.qWait(360)
        qapp.processEvents()
        assert requests == []

        # 覆盖层显示后的滑入动画：只推进自绘进度，不得再调用几何同步/布局。
        geometry_sync_calls = {"count": 0}
        original_sync = card._update_overlay_geometry

        def _count_geometry_sync() -> None:
            geometry_sync_calls["count"] += 1
            original_sync()

        monkeypatch.setattr(card, "_update_overlay_geometry", _count_geometry_sync)
        requests.clear()
        for step in range(1, 21):
            card.overlay_slide = step / 20.0
            qapp.processEvents()
        assert geometry_sync_calls["count"] == 0
        assert requests == []
        assert overlay.geometry() == overlay_rect
        assert [button.geometry() for button in buttons] == button_rects
        assert overlay._overlay_slide == pytest.approx(1.0, abs=0.001)
        assert card._preview_effect is effect
    finally:
        for widget in watched_widgets:
            widget.removeEventFilter(probe)
        window.close()
        card.deleteLater()
        window.deleteLater()
        qapp.processEvents()
