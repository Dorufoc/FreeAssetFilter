"""可配置的快捷键键位模型与默认操作目录。

本模块不依赖 Qt，供快捷键派发器、设置页与存储层共用。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

MODIFIER_ORDER = ("Ctrl", "Alt", "Shift", "Meta")
_MODIFIER_ALIASES = {
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "alt": "Alt",
    "option": "Alt",
    "shift": "Shift",
    "meta": "Meta",
    "win": "Meta",
}
_KEY_ALIASES = {
    "escape": "Esc",
    "return": "Enter",
    "del": "Delete",
    "pgup": "PageUp",
    "pageup": "PageUp",
    "pgdown": "PageDown",
    "pagedown": "PageDown",
    "up": "↑",
    "down": "↓",
    "left": "←",
    "right": "→",
    "space": "Space",
}
_NAMED_KEYS = {
    "Esc", "Tab", "Enter", "Space", "Backspace", "Delete", "Insert",
    "Home", "End", "PageUp", "PageDown",
    "↑", "↓", "←", "→",
    "=", "+", "-", ",", ".", "[", "]", "`", "/", "\\", ";", "'",
}


def _is_valid_key(key: str) -> bool:
    """判断规范化后的按键名是否属于支持的按键集合。"""
    if key in _NAMED_KEYS:
        return True
    if len(key) == 1 and key.isascii() and key.isalnum():
        return True
    if key.startswith("F") and key[1:].isdigit():
        return 1 <= int(key[1:]) <= 24
    return False


def canonical_key(token: str) -> str:
    """把单个键名规范为展示用名称。

    Args:
        token: 原始键名，例如 ``up``、``space``、``D``。

    Returns:
        str: 规范化后的键名。
    """
    raw = token.strip()
    if raw in ("↑", "↓", "←", "→", "=", "+", "-", ",", ".", "[", "]", "`"):
        return raw
    lower = raw.lower()
    if lower in _KEY_ALIASES:
        return _KEY_ALIASES[lower]
    if len(raw) == 1:
        return raw.upper()
    if raw.startswith("F") and raw[1:].isdigit():
        return f"F{int(raw[1:])}"
    return raw


@dataclass(frozen=True)
class Chord:
    """一个已规范化的按键组合。"""

    modifiers: tuple[str, ...]
    key: str

    def display(self) -> str:
        """返回用于展示的字符串。"""
        return "+".join((*self.modifiers, self.key))

    def matches(self, modifiers: Iterable[str], key: str) -> bool:
        """判断当前按下的修饰键与键名是否匹配。"""
        return frozenset(self.modifiers) == frozenset(modifiers) and self.key == canonical_key(key)


def parse_chord(text: str) -> Chord:
    """解析 ``Ctrl+Shift+D`` 形式的组合键。

    Args:
        text: 组合键文本，最后一段必须是键名。

    Returns:
        Chord: 规范化组合键。

    Raises:
        ValueError: 文本为空、缺少键名或出现未知修饰键。
    """
    raw = text.strip()
    if not raw:
        raise ValueError("组合键不能为空")
    parts = [part.strip() for part in raw.split("+")]
    # 允许单独绑定主键盘的 "+"：例如 "Ctrl++" 的最后一段为空。
    if raw.endswith("+"):
        parts = [part for part in parts if part] + ["+"]
    if not parts or any(not part for part in parts):
        raise ValueError(f"无效的组合键: {text!r}")
    mods: list[str] = []
    key_token = parts[-1]
    for part in parts[:-1]:
        mod = _MODIFIER_ALIASES.get(part.lower())
        if mod is None:
            raise ValueError(f"未知修饰键: {part!r}")
        if mod not in mods:
            mods.append(mod)
    key = canonical_key(key_token)
    if key in MODIFIER_ORDER or key.lower() in _MODIFIER_ALIASES:
        raise ValueError("组合键缺少主键")
    if not _is_valid_key(key):
        raise ValueError(f"未知按键: {key_token!r}")
    mods.sort(key=MODIFIER_ORDER.index)
    return Chord(tuple(mods), key)


def parse_binding(text: str) -> tuple[Chord, ...]:
    """解析由 `` / `` 分隔的多键配置（任一组合均可触发）。"""
    chords = tuple(parse_chord(part) for part in text.split("/") if part.strip())
    if not chords:
        raise ValueError("快捷键绑定为空")
    return chords


@dataclass(frozen=True)
class ActionSpec:
    """一个可配置快捷键动作的静态定义。"""

    action_id: str
    title: str
    group: str
    default: str
    editable: bool = True
    hint: str = ""
    scope: str = "global"


@dataclass(frozen=True)
class ResolvedAction:
    """合并用户覆盖后的动作定义。"""

    spec: ActionSpec
    text: str
    chords: tuple[Chord, ...]

    def matches(self, modifiers: Iterable[str], key: str) -> bool:
        """判断按下的键是否触发本动作。"""
        mods = tuple(modifiers)
        return any(chord.matches(mods, key) for chord in self.chords)


GROUP_ORDER = (
    ("global", "全局与焦点"),
    ("cards", "文件卡片操作（文件选择器 / 文件储存池）"),
    ("selector", "文件选择器控制面板与缩图区"),
    ("pool", "文件储存池底部控制栏"),
    ("info", "文件信息预览器"),
    ("preview", "右上角主预览区"),
)


# 仅保留本文件规定的快捷键；旧的拖动、批处理、跳区等动作不再存在。
ACTION_SPECS: tuple[ActionSpec, ...] = (
    # 一、全局控制与两级焦点体系
    ActionSpec("focus.selector", "切换至【文件选择器】", "global", "Alt+1", scope="global"),
    ActionSpec("focus.preview", "切换至【右上角预览区】", "global", "Alt+2", scope="global"),
    ActionSpec("focus.pool", "切换至【文件储存池】", "global", "Alt+3", scope="global"),
    ActionSpec("focus.info", "切换至【文件信息预览器】", "global", "Alt+4", scope="global"),
    ActionSpec("focus.next", "工作区内下一焦点", "global", "Tab", editable=False, scope="global"),
    ActionSpec("focus.prev", "工作区内上一焦点", "global", "Shift+Tab", editable=False, scope="global"),
    ActionSpec(
        "focus.activate_button",
        "按钮激活（映射左键点击）",
        "global",
        "Enter",
        editable=False,
        hint="任意工作区功能按钮获焦时触发；Space 不触发按钮",
        scope="global",
    ),
    ActionSpec("global.escape", "逐级回退与取消", "global", "Esc", editable=False, scope="global"),
    ActionSpec("global.settings", "打开设置", "global", "Ctrl+,", scope="global"),
    ActionSpec("global.theme", "切换深色 / 浅色模式", "global", "Ctrl+Shift+L", scope="global"),
    # 二、文件卡片核心操控
    ActionSpec("card.up", "向上移动", "cards", "↑", editable=False, scope="cards"),
    ActionSpec("card.down", "向下移动", "cards", "↓", editable=False, scope="cards"),
    ActionSpec("card.left", "向左移动 / 返回上级", "cards", "←", editable=False, scope="cards"),
    ActionSpec("card.right", "向右移动 / 进入", "cards", "→", editable=False, scope="cards"),
    ActionSpec("card.home", "跳至首项", "cards", "Home", editable=False, scope="cards"),
    ActionSpec("card.end", "跳至末项", "cards", "End", editable=False, scope="cards"),
    ActionSpec("card.page_up", "向上翻页", "cards", "PageUp", editable=False, scope="cards"),
    ActionSpec("card.page_down", "向下翻页", "cards", "PageDown", editable=False, scope="cards"),
    ActionSpec("card.enter", "开启 / 取消预览、进入文件夹、重命名", "cards", "Enter", editable=False, scope="cards"),
    ActionSpec("card.add", "加入储存池", "cards", "=", editable=False, hint="主键盘 = 与小键盘 + 等效", scope="cards"),
    ActionSpec("card.remove", "移出储存池", "cards", "-", editable=False, hint="主键盘 - 与小键盘 - 等效", scope="cards"),
    ActionSpec("card.delete", "移出储存池（Delete）", "cards", "Delete", editable=False, scope="cards"),
    ActionSpec("card.rename", "重命名", "cards", "F2", editable=False, scope="cards"),
    # 三、文件选择器
    ActionSpec("selector.drives", "选择盘符（Drives）", "selector", "Ctrl+Shift+D", scope="selector"),
    ActionSpec("selector.path", "聚焦路径输入框", "selector", "Ctrl+L / Alt+D", scope="selector"),
    ActionSpec(
        "selector.path_enter",
        "跳转至输入路径",
        "selector",
        "Enter",
        editable=False,
        hint="仅路径输入框获焦时生效，跳转后焦点归还文件列表",
        scope="selector",
    ),
    ActionSpec("selector.add_favorite", "添加当前路径到收藏夹", "selector", "Ctrl+D", scope="selector"),
    ActionSpec("selector.back", "返回上级目录", "selector", "Backspace / Alt+↑", editable=False, scope="selector"),
    ActionSpec("selector.refresh", "刷新当前目录", "selector", "F5 / Ctrl+R", editable=False, scope="selector"),
    ActionSpec("selector.bookmarks", "打开收藏夹弹窗", "selector", "Ctrl+B", scope="selector"),
    ActionSpec("selector.filter", "打开筛选弹窗", "selector", "Ctrl+F", scope="selector"),
    ActionSpec("selector.sort", "打开排序方式下拉菜单", "selector", "Ctrl+Shift+S", scope="selector"),
    ActionSpec("selector.view", "切换网格 / 列表视图", "selector", "Ctrl+G", scope="selector"),
    ActionSpec("selector.thumbnails", "生成缩略图 / 取消进度", "selector", "Ctrl+T", scope="selector"),
    ActionSpec("selector.clear_thumbnails", "清除当前目录缩略图", "selector", "Ctrl+Shift+T", scope="selector"),
    # 四、文件储存池
    ActionSpec("pool.edit", "切换编辑模式", "pool", "Ctrl+E", scope="pool"),
    ActionSpec("pool.clear_all", "清空储存池所有项目", "pool", "Ctrl+Shift+Delete", scope="pool"),
    ActionSpec("pool.import_export", "打开导入 / 导出数据弹窗", "pool", "Ctrl+I", scope="pool"),
    ActionSpec("pool.export", "打开导出文件弹窗", "pool", "Ctrl+Shift+E", scope="pool"),
    # 五、文件信息预览器
    ActionSpec("info.up", "上一条属性", "info", "↑", editable=False, scope="info"),
    ActionSpec("info.down", "下一条属性", "info", "↓", editable=False, scope="info"),
    ActionSpec("info.copy", "复制当前焦点行的属性文本", "info", "Enter / Ctrl+C", editable=False, scope="info"),
    ActionSpec("info.more", "展开 / 收起查看更多信息", "info", "Alt+I", scope="info"),
    ActionSpec("info.hash", "计算文件哈希值", "info", "Ctrl+H", scope="info"),
    # 六、主预览区
    ActionSpec("preview.play", "播放 / 暂停", "preview", "Space", editable=False, scope="media"),
    ActionSpec("preview.mute", "静音 / 取消静音", "preview", "M", editable=False, scope="media"),
    ActionSpec("preview.seek_back", "快退", "preview", "J / Ctrl+←", editable=False, scope="media"),
    ActionSpec("preview.seek_forward", "快进", "preview", "L / Ctrl+→", editable=False, scope="media"),
    ActionSpec("preview.volume_up", "增大音量", "preview", "Ctrl+↑", scope="media"),
    ActionSpec("preview.volume_down", "减小音量", "preview", "Ctrl+↓", scope="media"),
    ActionSpec("preview.prev_frame", "暂停时上一帧", "preview", ",", editable=False, scope="video"),
    ActionSpec("preview.next_frame", "暂停时下一帧", "preview", ".", editable=False, scope="video"),
    ActionSpec("preview.slower", "减速播放", "preview", "[", editable=False, scope="media"),
    ActionSpec("preview.faster", "加速播放", "preview", "]", editable=False, scope="media"),
    ActionSpec("preview.zoom_in", "放大", "preview", "Ctrl+=", scope="visual"),
    ActionSpec("preview.zoom_out", "缩小", "preview", "Ctrl+-", scope="visual"),
    ActionSpec("preview.zoom_reset", "重置缩放 / 适应窗口", "preview", "Ctrl+0", scope="visual"),
    ActionSpec("preview.rotate_cw", "顺时针旋转", "preview", "R", editable=False, scope="image"),
    ActionSpec("preview.rotate_ccw", "逆时针旋转", "preview", "Shift+R", scope="image"),
    ActionSpec("preview.scroll_up", "向上滚动内容 / 平移画面上", "preview", "↑", editable=False, scope="preview_content"),
    ActionSpec("preview.scroll_down", "向下滚动内容 / 平移画面下", "preview", "↓", editable=False, scope="preview_content"),
    ActionSpec("preview.scroll_left", "向左滚动内容 / 平移画面左", "preview", "←", editable=False, scope="preview_content"),
    ActionSpec("preview.scroll_right", "向右滚动内容 / 平移画面右", "preview", "→", editable=False, scope="preview_content"),
)

_SPEC_BY_ID = {spec.action_id: spec for spec in ACTION_SPECS}


def default_bindings() -> dict[str, str]:
    """返回所有可覆盖动作的默认键位字典。"""
    return {spec.action_id: spec.default for spec in ACTION_SPECS}


class Keymap:
    """合并默认值与用户覆盖后的键位表。"""

    def __init__(self, overrides: Mapping[str, object] | None = None) -> None:
        self._overrides = _sanitize_overrides(overrides)
        self._actions: list[ResolvedAction] = []
        for spec in ACTION_SPECS:
            text = self._overrides.get(spec.action_id, spec.default)
            try:
                chords = parse_binding(text)
            except ValueError:
                text = spec.default
                chords = parse_binding(text)
            self._actions.append(ResolvedAction(spec, text, chords))

    @property
    def overrides(self) -> dict[str, str]:
        """返回过滤后的用户覆盖键位。"""
        return dict(self._overrides)

    @property
    def actions(self) -> tuple[ResolvedAction, ...]:
        """返回全部动作定义。"""
        return tuple(self._actions)

    def action(self, action_id: str) -> ResolvedAction:
        """按 ID 取出动作。"""
        for resolved in self._actions:
            if resolved.spec.action_id == action_id:
                return resolved
        raise KeyError(action_id)

    def with_binding(self, action_id: str, text: str) -> dict[str, str]:
        """返回把指定动作改为新键位后的完整覆盖字典（不修改自身）。

        Args:
            action_id: 动作 ID。
            text: 新键位文本，例如 ``Ctrl+Shift+K``。

        Returns:
            dict[str, str]: 新的覆盖字典。

        Raises:
            ValueError: 动作不可编辑、键位非法或与其它动作冲突。
        """
        spec = _SPEC_BY_ID.get(action_id)
        if spec is None:
            raise ValueError(f"未知动作: {action_id}")
        if not spec.editable:
            raise ValueError(f"该操作只允许固定按键，不可修改: {spec.title}")
        chords = parse_binding(text)
        if not any(chord.modifiers for chord in chords):
            raise ValueError("自定义快捷键必须包含 Ctrl / Alt / Shift / Meta 组合")
        overrides = dict(self._overrides)
        overrides[action_id] = text
        if action_id == spec.action_id and text == spec.default:
            overrides.pop(action_id, None)
        candidate = Keymap(overrides)
        for resolved in candidate.actions:
            other_id = resolved.spec.action_id
            if other_id == action_id:
                continue
            for chord in chords:
                if any(chord == existing for existing in resolved.chords):
                    raise ValueError(f"快捷键与「{resolved.spec.title}」冲突")
        # 同组多键（如 Ctrl+L / Alt+D）中两个键也不能互相重复。
        if len(set(chords)) != len(chords):
            raise ValueError("同一操作内存在重复组合键")
        return overrides


def _sanitize_overrides(raw: Mapping[str, object] | None) -> dict[str, str]:
    """只保留已知且允许修改的动作的合法覆盖值。"""
    if not isinstance(raw, Mapping):
        return {}
    result: dict[str, str] = {}
    for key, value in raw.items():
        spec = _SPEC_BY_ID.get(str(key))
        if spec is None or not spec.editable or not isinstance(value, str):
            continue
        try:
            chords = parse_binding(value)
        except ValueError:
            continue
        if not any(chord.modifiers for chord in chords):
            continue
        if value != spec.default:
            result[spec.action_id] = value
    return result


def editable_bindings(keymap: Keymap) -> dict[str, str]:
    """返回设置页允许编辑的动作及其当前键位。"""
    return {
        action.spec.action_id: action.text
        for action in keymap.actions
        if action.spec.editable
    }
