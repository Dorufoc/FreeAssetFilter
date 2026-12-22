"""针对主线程卡顿、内存/OOM、安全与稳定性 20+ 项缺陷修复的回归单元测试。"""

from __future__ import annotations

import ctypes
import io
import json
import os
import threading
import time
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest


# ── 1. 主线程卡顿 ──────────────────────────────────────────────────────────


def test_file_info_cache_uses_memory_and_debounced_flush(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sopeek.services import file_info_service as fis

    target = tmp_path / "sample.txt"
    target.write_text("hello", encoding="utf-8")
    cache_file = tmp_path / "cache.json"

    fis.write_cached(str(target), details=[("行数", "1")], cache_path=str(cache_file))
    # 立即从内存缓存可读，无需等待磁盘落盘
    cached = fis.read_cached(str(target), cache_path=str(cache_file))
    assert cached is not None
    assert cached["details"] == [["行数", "1"]]

    # 强制落盘后磁盘文件存在且内容一致
    fis.flush_cache(str(cache_file))
    assert cache_file.exists()
    data = json.loads(cache_file.read_text(encoding="utf-8"))
    assert data["version"] == fis.CACHE_VERSION

    # 再次读取命中内存缓存，不再调用 json.load
    def _no_disk_load(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("命中内存缓存时不应重复读取磁盘 JSON")

    monkeypatch.setattr(fis.json, "load", _no_disk_load)
    cached_again = fis.read_cached(str(target), cache_path=str(cache_file))
    assert cached_again is not None
    assert cached_again["details"] == [["行数", "1"]]


def test_file_info_collect_light_rows_non_blocking_video_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sopeek.services import file_info_service as fis

    video = tmp_path / "clip.mp4"
    video.write_bytes(b"fake-mp4")

    called_async: list[str] = []
    monkeypatch.setattr(fis, "probe_media_async", lambda p, cb=None: called_async.append(p))
    monkeypatch.setattr(
        fis,
        "_media_probe",
        lambda p: (_ for _ in ()).throw(AssertionError("UI 线程不应同步启动 ffprobe")),
    )

    rows = fis.collect_light_rows(
        {"path": str(video), "suffix": "mp4", "is_dir": False},
        allow_blocking_probe=False,
    )
    assert called_async == [str(video)]
    assert any(label == "画面信息" for label, _ in rows)


def test_office_preview_runner_stops_suppressor_immediately_on_opened(
    qapp: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sopeek.services import office_preview_runner as opr

    stopped_calls: list[bool] = []

    class _FakeSuppressor(opr._FrameSuppressor):
        def __init__(self) -> None:
            pass

        def is_alive(self) -> bool:
            return True

        def start(self) -> None:
            pass

        def stop(self, *, wait: bool = True) -> None:
            stopped_calls.append(wait)

    runner = opr.OfficePreviewRunner(service=MagicMock())
    try:
        runner._suppressor = _FakeSuppressor()  # type: ignore[assignment]
        received: list[tuple[int, str]] = []
        runner.opened.connect(lambda t, e: received.append((t, e)))
        runner._on_worker_opened(42, "")
        assert stopped_calls == [False]
        assert runner._suppressor is None
        assert received == [(42, "")]
    finally:
        runner.shutdown(500)


def test_staging_pool_service_normcase_and_o1_index() -> None:
    from sopeek.services.staging_pool_service import StagingPoolService

    svc = StagingPoolService()
    svc.clear()
    try:
        assert svc.add_item({"path": r"C:\Temp\Photo.JPG", "name": "Photo.JPG"}) is True
        # Windows 大小写不同视为重复
        assert svc.add_item({"path": r"c:\temp\photo.jpg", "name": "photo.jpg"}) is False
        assert svc.has_path(r"C:\TEMP\PHOTO.JPG") is True
        assert svc.get_item_by_path(r"c:\temp\photo.jpg") is not None

        for i in range(500):
            assert svc.add_item({"path": rf"C:\Temp\file_{i}.png", "name": f"file_{i}.png"}) is True
        assert len(svc.get_items()) == 501

        removed = svc.remove_item(r"c:\temp\photo.jpg")
        assert removed is not None
        assert svc.has_path(r"C:\Temp\Photo.JPG") is False
    finally:
        svc.clear()


def test_ai_worker_coalesces_tokens() -> None:
    from sopeek.services.ai.models import StreamEvent
    from sopeek.services.ai.worker import AIWorker

    class _FakeAgent:
        def stream(self, messages: Any, **kwargs: Any):
            for ch in ["你", "好", "，", "世", "界", "！"]:
                yield StreamEvent("text", text=ch)
            yield StreamEvent("done", data={"finish_reason": "stop"})

    worker = AIWorker(_FakeAgent(), [], coalesce_interval_s=0.05)  # type: ignore[arg-type]
    emitted: list[StreamEvent] = []
    worker.signals.event.connect(emitted.append)
    worker.run()

    text_events = [e for e in emitted if e.kind == "text"]
    assert len(text_events) == 1
    assert text_events[0].text == "你好，世界！"
    assert emitted[-1].kind == "done"


def test_pdf_document_view_caches_words_json(monkeypatch: pytest.MonkeyPatch) -> None:
    from sopeek.services import pdf_document_view as pdv

    class _FakeDoc:
        page_widths = [600.0]
        page_heights = [800.0]
        accum_page_heights = [800.0]

        def page_count(self) -> int:
            return 1

        def get_text_words(self, page: int):
            return [(10.0, 10.0, 50.0, 25.0, "Hello", 0, 0, 0)]

    view = pdv.PdfDocumentView(_FakeDoc())
    captured_texts: list[str] = []

    class _FakeBridge:
        def pdf_select_indices(self, words_json_text: str, selection_text: str):
            captured_texts.append(words_json_text)
            return [0]

    monkeypatch.setattr(
        "sopeek.core.native.bridges.spk_core_bridge.get_spk_core_bridge",
        lambda: _FakeBridge(),
    )

    dumps_calls = 0
    real_dumps = pdv.json.dumps

    def _counting_dumps(obj: Any, *args: Any, **kwargs: Any) -> str:
        nonlocal dumps_calls
        if isinstance(obj, list):
            dumps_calls += 1
        return real_dumps(obj, *args, **kwargs)

    monkeypatch.setattr(pdv.json, "dumps", _counting_dumps)

    assert view.get_text_selection(0.0, 0.0, 100.0, 40.0) == "Hello"
    assert view.get_text_selection(0.0, 0.0, 120.0, 40.0) == "Hello"
    assert view.get_text_selection(0.0, 0.0, 140.0, 40.0) == "Hello"
    # 词表列表只在首帧序列化一次，后续拖选命中缓存
    assert dumps_calls == 1
    assert len(captured_texts) == 3
    assert captured_texts[0] == captured_texts[1] == captured_texts[2]


def test_styled_player_bar_uses_frame_paced_timer(qapp: Any) -> None:
    from PySide6.QtWidgets import QWidget

    from sopeek.ui.components.styled_player_bar import (
        StyledPlayerBar,
        _FramePacedTimer,
        _HoverFader,
    )

    w = QWidget()
    fader = _HoverFader(w)
    assert isinstance(fader._timer, _FramePacedTimer)

    bar = StyledPlayerBar()
    assert isinstance(bar._smooth_timer, _FramePacedTimer)
    bar.deleteLater()
    w.deleteLater()


# ── 2. 内存 / OOM ──────────────────────────────────────────────────────────


def test_pdf_renderer_clamps_pixels_and_checks_path_dpr() -> None:
    from PySide6.QtGui import QImage

    from sopeek.services.pdf_renderer import (
        PdfBackgroundRenderer,
        RenderRequest,
        RenderResponse,
        _MAX_RENDER_PIXELS,
        _MAX_RENDER_SIDE,
        _RenderTask,
    )

    # A4 595x842 @ 10x zoom * 2 dpr = 11900x16840 (200M px!) -> 必须钳位
    scale = _RenderTask._clamped_scale(595.0, 842.0, 20.0)
    out_w = 595.0 * scale
    out_h = 842.0 * scale
    assert out_w * out_h <= _MAX_RENDER_PIXELS + 1000
    assert max(out_w, out_h) <= _MAX_RENDER_SIDE + 1

    renderer = PdfBackgroundRenderer(max_cache=5)
    img = QImage(10, 10, QImage.Format.Format_RGB888)
    req = RenderRequest(path="a.pdf", page=0, zoom=1.5, dpr=2.0, request_id=1)
    renderer._cache[1] = RenderResponse(request=req, image=img, pending=False)

    assert renderer.find_cached(0, 1.5, path="a.pdf", dpr=2.0) is not None
    assert renderer.find_cached(0, 1.5, path="b.pdf", dpr=2.0) is None
    assert renderer.find_cached(0, 1.5, path="a.pdf", dpr=1.0) is None


def test_image_decoder_size_precheck_and_pil_to_qimage(qapp: Any) -> None:
    from PIL import Image

    from sopeek.services.image_decoder_service import ImageDecoderService

    bounded = ImageDecoderService._compute_bounded_size(20000, 15000)
    assert bounded is not None
    assert bounded[0] * bounded[1] <= ImageDecoderService._MAX_DECODE_PIXELS
    assert max(bounded) <= ImageDecoderService._MAX_IMAGE_DIMENSION

    assert ImageDecoderService._compute_bounded_size(1920, 1080) is None

    rgb = Image.new("RGB", (13, 7), (10, 20, 30))
    qrgb = ImageDecoderService._pil_to_qimage(rgb)
    assert qrgb is not None and not qrgb.isNull()
    assert qrgb.width() == 13 and qrgb.height() == 7

    rgba = Image.new("RGBA", (16, 8), (10, 20, 30, 128))
    qrgba = ImageDecoderService._pil_to_qimage(rgba)
    assert qrgba is not None and not qrgba.isNull()
    assert qrgba.width() == 16 and qrgba.height() == 8


def test_ai_context_checks_size_before_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sopeek.services.ai.context import AIFileContextService

    img = tmp_path / "huge.png"
    img.write_bytes(b"x" * 200)
    svc = AIFileContextService()

    def _forbid_read_bytes(self: Path) -> bytes:
        raise AssertionError("超限前不应调用 read_bytes()")

    monkeypatch.setattr(Path, "read_bytes", _forbid_read_bytes)
    with pytest.raises(ValueError, match="超过大小限制"):
        svc.image_content_part(str(img), max_bytes=100)


def test_office_converter_rejects_pptx_zip_bomb(tmp_path: Path) -> None:
    from sopeek.services.office_converter import OfficeConverter

    bomb = tmp_path / "bomb.pptx"
    # 写入高压缩比 17 MiB 全零 XML
    with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ppt/presentation.xml", b" " * (17 * 1024 * 1024))

    assert OfficeConverter._pptx_slide_count(str(bomb)) is None


# ── 3. 安全 ────────────────────────────────────────────────────────────────


def test_ai_transport_blocks_file_scheme() -> None:
    from sopeek.services.ai.models import AIAccountConfig, AIProtocolError, AIProvider
    from sopeek.services.ai.transport import HTTPTransport

    acc = AIAccountConfig("id", "name", AIProvider.OPENAI, "file:///C:/Windows", "gpt", "k")
    transport = HTTPTransport(acc)
    with pytest.raises(AIProtocolError):
        list(transport.post_stream("file:///C:/Windows/win.ini", {}, b""))
    with pytest.raises(AIProtocolError):
        transport.get_json("file:///C:/Windows/win.ini", {})
    with pytest.raises(AIProtocolError):
        transport.request_json("GET", "ftp://example.com/a", {})


def test_update_service_blocks_untrusted_urls() -> None:
    from sopeek.services import update_service

    assert update_service._fetch_text("file:///C:/Windows/win.ini") is None
    assert update_service._fetch_text("https://evil.example/SHA256SUMS.txt") is None
    assert update_service._probe_remote_size("file:///C:/Windows/win.ini") == 0
    assert update_service._probe_remote_size("http://github.com/a/b.exe") == 0
    assert update_service._probe_remote_size("https://evil.example/a/b.exe") == 0


def test_installer_launcher_cwd_and_safe_delete_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sopeek.services import installer_launcher as il

    dl_root = tmp_path / "download"
    dl_root.mkdir()
    outside = tmp_path / "outside.exe"
    outside.write_bytes(b"keep-me")

    monkeypatch.setattr(il, "_download_root", lambda: dl_root)
    il._safe_delete(outside)
    assert outside.exists(), "越界文件绝不能被 _safe_delete 删除"

    cwd = il._safe_working_dir()
    assert Path(cwd).resolve() != dl_root.resolve()


def test_update_pending_rejects_plaintext_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name != "nt":
        pytest.skip("DPAPI 仅在 Windows 可用")
    from sopeek.services import update_pending as up

    pending_file = tmp_path / "pending_update.json"
    dl_root = tmp_path / "download"
    dl_root.mkdir()
    inst = dl_root / "Sopeek-9.9.9-windows-x64.exe"
    inst.write_bytes(b"fake-exe")

    monkeypatch.setattr(up, "pending_update_path", lambda: pending_file)
    monkeypatch.setattr(up, "_download_root", lambda: dl_root)
    monkeypatch.setattr(up, "get_local_version", lambda: "1.0.0")

    # 伪造明文 JSON 尝试注入
    pending_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "installer_path": str(inst),
                "sha256": "a" * 64,
                "size": inst.stat().st_size,
                "version": "9.9.9",
                "tag": "v9.9.9",
                "from_version": "1.0.0",
                "created_at": time.time(),
            }
        ),
        encoding="utf-8",
    )
    assert up.read_pending_update() is None
    assert not pending_file.exists()


