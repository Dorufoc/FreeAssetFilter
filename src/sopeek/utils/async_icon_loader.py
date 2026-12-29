from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import (
    QObject,
    QRunnable,
    Signal,
)
from PySide6.QtGui import QImage, QPixmap

from sopeek.core import pools as thread_pools
from sopeek.utils.icon_utils import (
    DestroyIcon,
    get_highest_resolution_icon,
    hicon_to_image,
    get_cached_icon_path,
    save_icon_to_cache,
)

_DEBUG_PRINT = None


def _debug(msg: str) -> None:
    global _DEBUG_PRINT
    if _DEBUG_PRINT is None:
        try:
            from sopeek.utils.app_logger import debug
            _DEBUG_PRINT = debug
        except ImportError:
            _DEBUG_PRINT = lambda msg: None
    _DEBUG_PRINT(f"[AsyncIconLoader] {msg}")


class _IconLoadSignals(QObject):
    finished = Signal(str, object)


class _IconLoadRunnable(QRunnable):
    """在后台 io 池提取系统图标，仅操作线程安全的 QImage，绝不构造 QPixmap。"""

    def __init__(
        self,
        file_path: str,
        icon_size: int,
        signals: _IconLoadSignals,
    ) -> None:
        super().__init__()
        # 交由 core.pools._NamedRunnable 管理生命周期，避免 shiboken 双释放。
        self.setAutoDelete(False)
        self.file_path = file_path
        self.icon_size = icon_size
        self.signals = signals
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        if self._cancelled:
            return

        _debug(f"开始加载图标: {self.file_path}")
        hicon = None
        image: Optional[QImage] = None

        cached_path = get_cached_icon_path(self.file_path)
        if cached_path:
            try:
                loaded = QImage(cached_path)
                if not loaded.isNull():
                    _debug(f"从文件缓存加载图标: {self.file_path}")
                    self.signals.finished.emit(self.file_path, loaded)
                    return
            except Exception as e:
                _debug(f"加载缓存图标失败，尝试重新获取: {self.file_path}, {e}")

        try:
            hicon = get_highest_resolution_icon(self.file_path)
            if hicon and not self._cancelled:
                image = hicon_to_image(hicon, self.icon_size, None)
                if image is not None and not image.isNull():
                    save_icon_to_cache(self.file_path, image)
                    _debug(f"图标已保存到缓存: {self.file_path}")
        except Exception as e:
            _debug(f"加载图标异常: {self.file_path}, {e}")
        finally:
            if hicon:
                try:
                    DestroyIcon(hicon)
                except Exception as e:
                    _debug(f"释放HICON异常: {e}")

        if self._cancelled:
            return

        _debug(f"图标加载完成: {self.file_path}")
        self.signals.finished.emit(self.file_path, image)


class AsyncIconLoader:
    _instance: Optional["AsyncIconLoader"] = None

    def __init__(self) -> None:
        self._signals = _IconLoadSignals()
        self._callbacks: dict[str, Callable[[str, Optional[QPixmap]], None]] = {}
        self._runnables: dict[str, _IconLoadRunnable] = {}

        self._signals.finished.connect(self._on_finished)

    @classmethod
    def instance(cls) -> "AsyncIconLoader":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def load_icon(
        self,
        file_path: str,
        callback: Callable[[str, Optional[QPixmap]], None],
        icon_size: int = 256,
    ) -> None:
        self.cancel_load(file_path)

        # 保持强引用直到完成；调用者常传递短生命周期闭包，
        # 否则这些闭包会立即被回收。
        self._callbacks[file_path] = callback

        runnable = _IconLoadRunnable(file_path, icon_size, self._signals)
        self._runnables[file_path] = runnable
        thread_pools.start(runnable, pool_name="io")
        _debug(f"提交图标加载任务: {file_path}")

    def cancel_load(self, file_path: str) -> None:
        runnable = self._runnables.pop(file_path, None)
        if runnable is not None:
            runnable.cancel()
        self._callbacks.pop(file_path, None)

    def clear(self) -> None:
        for runnable in self._runnables.values():
            runnable.cancel()
        self._runnables.clear()
        self._callbacks.clear()
        _debug("清理所有待处理任务")

    def _on_finished(self, file_path: str, image: Optional[QImage]) -> None:
        self._runnables.pop(file_path, None)
        callback = self._callbacks.pop(file_path, None)
        if callback is not None:
            pixmap: Optional[QPixmap] = None
            if isinstance(image, QPixmap):
                pixmap = image
            elif isinstance(image, QImage) and not image.isNull():
                pixmap = QPixmap.fromImage(image)
                if image.devicePixelRatio() > 0:
                    pixmap.setDevicePixelRatio(image.devicePixelRatio())
            try:
                callback(file_path, pixmap)
            except Exception as e:
                _debug(f"执行回调异常: {file_path}, {e}")
