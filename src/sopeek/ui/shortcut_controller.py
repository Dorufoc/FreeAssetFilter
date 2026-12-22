"""新的全局快捷键控制器：上下文派发、工作区 Tab 闭环与输入态保护。"""

from __future__ import annotations

import os
from typing import Iterable, Optional

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QTimer, Qt
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractScrollArea,
    QApplication,
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)

from sopeek.core.shortcuts.keymap import Keymap, ResolvedAction, parse_binding

_TEXT_INPUT_TYPES = (QLineEdit, QTextEdit, QPlainTextEdit)
_PASSTHROUGH_EDIT_KEYS = {
    Qt.Key.Key_C,
    Qt.Key.Key_V,
    Qt.Key.Key_X,
    Qt.Key.Key_A,
    Qt.Key.Key_Z,
    Qt.Key.Key_Y,
    Qt.Key.Key_Backspace,
    Qt.Key.Key_Delete,
    Qt.Key.Key_Left,
    Qt.Key.Key_Right,
    Qt.Key.Key_Home,
    Qt.Key.Key_End,
}
_ARROW_KEYS = {
    Qt.Key.Key_Up: "↑",
    Qt.Key.Key_Down: "↓",
    Qt.Key.Key_Left: "←",
    Qt.Key.Key_Right: "→",
}
_MEDIA_SPEEDS = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 3.0)


def _is_text_input(widget: Optional[QWidget]) -> bool:
    """判断控件是否为可编辑文本输入框。

    只读的 ``QTextEdit`` / ``QPlainTextEdit`` 是代码、文本等预览的内容区，
    不是输入态；否则焦点进入预览内容后，全局预览快捷键会被整体挂起。
    """
    if not isinstance(widget, _TEXT_INPUT_TYPES):
        return False
    try:
        return not widget.isReadOnly()
    except (AttributeError, RuntimeError):
        return False


def _event_chord(event) -> tuple[tuple[str, ...], str] | None:
    """把 Qt 按键事件转换为 (修饰键, 键名) 表示。"""
    key = event.key()
    mods: list[str] = []
    qt_mods = event.modifiers()
    if qt_mods & Qt.KeyboardModifier.ControlModifier:
        mods.append("Ctrl")
    if qt_mods & Qt.KeyboardModifier.AltModifier:
        mods.append("Alt")
    if qt_mods & Qt.KeyboardModifier.ShiftModifier:
        mods.append("Shift")
    if qt_mods & Qt.KeyboardModifier.MetaModifier:
        mods.append("Meta")

    if key in _ARROW_KEYS:
        return tuple(mods), _ARROW_KEYS[key]
    special = {
        Qt.Key.Key_Escape: "Esc",
        Qt.Key.Key_Tab: "Tab",
        Qt.Key.Key_Backtab: "Tab",
        Qt.Key.Key_Return: "Enter",
        Qt.Key.Key_Enter: "Enter",
        Qt.Key.Key_Space: "Space",
        Qt.Key.Key_Backspace: "Backspace",
        Qt.Key.Key_Delete: "Delete",
        Qt.Key.Key_Home: "Home",
        Qt.Key.Key_End: "End",
        Qt.Key.Key_PageUp: "PageUp",
        Qt.Key.Key_PageDown: "PageDown",
        Qt.Key.Key_Equal: "=",
        Qt.Key.Key_Plus: "+",
        Qt.Key.Key_Minus: "-",
        Qt.Key.Key_Comma: ",",
        Qt.Key.Key_Period: ".",
        Qt.Key.Key_BracketLeft: "[",
        Qt.Key.Key_BracketRight: "]",
    }
    if key in special:
        name = special[key]
        # Shift+= / 小键盘 + 统一按“=”处理，保证免 Shift 也可加入储存池。
        if name in ("+", "="):
            name = "="
            mods = [mod for mod in mods if mod != "Shift"]
        return tuple(mods), name
    if Qt.Key.Key_F1 <= key <= Qt.Key.Key_F12:
        return tuple(mods), f"F{key - Qt.Key.Key_F1 + 1}"
    if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
        return tuple(mods), chr(key).upper()
    if Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
        return tuple(mods), chr(key)
    return None