def test_office_converter_cleanup_does_not_delete_sibling_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sopeek.services import office_converter as oc

    office_root = tmp_path / "office"
    office_root.mkdir()
    sibling = tmp_path / "office_backup"
    sibling.mkdir()
    victim = sibling / "important.pdf"
    victim.write_bytes(b"important")

    monkeypatch.setattr(oc, "_office_temp_root", lambda: office_root)
    oc._cleanup_temp_artifact(victim)
    assert victim.exists()
    assert sibling.exists()


def test_office_converter_fallback_dispatch_does_not_hide_or_quit() -> None:
    from sopeek.services.office_converter import OfficeConverter

    class _FakeApp:
        def __init__(self) -> None:
            self.Visible = True
            self.DisplayAlerts = True
            self.AutomationSecurity = 1
            self.quit_called = False

        def Quit(self) -> None:
            self.quit_called = True

    app = _FakeApp()

    class _FakeClient:
        def DispatchEx(self, prog_id: str) -> Any:
            raise RuntimeError("DispatchEx unsupported")

        def Dispatch(self, prog_id: str) -> Any:
            return app

    dispatched, owned = OfficeConverter._dispatch_office_app_with_ownership(
        _FakeClient(), "Word.Application"
    )
    assert dispatched is app
    assert owned is False

    OfficeConverter._configure_office_app(app, "docx", owned=False)
    assert app.Visible is True


