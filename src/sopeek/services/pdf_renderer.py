#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sopeek v1.0

Copyright (c) 2026 Dorufoc <dorufoc@outlook.com>

协议说明：本软件基于 AGPL-3.0 协议开源
1. 个人非商业使用：需保留本注释及开发者署名；

项目地址：https://github.com/Dorufoc/Sopeek
许可协议：https://github.com/Dorufoc/Sopeek/blob/main/LICENSE

Background PDF page renderer — ports sioyek's PdfRenderer (pdf_renderer.h/cpp)
to Python using QThreadPool + QRunnable for thread-safe background rendering
with an LRU cache and closest-zoom fallback.
"""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

import fitz

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from sopeek.core import pools as thread_pools
from PySide6.QtGui import QImage

from sopeek.utils.app_logger import debug

# 单页渲染像素与单边硬上限（防止 10x 缩放 + 高 DPR 引发数 GB OOM）
_MAX_RENDER_PIXELS: int = 16_000_000  # 16M px (~48 MB RGB888)
_MAX_RENDER_SIDE: int = 8192
_MAX_POOLED_DOCS_PER_PATH: int = 2


# ── Data classes (sioyek RenderRequest / RenderResponse) ──────────────


@dataclass
class RenderRequest:
    """Render request matching sioyek's ``RenderRequest`` struct.

    Attributes
    ----------
    path : str
        Absolute or relative path to the PDF file.
    page : int
        Zero-based page number to render.
    zoom : float
        Zoom level (1.0 = 72 DPI / screen resolution).
    dpr : float
        Device-pixel ratio for HiDPI displays (default 1.0).
    request_id : int
        Unique identifier for tracking and cancellation.
    """

    path: str
    page: int
    zoom: float
    dpr: float = 1.0
    request_id: int = 0


@dataclass
class RenderResponse:
    """Render response matching sioyek's ``RenderResponse`` struct.

    Attributes
    ----------
    request : RenderRequest
        The original request this response corresponds to.
    image : QImage | None
        The rendered page image, or ``None`` if rendering failed
        or has not yet completed.
    timestamp : int
        Monotonic access timestamp (``time.monotonic_ns()``)
        for LRU cache eviction ordering.
    pending : bool
        ``True`` while the render task is still queued or in progress;
        ``False`` once rendering has completed (success or failure).
    invalid : bool
        ``True`` if this response has been invalidated (cancelled or
        superseded by a newer request).  Matches sioyek's ``invalid``
        field.
    """

    request: RenderRequest
    image: Optional[QImage] = None
    timestamp: int = 0
    pending: bool = True
    invalid: bool = False


# ── Worker task (sioyek PdfRenderer::run() pattern) ───────────────────


class _RenderTask(QRunnable):
    """QRunnable worker that renders a single PDF page.

    Ported from sioyek's ``PdfRenderer::run()`` worker-thread pattern.
    Each task opens its own ``fitz.open(path)`` — PyMuPDF ``Document``
    objects are **not** thread-safe, so sharing across threads would
    require a lock that serialises all access.  Opening a fresh
    document per task is the recommended pattern; MuPDF shares its
    underlying file-data internally, so the memory overhead is
    acceptable.

    Parameters
    ----------
    request : RenderRequest
        The render parameters (path, page, zoom, dpr, id).
    callback : Callable[[RenderRequest, Optional[QImage]], None]
        Invoked on completion (from the pool thread).  The caller is
        responsible for dispatching the result back to the main thread
        via a Qt signal.
    """

    def __init__(
        self,
        request: RenderRequest,
        callback: Callable[[RenderRequest, Optional[QImage]], None],
        acquire_doc: Optional[Callable[[str], tuple[Optional[fitz.Document], int]]] = None,
        release_doc: Optional[Callable[[str, fitz.Document, int], None]] = None,
    ) -> None:
        super().__init__()
        self._request: RenderRequest = request
        self._callback: Callable[[RenderRequest, Optional[QImage]], None] = callback
        self._acquire_doc = acquire_doc
        self._release_doc = release_doc
        self._cancelled: bool = False

    # ── Public ─────────────────────────────────────────────────────────

    def cancel(self) -> None:
        """Mark this task as cancelled.

        The ``run()`` method checks this flag before and after
        rendering and will skip storing the result if cancelled.
        """
        self._cancelled = True

    @staticmethod
    def _clamped_scale(page_width: float, page_height: float, scale: float) -> float:
        """将渲染倍率钳位到像素与单边上限内，防止 OOM。"""
        if scale <= 0.0:
            return 0.01
        w = max(page_width, 1.0)
        h = max(page_height, 1.0)
        max_side_scale = _MAX_RENDER_SIDE / max(w, h)
        max_area_scale = math.sqrt(_MAX_RENDER_PIXELS / (w * h))
        return max(0.01, min(scale, max_side_scale, max_area_scale))

    # ── QRunnable ──────────────────────────────────────────────────────

    def run(self) -> None:
        """Execute the render.

        1. Acquires a pooled ``fitz.Document`` for ``self._request.path``
           (exclusive to this task while rendering).
        2. Loads the target page and calls ``get_pixmap()`` with
           clamped ``zoom * dpr``.
        3. Converts the pixmap to an owning ``QImage``.
        4. Invokes ``self._callback(request, image)``.
        """
        if self._cancelled:
            self._callback(self._request, None)
            return

        doc: Optional[fitz.Document] = None
        doc_gen: int = 0
        try:
            if self._acquire_doc is not None:
                doc, doc_gen = self._acquire_doc(self._request.path)
            else:
                doc = fitz.open(self._request.path)
        except Exception:
            doc = None

        if doc is None:
            self._callback(self._request, None)
            return

        try:
            page: fitz.Page = doc.load_page(self._request.page)
            rect = page.rect
            scale = self._clamped_scale(
                float(rect.width),
                float(rect.height),
                float(self._request.zoom) * float(self._request.dpr),
            )
            mat: fitz.Matrix = fitz.Matrix(scale, scale)
            pix: fitz.Pixmap = page.get_pixmap(matrix=mat, alpha=False)

            samples: bytes = bytes(pix.samples)
            w: int = pix.width
            h: int = pix.height
            stride: int = pix.stride
            if pix.alpha:
                image: Optional[QImage] = QImage(
                    samples, w, h, stride, QImage.Format_RGBA8888
                ).convertToFormat(QImage.Format_ARGB32_Premultiplied)
            else:
                # 后台线程直接转为 Windows 光栅引擎原生 32-bit Format_RGB32，
                # 避免主线程 120/240Hz 滚动绘制时每帧对整页做 24→32bpp 软件转码。
                image = QImage(
                    samples, w, h, stride, QImage.Format_RGB888
                ).convertToFormat(QImage.Format_RGB32)
        except Exception:
            image = None
        finally:
            if self._release_doc is not None:
                self._release_doc(self._request.path, doc, doc_gen)
            else:
                try:
                    doc.close()
                except Exception as exc:
                    debug(f"关闭 PDF 文档失败：{exc}")

        # If the task was cancelled while rendering, discard the result
        if self._cancelled:
            image = None

        self._callback(self._request, image)


# ── Main renderer class (sioyek PdfRenderer) ─────────────────────────


class PdfBackgroundRenderer(QObject):
    """Background PDF page renderer with LRU cache and thread pool.

    Ported from sioyek's ``PdfRenderer`` (see ``pdf_renderer.h`` / ``.cpp``).

    Key design:

    * Uses ``QThreadPool`` (not raw ``std::thread``) for worker
      management, matching Qt's recommended threading pattern.
    * Each ``_RenderTask`` opens its own ``fitz.Document`` to avoid
      thread-safety issues with PyMuPDF.
    * Cache access is guarded by ``threading.Lock()``.
    * LRU eviction: when the cache exceeds ``max_cache`` entries, the
      entry with the oldest access timestamp is removed.
    * Closest-zoom fallback: if an exact ``(page, zoom)`` match is not
      found, the nearest zoom level for the same page is returned
      (matching sioyek's ``try_closest_rendered_page()``).

    Signals
    -------
    render_ready : Signal(int, int)
        Emitted when a page has finished rendering.
        Arguments: ``page_number``, ``request_id``.

    Usage::

        renderer = PdfBackgroundRenderer(max_cache=10)
        rid = renderer.submit("doc.pdf", 0, zoom=1.0, dpr=2.0)
        renderer.render_ready.connect(on_page_rendered)
        ...
        resp = renderer.find_cached(0, zoom=1.0)
        if resp is not None and resp.image is not None:
            # use resp.image
            pass
    """

    render_ready = Signal(int, int)  # page_num, request_id

    def __init__(
        self, max_cache: int = 10, pool: Optional[QThreadPool] = None
    ) -> None:
        """Initialise the background renderer.

        Parameters
        ----------
        max_cache : int
            Maximum number of ``RenderResponse`` entries to keep in the
            LRU cache.  Sioyek's ``NUM_CACHED_PAGES`` defaults to 5; we
            use 10 as a sensible default for modern workstations.
        pool : Optional[QThreadPool]
            渲染任务线程池；``None`` 用 ``QThreadPool.globalInstance()``，
            可注入私有池（测试隔离 / 嵌入式场景）。
        """
        super().__init__()
        self._max_cache: int = max_cache
        self._lock: threading.Lock = threading.Lock()
        self._request_id_counter: int = 0

        # LRU cache: OrderedDict preserves insertion order.  When an
        # entry is accessed we ``move_to_end()`` it; eviction pops from
        # the front (FIFO = least-recently-used).
        self._cache: OrderedDict[int, RenderResponse] = OrderedDict()

        # Tasks that have been submitted but have not yet completed.
        self._pending: List[_RenderTask] = []

        # 受锁的 fitz.Document 复用池：避免每页重复 fitz.open，同时保证
        # 每个 Document 实例同一时刻只被一个工作线程独占访问；cancel_all()
        # 时立即关闭空闲句柄并使在途句柄归还时自动关闭。
        self._doc_pool_lock: threading.Lock = threading.Lock()
        self._doc_pool: Dict[str, List[fitz.Document]] = {}
        self._doc_generation: int = 0

        # 默认使用全局线程池；允许注入私有池（测试隔离 / 嵌入式场景）。
        self._pool: QThreadPool = pool if pool is not None else thread_pools.pool("decode")

    def _acquire_doc(self, path: str) -> tuple[Optional[fitz.Document], int]:
        """从文档复用池借出一个独占 fitz.Document，池空时新开一个。"""
        with self._doc_pool_lock:
            gen = self._doc_generation
            bucket = self._doc_pool.get(path)
            if bucket:
                return bucket.pop(), gen
        try:
            return fitz.open(path), gen
        except Exception:
            return None, gen

    def _release_doc(self, path: str, doc: fitz.Document, gen: int) -> None:
        """归还 fitz.Document 到复用池；若池已过期或满载则直接关闭。"""
        should_close = False
        with self._doc_pool_lock:
            if gen != self._doc_generation:
                should_close = True
            else:
                bucket = self._doc_pool.setdefault(path, [])
                if len(bucket) < _MAX_POOLED_DOCS_PER_PATH:
                    bucket.append(doc)
                else:
                    should_close = True
        if should_close:
            try:
                doc.close()
            except Exception as exc:
                debug(f"关闭 PDF 文档失败：{exc}")

    def _close_pooled_docs(self) -> None:
        """递增代数并关闭所有空闲池中文档句柄。"""
        docs_to_close: List[fitz.Document] = []
        with self._doc_pool_lock:
            self._doc_generation += 1
            for bucket in self._doc_pool.values():
                docs_to_close.extend(bucket)
            self._doc_pool.clear()
        for doc in docs_to_close:
            try:
                doc.close()
            except Exception as exc:
                debug(f"关闭缓存 PDF 文档失败：{exc}")

    # ── Public API ─────────────────────────────────────────────────────

    def submit(
        self,
        path: str,
        page: int,
        zoom: float,
        dpr: float = 1.0,
    ) -> int:
        """Submit a page-render request to the background thread pool.

        Behaviour matches sioyek's ``PdfRenderer::add_request()``:

        1. Creates a ``RenderRequest`` with a unique ID.
        2. Cancels any stale (previously-submitted) tasks for the same
           ``(path, page)`` — only the latest request matters (latest
           request wins).
        3. Adds the new task to the pending queue.
        4. Starts the task via ``QThreadPool``.

        Parameters
        ----------
        path : str
            PDF file path.
        page : int
            Zero-based page index.
        zoom : float
            Zoom factor (1.0 = 72 DPI).
        dpr : float
            Device-pixel ratio (default 1.0).  Pass
            ``widget.devicePixelRatio()`` for HiDPI displays.

        Returns
        -------
        int
            The unique ``request_id`` assigned to this request.
        """
        with self._lock:
            self._request_id_counter += 1
            request = RenderRequest(
                path=path,
                page=page,
                zoom=zoom,
                dpr=dpr,
                request_id=self._request_id_counter,
            )

            # Cancel stale tasks for the same (path, page) — only the
            # latest request wins, regardless of zoom level.
            stale: List[_RenderTask] = [
                t
                for t in self._pending
                if t._request.path == path and t._request.page == page
            ]
            for task in stale:
                task.cancel()
            self._pending = [t for t in self._pending if t not in stale]

            task = _RenderTask(
                request,
                self._on_render_complete,
                acquire_doc=self._acquire_doc,
                release_doc=self._release_doc,
            )
            self._pending.append(task)

        self._pool.start(task)
        return request.request_id

    def find_cached(
        self,
        page: int,
        zoom: float,
        *,
        path: Optional[str] = None,
        dpr: Optional[float] = None,
    ) -> Optional[RenderResponse]:
        """Look up a cached render response.

        Validates ``path`` and ``dpr`` when provided so switching documents
        or monitors with different DPI never serves stale bitmaps.
        """
        def _matches_context(resp: RenderResponse) -> bool:
            if path is not None and resp.request.path != path:
                return False
            if dpr is not None and abs(resp.request.dpr - dpr) > 1e-3:
                return False
            return True

        with self._lock:
            # 1. Exact (page, zoom, path, dpr) match
            for req_id, resp in reversed(self._cache.items()):
                if (
                    resp.request.page == page
                    and abs(resp.request.zoom - zoom) < 1e-6
                    and _matches_context(resp)
                ):
                    resp.timestamp = time.monotonic_ns()
                    self._cache.move_to_end(req_id)
                    return resp

            # 2. Closest-zoom fallback with zoom-gate
            best_key: Optional[int] = None
            best_resp: Optional[RenderResponse] = None
            best_diff: float = float("inf")

            for req_id, resp in self._cache.items():
                if (
                    resp.request.page == page
                    and resp.image is not None
                    and _matches_context(resp)
                ):
                    diff: float = abs(resp.request.zoom - zoom)
                    if diff < best_diff:
                        best_diff = diff
                        best_key = req_id
                        best_resp = resp

            # Zoom-gate: reject if the closest zoom differs by >20 %
            if best_resp is not None and best_key is not None:
                MAX_ZOOM_DIFF_RATIO: float = 0.20
                if best_diff / max(zoom, 0.01) > MAX_ZOOM_DIFF_RATIO:
                    return None
                best_resp.timestamp = time.monotonic_ns()
                self._cache.move_to_end(best_key)

            return best_resp

    def cancel_all(self) -> None:
        """Cancel all pending requests, clear the cache, and close pooled docs."""
        with self._lock:
            for task in self._pending:
                task.cancel()
            self._pending.clear()
            self._cache.clear()
        self._close_pooled_docs()

    def clear_cache(self) -> None:
        """Clear the LRU cache without cancelling pending requests.

        Equivalent to sioyek's ``delete_old_pages()`` with
        ``force_all=true`` but without affecting the pending queue.

        Render tasks that are already running will still store their
        results in the cache when they complete.
        """
        with self._lock:
            self._cache.clear()

    def is_busy(self) -> bool:
        """Check whether the renderer has pending work.

        Returns
        -------
        bool
            ``True`` if there are queued requests or active pool
            threads.
        """
        with self._lock:
            if self._pending:
                return True
        return self._pool.activeThreadCount() > 0

    def pending_count(self) -> int:
        """Return the number of not-yet-completed render tasks.

        Returns
        -------
        int
            Number of tasks that have been submitted but have not yet
            finished rendering (includes both queued and currently
            running tasks).
        """
        with self._lock:
            return len(self._pending)

    # ── Internal helpers ───────────────────────────────────────────────

    def _on_render_complete(
        self,
        request: RenderRequest,
        image: Optional[QImage],
    ) -> None:
        """Callback invoked by ``_RenderTask`` when rendering finishes.

        Stores the result in the LRU cache (only if rendering
        succeeded), removes the task from the pending list, evicts old
        entries if the cache exceeds capacity, and emits
        ``render_ready``.

        Parameters
        ----------
        request : RenderRequest
            The original request that has finished.
        image : QImage | None
            The rendered image, or ``None`` on failure or cancellation.
        """
        now: int = time.monotonic_ns()

        with self._lock:
            # Remove the task from the pending list.
            self._pending = [
                t
                for t in self._pending
                if t._request.request_id != request.request_id
            ]

            # Only cache successful renders.
            if image is not None:
                response = RenderResponse(
                    request=request,
                    image=image,
                    timestamp=now,
                    pending=False,
                    invalid=False,
                )
                self._cache[request.request_id] = response
                self._evict_lru()

        # Emit the signal *outside* the lock to avoid potential
        # deadlocks if a connected slot calls back into us.
        #
        # Because ``PdfBackgroundRenderer`` is a ``QObject`` created on
        # the main thread, and this callback runs on a pool thread,
        # Qt's auto-connection mechanism delivers the signal as a
        # queued connection (slot executes on the main thread's event
        # loop).
        self.render_ready.emit(request.page, request.request_id)

    def _evict_lru(self) -> None:
        """Evict the oldest entries when the cache exceeds ``_max_cache``.

        Must be called with ``self._lock`` held.  Removes entries with
        the smallest access timestamp until the cache is within the
        capacity limit.  ``OrderedDict`` preserves insertion order —
        ``popitem(last=False)`` removes the first (oldest) entry.
        """
        while len(self._cache) > self._max_cache:
            self._cache.popitem(last=False)