class ShortcutController(QObject):
    """新的快捷键事件过滤器，覆盖主窗口及其弹出层。"""

    NAV_DEBOUNCE_MS = 130

    def __init__(self, host: QWidget, overrides: Optional[dict] = None) -> None:
        super().__init__(host)
        self._host = host
        self._keymap = Keymap(overrides or {})
        self._installed = False
        self._zone = "selector"
        self._nav_timer = QTimer(self)
        self._nav_timer.setSingleShot(True)
        self._nav_timer.setInterval(self.NAV_DEBOUNCE_MS)
        self._nav_timer.timeout.connect(self._flush_selector_nav)
        self._pending_selector_key: Optional[int] = None
        self._selector_columns = 1

    # ── 生命周期 ─────────────────────────────────────────────────────
    @property
    def keymap(self) -> Keymap:
        """当前生效键位表。"""
        return self._keymap

    def reload(self, overrides: Optional[dict]) -> None:
        """应用新的用户键位覆盖。"""
        self._keymap = Keymap(overrides or {})

    def install(self) -> None:
        """幂等安装到 QApplication。"""
        if self._installed:
            return
        app = QApplication.instance()
        if app is None:
            return
        app.installEventFilter(self)
        self._installed = True

    def uninstall(self) -> None:
        """幂等卸载。"""
        if not self._installed:
            return
        app = QApplication.instance()
        if app is not None:
            try:
                app.removeEventFilter(self)
            except RuntimeError:
                pass
        self._installed = False

    # ── 事件入口 ─────────────────────────────────────────────────────
    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        """拦截主窗口内的快捷键事件并分派。"""
        etype = event.type()
        if etype == QEvent.Type.MouseButtonPress:
            if isinstance(watched, QWidget):
                if self._event_in_host(watched):
                    pool = self._pool()
                    clear_focus_visual = getattr(
                        pool, "clear_keyboard_focus_visual", None
                    )
                    if callable(clear_focus_visual):
                        clear_focus_visual()
                zone = self._zone_of(watched)
                if zone:
                    self._zone = zone
            return False
        if etype != QEvent.Type.KeyPress:
            return False
        widget = watched if isinstance(watched, QWidget) else None
        if widget is None or not self._event_in_host(widget):
            return False

        focus = QApplication.focusWidget() or widget
        if focus is not None and not self._event_in_host(focus):
            focus = widget
        if self._is_modal_popup_open(focus):
            return False

        key = event.key()
        popup = QApplication.activePopupWidget()
        if popup is not None:
            if key == Qt.Key.Key_Escape:
                popup.close()
                return True
            return False

        selector = getattr(self._host, "_file_selector", None)
        path_input = getattr(selector, "_path_input", None)
        if (
            focus is path_input
            and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and not event.modifiers()
        ):
            selector._navigate_to_input_path()
            selector.focus_file_list()
            return True

        if key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            modifiers = event.modifiers()
            if not (modifiers & ~Qt.KeyboardModifier.ShiftModifier):
                backward = key == Qt.Key.Key_Backtab or bool(
                    modifiers & Qt.KeyboardModifier.ShiftModifier
                )
                return self._cycle_zone_focus(backward=backward)
            return False

        chord = _event_chord(event)
        if chord is None:
            return False
        mods, key_name = chord
        modifiers = set(mods)
        ctrl_like = bool({"Ctrl", "Alt", "Meta"} & modifiers)
        shift_only = bool(modifiers) and modifiers <= {"Shift"}

        # 输入态总闸：单键、方向键、Space、Backspace、Delete、Enter 与
        # Ctrl+←/→ 交给输入控件自身；保留文本编辑快捷键。
        if _is_text_input(focus):
            if key == Qt.Key.Key_Escape:
                return self._handle_escape(focus)
            if key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                return False
            if not ctrl_like:
                return False
            if key == Qt.Key.Key_Space:
                return False
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                return False
            if key in _PASSTHROUGH_EDIT_KEYS and not (modifiers - {"Ctrl"}):
                return False
            if key == Qt.Key.Key_Delete and "Shift" in modifiers:
                return False
            shift_only = False

        # 预览控制键在文本输入框获焦时整体挂起；输入框自身优先处理编辑按键。
        preview_suspended = _is_text_input(focus)

        # 按钮：Enter 触发点击；Space 不透传给按钮（交给媒体预览或吞掉）。
        if isinstance(focus, QAbstractButton) and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not modifiers and focus.isEnabled():
                focus.click()
                return True

        # 文件信息画布中的折叠胶囊、详情链接等自绘条目没有真实控件，
        # Enter 需要按当前条目直接激活；属性文本行仍交给 info.copy 复制。
        if (
            key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and not modifiers
            and self._activate_info_item()
        ):
            return True

        if key == Qt.Key.Key_Space and isinstance(focus, QAbstractButton):
            for action in self._find_actions(modifiers, key_name):
                if action.spec.action_id == "preview.play":
                    if self._can_media_play() and self._execute(action):
                        return True
            return True

        actions = self._find_actions(modifiers, key_name)
        if not actions:
            return False
        for action in actions:
            if preview_suspended and action.spec.group == "preview":
                continue
            if event.isAutoRepeat() and action.spec.action_id not in {
                "card.up", "card.down", "card.left", "card.right",
                "preview.volume_up", "preview.volume_down",
                "preview.zoom_in", "preview.zoom_out",
                "preview.seek_back", "preview.seek_forward",
                "preview.scroll_up", "preview.scroll_down",
                "preview.scroll_left", "preview.scroll_right",
            }:
                continue
            if self._execute(action):
                return True
        return False

    # ── 路由与上下文 ─────────────────────────────────────────────────
    def _find_actions(self, mods: Iterable[str], key: str) -> list[ResolvedAction]:
        """返回同一按键在当前键位表中匹配的全部动作。

        方向键与 Enter 在不同工作区有不同含义，因此不能只取第一条；由
        后续能力检测选择当前上下文中真正可执行的那一项。
        """
        return [action for action in self._keymap.actions if action.matches(mods, key)]

    def _find_action(self, mods: Iterable[str], key: str) -> Optional[ResolvedAction]:
        actions = self._find_actions(mods, key)
        return actions[0] if actions else None

    def _event_in_host(self, widget: QWidget) -> bool:
        try:
            if widget.window() is self._host:
                return True
            popup = QApplication.activePopupWidget()
            return popup is not None and (widget is popup or popup.isAncestorOf(widget))
        except RuntimeError:
            return False

    def _is_modal_popup_open(self, focus: Optional[QWidget]) -> bool:
        try:
            modal = QApplication.activeModalWidget()
        except RuntimeError:
            modal = None
        if modal is None:
            return False
        return modal is not self._host and modal.isVisible()

    def _zone_of(self, widget: Optional[QWidget]) -> Optional[str]:
        if widget is None:
            return None
        layout = getattr(self._host, "_main_layout", None)
        zones = getattr(layout, "zones", None)
        if not isinstance(zones, dict):
            return None
        for name, container in zones.items():
            try:
                if container is widget or container.isAncestorOf(widget):
                    return name
            except RuntimeError:
                continue
        return None

    def _focus_zone(self) -> Optional[str]:
        focus = QApplication.focusWidget()
        zone = self._zone_of(focus)
        if zone:
            return zone
        return self._zone

    def _focus_in(self, zone: str) -> bool:
        return self._zone_of(QApplication.focusWidget()) == zone

    def _pool_card_widgets(self) -> tuple[QWidget, ...]:
        """返回储存池当前的卡片控件，供 Tab 列表停靠点识别。"""
        pool = getattr(self._host, "_file_pool", None)
        if pool is None:
            return ()
        cards = getattr(pool, "_card_widgets", None) or {}
        try:
            return tuple(widget for widget in cards.values() if isinstance(widget, QWidget))
        except RuntimeError:
            return ()

    def _pool_list_stop(self) -> Optional[QWidget]:
        """储存池卡片列表对应的单一 Tab 停靠点（滚动视口）。"""
        pool = getattr(self._host, "_file_pool", None)
        if pool is None:
            return None
        scroll = getattr(pool, "_scroll_area", None)
        return scroll if isinstance(scroll, QWidget) else None

    def _is_pool_list_stop(self, stop: QWidget) -> bool:
        scroll = self._pool_list_stop()
        return scroll is not None and stop is scroll and bool(self._pool_card_widgets())

    def _tab_stop_for_focus(
        self, stops: list[QWidget], focus: Optional[QWidget]
    ) -> Optional[QWidget]:
        """把当前焦点映射为所属的 Tab 停靠点。

        储存池卡片是列表条目，不是独立停靠点；焦点落在卡片或其内部
        非停靠控件时，映射回卡片列表的滚动视口停靠点。
        """
        if focus is None:
            return None
        try:
            if focus in stops:
                return focus
        except RuntimeError:
            pass
        in_card = False
        for card in self._pool_card_widgets():
            try:
                if focus is card or card.isAncestorOf(focus):
                    in_card = True
                    break
            except RuntimeError:
                continue
        if not in_card:
            return None
        scroll = self._pool_list_stop()
        if scroll is None:
            return None
        try:
            return scroll if scroll in stops else None
        except RuntimeError:
            return None

    # ── Tab 闭环 ─────────────────────────────────────────────────────
    def _tab_stops(self, container: QWidget) -> list[QWidget]:
        stops: list[QWidget] = []
        if container is None:
            return stops
        try:
            candidates = container.findChildren(QWidget)
        except RuntimeError:
            return stops
        # 储存池卡片按列表条目处理：Tab 只停留在“卡片列表”这一个
        # 停靠点上，由方向键在卡片之间移动。否则每张卡片都会成为
        # 隐藏焦点，滚动到视口外的卡片甚至可能以坐标混入底栏按钮行。
        card_ids = {id(card) for card in self._pool_card_widgets()}
        for widget in candidates:
            try:
                if not widget.isVisible() or not widget.isEnabled():
                    continue
                if id(widget) in card_ids:
                    continue
                # 工作区内的按钮即使声明为 NoFocus（如 StyledButton 默认值），
                # 也属于可通过 Tab 遍历并触发点击的交互控件；控制器会用
                # setFocus() 赋予焦点，按钮自身负责绘制焦点指示描边。
                policy = widget.focusPolicy()
                interactive = bool(
                    policy & (Qt.FocusPolicy.TabFocus | Qt.FocusPolicy.ClickFocus)
                ) or isinstance(widget, QAbstractButton)
                if not interactive:
                    continue
                if widget.window() is not self._host and widget.window() is not container.window():
                    continue
                if widget.focusProxy() is not None:
                    continue
                if widget.width() <= 0 or widget.height() <= 0:
                    continue
            except RuntimeError:
                continue
            stops.append(widget)
        # 按"视觉行"排序：同一行内控件高度可能不同，垂直居中后左上角
        # y 并不相同，不能直接按 topLeft 排序，否则矮控件会被错误提前。
        # 先按垂直中心分行，再在行内从左到右排列。
        entries: list[tuple[float, float, QWidget]] = []
        for widget in stops:
            try:
                center = widget.mapToGlobal(widget.rect().center())
            except RuntimeError:
                continue
            entries.append((float(center.y()), float(center.x()), widget))
        entries.sort(key=lambda item: (item[0], item[1]))
        ordered: list[QWidget] = []
        row_center: float | None = None
        row: list[tuple[float, QWidget]] = []
        for cy, cx, widget in entries:
            if row_center is None or abs(cy - row_center) <= 8.0:
                if row_center is None:
                    row_center = cy
                row.append((cx, widget))
                continue
            row.sort(key=lambda item: item[0])
            ordered.extend(item[1] for item in row)
            row_center = cy
            row = [(cx, widget)]
        if row:
            row.sort(key=lambda item: item[0])
            ordered.extend(item[1] for item in row)
        return ordered

    def _active_container(self) -> QWidget:
        layout = getattr(self._host, "_main_layout", None)
        zones = getattr(layout, "zones", {})
        zone = self._focus_zone() or "selector"
        return zones.get(zone) or self._host

    def _cycle_zone_focus(self, backward: bool) -> bool:
        # 文件信息看板按“行”接力焦点：属性行、折叠胶囊、详情链接与哈希
        # 按钮由画布统一管理。若走通用停靠点，滚动区会成为一个无视觉反馈
        # 的空停靠点，属性行永远无法通过 Tab 获得焦点。
        if self._focus_zone() == "info":
            info = getattr(self._host, "_info_panel", None)
            if info is not None and getattr(info, "has_file", lambda: False)():
                canvas = getattr(info, "_canvas", None)
                if canvas is not None and canvas.move_focus(
                    -1 if backward else 1, ensure_focus=True
                ):
                    return True
        container = self._active_container()
        stops = self._tab_stops(container)
        if not stops:
            return True
        focus = QApplication.focusWidget()
        stop = self._tab_stop_for_focus(stops, focus)
        index: Optional[int] = None
        if stop is not None:
            try:
                index = stops.index(stop)
            except ValueError:
                index = None
        if index is None:
            # 焦点所属控件可能不是 Tab 停靠点（例如预览器根容器、带
            # viewport 代理的内容查看器）。此时它仍属于当前工作区，Tab
            # 必须前进到该区的首个/末个停靠点；若再次把焦点拉回核心
            # 内容，就会形成“始终停在预览内容、永远到不了顶栏按钮”的
            # 死循环。只有焦点确实在工作区之外时，向前 Tab 才先落焦
            # 核心内容。
            focus_in_zone = self._zone_of(focus) is not None
            index = len(stops) - 1 if backward else 0
            if (
                not focus_in_zone
                and not backward
                and self._focus_zone() in ("selector", "pool", "info", "preview")
            ):
                core = self._focus_zone_core()
                if core:
                    return True
            target = stops[index]
            target.setFocus(Qt.FocusReason.TabFocusReason)
            return True
        target = stops[(index + (-1 if backward else 1)) % len(stops)]
        if self._is_pool_list_stop(target):
            pool = getattr(self._host, "_file_pool", None)
            if pool is not None and self._focus_pool_card(pool):
                return True
        target.setFocus(Qt.FocusReason.TabFocusReason)
        return True

    # ── 动作分派 ─────────────────────────────────────────────────────
    def _execute(self, action: ResolvedAction) -> bool:
        action_id = action.spec.action_id
        handler = getattr(self, "_do_" + action_id.replace(".", "_"), None)
        if handler is not None:
            return bool(handler())
        return self._dispatch_cards(action_id)

    def _focus_zone_core(self) -> bool:
        zone = self._focus_zone() or "selector"
        if zone == "selector":
            selector = getattr(self._host, "_file_selector", None)
            if selector is None:
                return False
            selector.focus_file_list()
            return True
        if zone == "preview":
            previewer = getattr(self._host, "_previewer", None)
            return bool(previewer is not None and previewer.focus_active_previewer())
        if zone == "pool":
            pool = getattr(self._host, "_file_pool", None)
            return bool(pool is not None and self._focus_pool_card(pool))
        if zone == "info":
            info = getattr(self._host, "_info_panel", None)
            return bool(info is not None and info.focus_canvas())
        return False

    # 全局焦点
    def _flash_zone(self, zone_name: str) -> None:
        """通知主窗口闪烁指定工作区的强调色焦点描边。"""
        flash = getattr(self._host, "_flash_zone_focus", None)
        if not callable(flash):
            return
        try:
            flash(zone_name)
        except RuntimeError:
            pass

    def _do_focus_selector(self) -> bool:
        selector = getattr(self._host, "_file_selector", None)
        if selector is None:
            return False
        self._zone = "selector"
        focus = QApplication.focusWidget()
        file_list = getattr(selector, "_file_list", None)
        if file_list is not None and focus is file_list:
            self._flash_zone("selector")
            return True
        selector.focus_file_list()
        self._flash_zone("selector")
        return True

    def _do_focus_preview(self) -> bool:
        previewer = getattr(self._host, "_previewer", None)
        if previewer is None:
            return False
        self._zone = "preview"
        focused = bool(previewer.focus_active_previewer())
        if focused:
            self._flash_zone("preview")
        return focused

    def _do_focus_pool(self) -> bool:
        pool = getattr(self._host, "_file_pool", None)
        if pool is None:
            return False
        self._zone = "pool"
        focus = QApplication.focusWidget()
        current = getattr(pool, "_card_widgets", {}).get(getattr(pool, "_cursor_path", ""))
        if current is not None and focus is not None:
            try:
                if focus is current or current.isAncestorOf(focus):
                    # 若卡片此前通过鼠标点击获焦，焦点描边处于隐藏态；
                    # 键盘快捷键显式切回储存池时必须重新显示焦点描边。
                    set_kf = getattr(current, "set_keyboard_focused", None)
                    if callable(set_kf):
                        set_kf(True)
                    self._flash_zone("pool")
                    return True
            except RuntimeError:
                pass
        focused = self._focus_pool_card(pool)
        if focused:
            self._flash_zone("pool")
        return focused

    def _focus_pool_card(self, pool) -> bool:
        """聚焦储存池当前光标卡片；没有光标时退回第一张卡片。"""
        cards = getattr(pool, "_card_widgets", {}) or {}
        path = getattr(pool, "_cursor_path", "")
        current = cards.get(path)
        if current is not None:
            try:
                set_cursor = getattr(pool, "_set_cursor", None)
                if callable(set_cursor):
                    # 同步键盘光标描边；仅 setFocus 不会让卡片显示焦点。
                    set_cursor(path)
                else:
                    current.setFocus(Qt.FocusReason.ShortcutFocusReason)
                return True
            except RuntimeError:
                pass
        return bool(pool.focus_first_card())

    def _do_focus_info(self) -> bool:
        info = getattr(self._host, "_info_panel", None)
        if info is None:
            return False
        self._zone = "info"
        focus = QApplication.focusWidget()
        if self._zone_of(focus) == "info" and focus is getattr(info, "_canvas", None):
            self._flash_zone("info")
            return True
        focused = bool(info.focus_canvas())
        if focused:
            self._flash_zone("info")
        return focused

    def _do_focus_next(self) -> bool:
        return self._cycle_zone_focus(False)

    def _do_focus_prev(self) -> bool:
        return self._cycle_zone_focus(True)

    def _do_focus_activate_button(self) -> bool:
        """按钮 Enter 激活由事件入口直接完成，此处仅作为展示用动作占位。"""
        return False

    def _do_global_escape(self) -> bool:
        focus = QApplication.focusWidget()
        return self._handle_escape(focus)

    def _do_global_settings(self) -> bool:
        method = getattr(self._host, "_shortcut_open_settings", None)
        if callable(method):
            method()
            return True
        return False

    def _do_global_theme(self) -> bool:
        method = getattr(self._host, "_on_theme_toggle", None)
        if callable(method):
            method()
            return True
        return False

    # 文件卡片
    def _dispatch_cards(self, action_id: str) -> bool:
        zone = self._zone_of(QApplication.focusWidget()) or self._focus_zone()
        if zone == "selector":
            return self._selector_card(action_id)
        if zone == "pool":
            return self._pool_card(action_id)
        return False

    def _selector(self):
        return getattr(self._host, "_file_selector", None)

    def _selector_card(self, action_id: str) -> bool:
        selector = self._selector()
        if selector is None:
            return False
        if action_id.startswith("card."):
            return self._handle_selector_card(selector, action_id)
        return False

    def _handle_selector_card(self, selector, action_id: str) -> bool:
        key_map = {
            "card.up": Qt.Key.Key_Up,
            "card.down": Qt.Key.Key_Down,
            "card.left": Qt.Key.Key_Left,
            "card.right": Qt.Key.Key_Right,
        }
        if action_id in key_map:
            key = key_map[action_id]
            if getattr(selector, "_view_mode", "") == "list":
                if action_id == "card.left":
                    selector._go_back()
                    return True
                if action_id == "card.right":
                    current = getattr(selector, "_nav_cursor_path", "") or getattr(selector, "_previewing_file_path", "")
                    row = selector._file_model.get_row(current) if current else -1
                    if row >= 0 and selector._row_is_dir(row):
                        selector._navigate_to(current)
                        return True
            if selector.handle_nav_key_press(key):
                self._pending_selector_key = int(key)
                self._nav_timer.start()
                return True
            return False
        if action_id in ("card.home", "card.end", "card.page_up", "card.page_down"):
            return self._selector_jump(selector, action_id)
        if action_id == "card.enter":
            return self._selector_enter(selector)
        if action_id == "card.add":
            return self._selector_pool_op(selector, add=True)
        if action_id == "card.rename":
            # 文件选择器内 F2 无操作，也不得冒泡成其它控件的重命名行为。
            return True
        if action_id == "card.delete":
            # 选择器内 Delete 不执行任何操作，但也不得冒泡成窗口默认行为。
            return True
        if action_id == "card.remove":
            return self._selector_pool_op(selector, add=False)
        return False

    def _selector_enter(self, selector) -> bool:
        """选择器 Enter：目录进入；文件切换预览（不移动焦点）。"""
        path = getattr(selector, "_previewing_file_path", "") or getattr(selector, "_nav_cursor_path", "")
        if not path:
            return True
        try:
            row = selector._file_model.get_row(path)
        except (AttributeError, RuntimeError):
            return True
        if row >= 0 and selector._row_is_dir(row):
            selector._navigate_to(path)
            return True
        info = selector._build_file_info_for_path(path)
        current_getter = getattr(self._host, "_current_preview_path", None)
        current = current_getter() if callable(current_getter) else ""
        if current and current == path:
            host_cancel = getattr(self._host, "_on_preview_cancelled", None)
            if callable(host_cancel):
                host_cancel()
                return True
        if info is not None:
            selector.file_selected.emit(info)
        return True

    def _selector_jump(self, selector, action_id: str) -> bool:
        try:
            model = selector._file_model
            total = model.rowCount()
        except (AttributeError, RuntimeError):
            return False
        if total <= 0:
            return False
        current = getattr(selector, "_nav_cursor_row", -1)
        if current < 0:
            current = getattr(selector, "_resolve_anchor_row", lambda: -1)()
        if action_id == "card.home":
            target = 0
        elif action_id == "card.end":
            target = total - 1
        else:
            step = self._selector_page_step(selector)
            if current < 0:
                target = 0
            elif action_id == "card.page_up":
                target = max(0, current - step)
            else:
                target = min(total - 1, current + step)
        path = selector._row_path(target)
        if not path:
            return False
        selector._nav_cursor_row = target
        selector._nav_cursor_path = path
        selector._nav_active = True
        selector._nav_last_key = Qt.Key.Key_Home
        if hasattr(selector, "set_previewing_file"):
            selector.set_previewing_file(path)
        if hasattr(selector, "_scroll_to_file"):
            selector._scroll_to_file(path)
        self._pending_selector_key = int(Qt.Key.Key_Home)
        self._nav_timer.start()
        return True

    def _selector_page_step(self, selector) -> int:
        """取选择器当前一屏可完整/部分看到的条目数，失败时退回 8。"""
        view = getattr(selector, "_file_list", None)
        model = getattr(selector, "_file_model", None)
        if view is None or model is None:
            return 8
        viewport = getattr(view, "viewport", None)
        visual_rect = getattr(view, "visualRect", None)
        if not callable(viewport) or not callable(visual_rect):
            return 8
        try:
            bounds = viewport().rect()
            if not bounds.isValid():
                return 8
            visible = 0
            for row in range(model.rowCount()):
                rect = visual_rect(model.index(row, 0))
                if rect.isValid() and rect.intersects(bounds):
                    visible += 1
            return max(1, visible) if visible else 8
        except (AttributeError, RuntimeError, TypeError):
            return 8

    def _flush_selector_nav(self) -> None:
        selector = self._selector()
        if selector is None:
            return
        key = self._pending_selector_key
        if key is None:
            return
        try:
            selector.handle_nav_key_release(key)
        except Exception:  # noqa: BLE001 - 预览加载失败不应破坏快捷键系统
            pass

    def _selector_pool_op(self, selector, *, add: bool) -> bool:
        path = getattr(selector, "_previewing_file_path", "") or getattr(selector, "_nav_cursor_path", "")
        path = path or getattr(selector, "_nav_cursor_path", "")
        if not path:
            return True
        info = selector._build_file_info_for_path(path) if hasattr(selector, "_build_file_info_for_path") else None
        if info is None:
            return True
        in_pool = bool(selector.has_pool_status(path))
        if add:
            if not in_pool:
                selector.add_files_to_pool_requested.emit([info])
        else:
            if in_pool:
                selector.remove_files_from_pool_requested.emit([info])
        return True

    def _pool(self):
        return getattr(self._host, "_file_pool", None)

    def _pool_card(self, action_id: str) -> bool:
        pool = self._pool()
        if pool is None:
            return False
        if action_id in ("card.up", "card.down", "card.left", "card.right"):
            axis = "row" if action_id in ("card.up", "card.down") else "col"
            step = -1 if action_id in ("card.up", "card.left") else 1
            if not pool.advance_cursor(step, axis=axis):
                return False
            self._pool_preview_cursor(pool)
            return True
        if action_id in ("card.home", "card.end", "card.page_up", "card.page_down"):
            order = pool._ordered_paths() if hasattr(pool, "_ordered_paths") else []
            if not order:
                return False
            current = getattr(pool, "_cursor_path", "")
            try:
                index = order.index(current)
            except ValueError:
                index = -1
            if action_id == "card.home":
                target = 0
            elif action_id == "card.end":
                target = len(order) - 1
            else:
                step = self._pool_page_step(pool)
                if index < 0:
                    target = 0
                elif action_id == "card.page_up":
                    target = max(0, index - step)
                else:
                    target = min(len(order) - 1, index + step)
            pool._set_cursor(order[target])
            self._pool_preview_cursor(pool)
            return True

        if action_id == "card.enter":
            path = getattr(pool, "_cursor_path", "")
            if not path:
                return True
            if pool.is_rename_mode():
                pool.rename_file_by_path(path)
            else:
                pool._handle_card_clicked(path)
            return True
        if action_id == "card.add":
            return True
        if action_id in ("card.remove", "card.delete"):
            return self._pool_remove_current(pool)
        if action_id == "card.rename":
            path = getattr(pool, "_cursor_path", "")
            if path:
                pool.rename_file_by_path(path)
            return True
        return False

    def _pool_page_step(self, pool) -> int:
        """取储存池当前一屏可见卡片数，失败时退回 6。"""
        scroll = getattr(pool, "_scroll_area", None)
        viewport = scroll.viewport() if scroll is not None else None
        cards = getattr(pool, "_card_widgets", None)
        if viewport is None or not cards:
            return 6
        try:
            bounds = viewport.rect()
            if not bounds.isValid():
                return 6
            visible = 0
            for card in cards.values():
                if not card.isVisible():
                    continue
                top_left = card.mapTo(viewport, QPoint(0, 0))
                if QRect(top_left, card.size()).intersects(bounds):
                    visible += 1
            return max(1, visible) if visible else 6
        except (AttributeError, RuntimeError, TypeError):
            return 6

    def _pool_preview_cursor(self, pool) -> None:
        """键盘移动储存池光标后自动预览目标项（重命名编辑态除外）。"""
        if pool.is_rename_mode():
            return
        path = getattr(pool, "_cursor_path", "")
        if not path:
            return
        previewing = getattr(pool, "previewing_file_path", "")
        try:
            if previewing and os.path.normcase(os.path.normpath(previewing)) == os.path.normcase(os.path.normpath(path)):
                return
        except (TypeError, ValueError):
            pass
        for info in getattr(pool, "items", []):
            p = info.get("path") if isinstance(info, dict) else None
            if not p:
                continue
            try:
                if os.path.normcase(os.path.normpath(str(p))) == os.path.normcase(os.path.normpath(path)):
                    pool.item_left_clicked.emit(info)
                    return
            except (TypeError, ValueError):
                continue

    def _pool_remove_current(self, pool) -> bool:
        path = getattr(pool, "_cursor_path", "")
        if not path:
            return True
        order = list(pool._ordered_paths())
        try:
            index = order.index(path)
        except ValueError:
            index = 0
        remaining = [p for p in order if p != path]
        previewing = getattr(pool, "previewing_file_path", "")
        cancel_preview = bool(previewing) and previewing == path
        pool.remove_file(path, cancel_preview=cancel_preview)
        if remaining:
            pool._set_cursor(remaining[index % len(remaining)])
        return True

    # 选择器控制面板
    def _require_selector(self) -> Optional[object]:
        if not self._focus_in("selector"):
            return None
        return self._selector()

    def _do_selector_drives(self) -> bool:
        selector = self._require_selector()
        if selector is None:
            return False
        button = getattr(selector, "_driver_btn", None)
        if button is not None:
            button.click()
        return True

    def _do_selector_path(self) -> bool:
        selector = self._require_selector()
        if selector is None:
            return False
        path_input = getattr(selector, "_path_input", None)
        if path_input is None:
            return False
        path_input.setFocus()
        path_input.selectAll()
        return True

    def _do_selector_path_enter(self) -> bool:
        """路径输入框 Enter 跳转由事件入口直接完成，此处兜底路径输入态之外的分派。"""
        selector = self._selector()
        if selector is None:
            return False
        if QApplication.focusWidget() is not getattr(selector, "_path_input", None):
            return False
        selector._navigate_to_input_path()
        selector.focus_file_list()
        return True

    def _do_selector_add_favorite(self) -> bool:
        selector = self._require_selector()
        if selector is None:
            return False
        selector._add_current_path_to_favorites()
        return True

    def _do_selector_back(self) -> bool:
        selector = self._require_selector()
        if selector is None:
            return False
        selector._go_back()
        return True

    _do_selector_back_alt = _do_selector_back

    def _do_selector_refresh(self) -> bool:
        selector = self._require_selector()
        if selector is None:
            return False
        selector._reload_directory()
        return True

    _do_selector_refresh_combo = _do_selector_refresh

    def _do_selector_bookmarks(self) -> bool:
        selector = self._require_selector()
        if selector is None:
            return False
        selector._show_favorites_dialog()
        return True

    def _do_selector_filter(self) -> bool:
        selector = self._require_selector()
        if selector is None:
            return False
        selector._show_filter_dialog()
        return True

    def _do_selector_sort(self) -> bool:
        selector = self._require_selector()
        if selector is None:
            return False
        selector._shortcut_sort_menu()
        return True

    def _do_selector_view(self) -> bool:
        selector = self._require_selector()
        if selector is None:
            return False
        selector._toggle_view_mode()
        return True

    def _do_selector_thumbnails(self) -> bool:
        selector = self._require_selector()
        if selector is None:
            return False
        selector._on_generate_thumbnails()
        return True

    def _do_selector_clear_thumbnails(self) -> bool:
        selector = self._require_selector()
        if selector is None:
            return False
        selector.clear_thumbnails_for_current_path()
        return True

    # 文件储存池底部控制
    def _require_pool(self) -> Optional[object]:
        if not self._focus_in("pool"):
            return None
        return self._pool()

    def _do_pool_edit(self) -> bool:
        pool = self._require_pool()
        if pool is None:
            return False
        if getattr(pool, "_layout_mode", "workspace") == "classic" or not pool._card_widgets:
            return True
        pool.set_rename_edit_mode(not pool.is_rename_mode())
        return True

    def _do_pool_clear_all(self) -> bool:
        pool = self._require_pool()
        if pool is None:
            return False
        pool.clear_all()
        return True

    def _do_pool_import_export(self) -> bool:
        pool = self._require_pool()
        if pool is None:
            return False
        pool.show_import_export_dialog()
        return True

    def _do_pool_export(self) -> bool:
        pool = self._require_pool()
        if pool is None:
            return False
        pool.export_selected_files()
        return True

    # 文件信息预览器
    def _require_info(self) -> Optional[object]:
        if not self._focus_in("info"):
            return None
        return getattr(self._host, "_info_panel", None)

    def _activate_info_item(self) -> bool:
        """Enter 作用于当前文件信息画布中的按钮式条目。"""
        if self._focus_zone() != "info":
            return False
        info = getattr(self._host, "_info_panel", None)
        if info is None or not getattr(info, "has_file", lambda: False)():
            return False
        canvas = getattr(info, "_canvas", None)
        return bool(canvas is not None and canvas.activate_item_action())

    def _do_info_up(self) -> bool:
        info = self._require_info()
        if info is None:
            return False
        return bool(info._canvas.move_focus(-1))

    def _do_info_down(self) -> bool:
        info = self._require_info()
        if info is None:
            return False
        return bool(info._canvas.move_focus(1))

    def _do_info_copy(self) -> bool:
        info = self._require_info()
        if info is None:
            return False
        return bool(info._canvas.copy_focus())

    def _do_info_more(self) -> bool:
        info = getattr(self._host, "_info_panel", None)
        if info is None or not info.has_file():
            return False
        if not hasattr(info, "_toggle_fold"):
            return False
        info._toggle_fold()
        return True

    def _do_info_hash(self) -> bool:
        info = getattr(self._host, "_info_panel", None)
        if info is None or not info.has_file():
            return False
        if not getattr(info, "_expanded", False):
            try:
                info._set_fold_expanded(True)
            except Exception:  # noqa: BLE001 - 详情展开失败时仍尝试请求哈希
                pass
        if hasattr(info, "_request_hashes"):
            info._request_hashes()
        return True

    # 主预览区
    def _preview(self):
        previewer = getattr(self._host, "_previewer", None)
        return getattr(previewer, "_current_preview_widget", None) if previewer is not None else None

    def _can_media_play(self) -> bool:
        widget = self._preview()
        return widget is not None and hasattr(widget, "toggle_play_pause")

    def _media(self):
        widget = self._preview()
        if widget is None or not hasattr(widget, "toggle_play_pause"):
            return None
        return widget

    def _do_preview_play(self) -> bool:
        widget = self._media()
        if widget is None:
            return False
        return bool(widget.toggle_play_pause())

    def _do_preview_mute(self) -> bool:
        widget = self._media()
        if widget is None or not hasattr(widget, "_toggle_mute"):
            return False
        return bool(widget._toggle_mute())

    def _do_preview_seek_back(self) -> bool:
        widget = self._media()
        if widget is None:
            return False
        return bool(widget.seek_backward(5.0))

    def _do_preview_seek_forward(self) -> bool:
        widget = self._media()
        if widget is None:
            return False
        return bool(widget.seek_forward(5.0))

    def _do_preview_volume_up(self) -> bool:
        widget = self._media()
        if widget is None:
            return False
        return bool(widget.volume_up(5))

    def _do_preview_volume_down(self) -> bool:
        widget = self._media()
        if widget is None:
            return False
        return bool(widget.volume_down(5))

    def _do_preview_prev_frame(self) -> bool:
        return self._step_frame(-1)

    def _do_preview_next_frame(self) -> bool:
        return self._step_frame(1)

    def _step_frame(self, direction: int) -> bool:
        widget = self._media()
        if widget is None or widget.is_audio_mode():
            return False
        manager = getattr(widget, "_mpv_manager", None)
        if manager is None:
            return False
        try:
            if not manager.is_paused():
                return True
            pos = float(manager.get_position() or 0.0)
            manager.seek_async(max(0.0, pos + direction / 30.0), component_id=widget._component_id, exact=True)
            return True
        except Exception:  # noqa: BLE001 - 播放器不可用时静默
            return False

    def _do_preview_slower(self) -> bool:
        return self._change_speed(-1)

    def _do_preview_faster(self) -> bool:
        return self._change_speed(1)

    def _change_speed(self, direction: int) -> bool:
        widget = self._media()
        if widget is None:
            return False
        current = float(widget.current_speed())
        speeds = sorted({*_MEDIA_SPEEDS, current})
        index = min(range(len(speeds)), key=lambda i: abs(speeds[i] - current))
        target_index = max(0, min(len(speeds) - 1, index + direction))
        return bool(widget.set_speed(speeds[target_index]))

    def _do_preview_zoom_in(self) -> bool:
        return self._change_zoom(1)

    def _do_preview_zoom_out(self) -> bool:
        return self._change_zoom(-1)

    def _do_preview_zoom_reset(self) -> bool:
        widget = self._preview()
        if widget is None:
            return False
        if hasattr(widget, "_reset_zoom"):
            widget._reset_zoom()
            return True
        if hasattr(widget, "_renderer") and hasattr(widget._renderer, "fit_to_page"):
            widget._renderer.fit_to_page()
            return True
        return False

    def _change_zoom(self, direction: int) -> bool:
        widget = self._preview()
        if widget is None:
            return False
        if hasattr(widget, "_zoom_step"):
            # QGraphics 图片预览的 _zoom_step 以“百分点”为步长（+10 / -10）。
            widget._zoom_step(direction * 10)
            return True
        if hasattr(widget, "_on_wheel_font_size_change"):
            widget._on_wheel_font_size_change(direction)
            return True
        renderer = getattr(widget, "_renderer", None)
        if renderer is not None:
            method_name = "zoom_in" if direction > 0 else "zoom_out"
            method = getattr(renderer, method_name, None)
            if callable(method):
                try:
                    method()
                    return True
                except Exception:  # noqa: BLE001
                    pass
        if renderer is not None and hasattr(renderer, "set_zoom"):
            try:
                view = getattr(renderer, "_view", None)
                if view is None:
                    return False
                current = float(view.zoom_level)
                renderer.set_zoom(max(0.25, min(8.0, current * (1.1 if direction > 0 else 1 / 1.1))))
                return True
            except Exception:  # noqa: BLE001
                return False
        return False

    def _do_preview_rotate_cw(self) -> bool:
        widget = self._preview()
        if widget is None or not hasattr(widget, "_rotate_cw"):
            return False
        widget._rotate_cw()
        return True

    def _do_preview_rotate_ccw(self) -> bool:
        widget = self._preview()
        if widget is None:
            return False
        if hasattr(widget, "_rotate_ccw"):
            widget._rotate_ccw()
            return True
        if hasattr(widget, "_rotate_cw"):
            widget._rotate_cw()
            widget._rotate_cw()
            widget._rotate_cw()
            return True
        return False

    def _do_preview_scroll_up(self) -> bool:
        return self._scroll_preview(vertical=-60)

    def _do_preview_scroll_down(self) -> bool:
        return self._scroll_preview(vertical=60)

    def _do_preview_scroll_left(self) -> bool:
        return self._scroll_preview(horizontal=-60)

    def _do_preview_scroll_right(self) -> bool:
        return self._scroll_preview(horizontal=60)

    def _scroll_preview(self, *, vertical: int = 0, horizontal: int = 0) -> bool:
        if not self._focus_in("preview"):
            return False
        focus = QApplication.focusWidget()
        if isinstance(focus, QAbstractButton):
            # 预览工具栏按钮获焦时不抢占方向键。
            return False
        area = focus
        while area is not None and not isinstance(area, QAbstractScrollArea):
            area = area.parentWidget()
        if area is None:
            previewer = getattr(self._host, "_previewer", None)
            try:
                areas = previewer.findChildren(QAbstractScrollArea) if previewer is not None else []
            except RuntimeError:
                areas = []
            visible = [a for a in areas if a.isVisible()]
            area = visible[0] if visible else None
        if area is None:
            return False
        if vertical:
            bar = area.verticalScrollBar()
            bar.setValue(bar.value() + vertical)
        if horizontal:
            bar = area.horizontalScrollBar()
            bar.setValue(bar.value() + horizontal)
        return True

    # ── Esc 分级回退 ─────────────────────────────────────────────────
    def _handle_escape(self, focus: Optional[QWidget]) -> bool:
        popup = QApplication.activePopupWidget()
        if popup is not None:
            popup.close()
            return True
        zone = self._zone_of(focus) or self._zone
        # 1. 工具栏 / 输入框 / 底部按钮 → 拉回本区核心列表
        if focus is not None and (
            _is_text_input(focus) or isinstance(focus, QAbstractButton)
        ):
            if self._focus_zone_core():
                return True
        elif focus is not None and zone:
            # 焦点处于本区占位容器时也回到核心列表。
            core_widgets = {
                "selector": getattr(getattr(self._host, "_file_selector", None), "_file_list", None),
                "pool": getattr(getattr(self._host, "_file_pool", None), "_scroll_area", None),
                "info": getattr(getattr(self._host, "_info_panel", None), "_canvas", None),
            }
            if zone in core_widgets and core_widgets[zone] is not None and focus is not core_widgets[zone]:
                if not self._is_focus_within_core(zone, focus):
                    if self._focus_zone_core():
                        return True
        # 2. 退出储存池编辑模式
        pool = self._pool()
        if pool is not None and pool.is_rename_mode():
            pool.set_rename_edit_mode(False)
            return True
        # 3. 取消当前预览（无预览时不消费 Esc）
        current_preview = getattr(self._host, "_current_preview_path", None)
        has_preview = bool(current_preview()) if callable(current_preview) else False
        cancel = getattr(self._host, "_on_preview_cancelled", None)
        if has_preview and callable(cancel):
            try:
                cancel(restore_focus=False)
            except TypeError:
                cancel()
            return True
        return False

    def _is_focus_within_core(self, zone: str, focus: QWidget) -> bool:
        if zone == "selector":
            selector = self._selector()
            return bool(selector is not None and selector.isAncestorOf(focus))
        if zone == "pool":
            pool = self._pool()
            if pool is None:
                return False
            card = getattr(pool, "_card_widgets", {}).get(getattr(pool, "_cursor_path", ""))
            return bool(card is not None and (card is focus or card.isAncestorOf(focus)))
        if zone == "info":
            info = getattr(self._host, "_info_panel", None)
            canvas = getattr(info, "_canvas", None)
            return bool(canvas is not None and (canvas is focus or canvas.isAncestorOf(focus)))
        if zone == "preview":
            previewer = getattr(self._host, "_previewer", None)
            widget = getattr(previewer, "_current_preview_widget", None)
            return bool(widget is not None and (widget is focus or widget.isAncestorOf(focus)))
        return False