# ── 4. 稳定性 ──────────────────────────────────────────────────────────────


def test_sse_parser_handles_split_utf8_crlf_and_buffer_limit() -> None:
    from sopeek.services.ai.models import AIProtocolError
    from sopeek.services.ai.protocols import OpenAICompatibleAdapter

    adapter = OpenAICompatibleAdapter()
    payload = 'data: {"choices":[{"delta":{"content":"你好世界"}}]}\r\n\r\ndata: [DONE]\r\n\r\n'.encode("utf-8")
    # 故意在中文 UTF-8 3 字节字符中间切断
    split_pos = payload.index("你".encode("utf-8")) + 1
    chunks = [payload[:split_pos], payload[split_pos:]]

    events = list(adapter.parse_stream(chunks))
    assert any(e.kind == "text" and e.text == "你好世界" for e in events)
    assert any(e.kind == "done" for e in events)

    # 超过缓冲上限应抛出 AIProtocolError
    huge = [b"data: " + (b"a" * (5 * 1024 * 1024))]
    with pytest.raises(AIProtocolError, match="缓冲超限"):
        list(adapter.parse_stream(huge))


def test_config_store_skips_corrupted_account_and_declares_dpapi_argtypes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name != "nt":
        pytest.skip("DPAPI 仅在 Windows 可用")
    from sopeek.services.ai.config_store import AIConfigStore, _dpapi_functions
    from sopeek.services.ai.models import AIAccountConfig, AIProvider

    protect, unprotect, local_free = _dpapi_functions()
    assert protect.argtypes is not None and len(protect.argtypes) == 7
    assert unprotect.argtypes is not None and len(unprotect.argtypes) == 7
    assert local_free.argtypes == [ctypes.wintypes.HLOCAL]

    store_path = tmp_path / "ai_accounts.json"
    store = AIConfigStore(str(store_path))
    good = AIAccountConfig("ok-1", "Good", AIProvider.OPENAI, "https://api.openai.com/v1", "gpt-4o", "sk-secret")
    store.save([good], current="ok-1")

    # 注入一个损坏账号到 JSON 中
    data = json.loads(store_path.read_text(encoding="utf-8"))
    data["accounts"].insert(
        0,
        {
            "account_id": "bad-1",
            "name": "Bad",
            "provider": "openai",
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o",
            "api_key": "!!!not-valid-dpapi!!!",
        },
    )
    store_path.write_text(json.dumps(data), encoding="utf-8")

    accounts = store.accounts()
    assert len(accounts) == 1
    assert accounts[0].account_id == "ok-1"
    assert accounts[0].api_key == "sk-secret"


def test_music_spectrum_closes_mmap_on_shape_mismatch(tmp_path: Path) -> None:
    from sopeek.services.music_spectrum_service import (
        BAND_COUNT,
        CACHE_VERSION,
        FRAME_RATE,
        MusicSpectrumService,
    )

    svc = MusicSpectrumService(cache_dir=tmp_path)
    file_hash = "deadbeef" * 8
    npy_path, meta_path = svc.cache_entry(file_hash)
    np.save(str(npy_path), np.zeros((10, BAND_COUNT), dtype=np.float32))
    meta_path.write_text(
        json.dumps(
            {
                "version": CACHE_VERSION,
                "frame_rate": FRAME_RATE,
                "band_count": BAND_COUNT,
                "frame_count": 99,  # 故意与数组行数不匹配
            }
        ),
        encoding="utf-8",
    )

    assert svc.load_cached(file_hash) is None
    # 若 mmap 未关闭，Windows 上无法删除/覆盖该 .npy 文件
    npy_path.unlink()
    assert not npy_path.exists()


def test_image_decode_worker_timer_parent_and_no_signal_after_cancel(qapp: Any) -> None:
    from sopeek.services.image_decode_worker import ImageDecodeWorker

    gate = threading.Event()

    def _slow_decode(path: str):
        gate.wait(2.0)
        return True, None

    worker = ImageDecodeWorker("dummy.cr2", decoder=_slow_decode)
    failed_msgs: list[str] = []
    worker.failed.connect(failed_msgs.append)
    worker.start_with_timeout()
    try:
        assert worker._timeout_timer is not None
        assert worker._timeout_timer.parent() is worker
        worker.request_cancel()
        # 取消后即便超时回调被触发，也不应发射 failed 信号
        worker._on_timeout()
        assert failed_msgs == []
    finally:
        gate.set()
        worker.wait(2000)
