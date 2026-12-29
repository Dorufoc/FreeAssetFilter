#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段 5（内存泄露清零、生命周期治理与安全纵深加固）专项回归测试。"""

from __future__ import annotations

import urllib.request
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PySide6.QtCore import Qt


def test_memory_budget_tiers_preserve_compact_frame_cache_groups() -> None:
    """MemoryBudget 档位不应将 MAX_FRAME_CACHE_GROUPS 覆盖回 128/192。"""
    from sopeek.core.memory_budget import TIERS

    assert TIERS["low"].frame_cache_groups <= 16
    assert TIERS["balanced"].frame_cache_groups == 16
    assert TIERS["high"].frame_cache_groups <= 32


def test_thumbnail_manager_release_caches_clears_rust_bridge_cache() -> None:
    """ThumbnailManager.release_caches() 必须同步释放 200~320 MiB 的 Rust 原生缓存。"""
    from sopeek.core.managers.thumbnail_manager import ThumbnailManager

    mgr = ThumbnailManager()
    fake_bridge = MagicMock()
    mgr._rust_bridge = fake_bridge
    mgr.release_caches()
    fake_bridge.clear_cache.assert_called_once()


def test_file_card_delegate_info_cache_is_bounded(qapp) -> None:
    """FileCardDelegate._info_cache 必须有界，防止大目录滚动钉死数千张 QPixmap。"""
    from sopeek.ui.components.file_card_delegate import FileCardDelegate

    delegate = FileCardDelegate()
    delegate._get_file_info = lambda idx: {"row": idx.row()}
    for row in range(400):
        fake_idx = MagicMock()
        fake_idx.row.return_value = row
        delegate._cached_file_info(fake_idx)
    assert len(delegate._info_cache) <= 256


def test_ai_redirect_handler_blocks_https_downgrade_and_strips_cross_origin_key() -> None:
    """AI 重定向必须阻止 https->http 降级并在跨源跳转时剥离 x-api-key。"""
    from sopeek.services.ai.models import AIProtocolError
    from sopeek.services.ai.transport import _SafeHTTPRedirectHandler

    handler = _SafeHTTPRedirectHandler()
    req = urllib.request.Request(
        "https://api.example.com/v1/messages",
        headers={"x-api-key": "sk-secret", "Authorization": "Bearer tok"},
    )
    with pytest.raises(AIProtocolError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://api.example.com/v1/messages")

    redirected = handler.redirect_request(
        req, None, 302, "Found", {}, "https://other.example.net/v1/messages"
    )
    assert redirected is not None
    lowered = {k.lower() for k in redirected.headers} | {
        k.lower() for k in redirected.unredirected_hdrs
    }
    assert "x-api-key" not in lowered
    assert "authorization" not in lowered


def test_ai_tool_approval_labels_enforce_plain_text(qapp) -> None:
    """AI 工具审批卡片 QLabel 必须设 Qt.PlainText，防止提示词注入富文本欺骗。"""
    from PySide6.QtWidgets import QLabel

    from sopeek.ui.components.styled_ai_chat import StyledAIToolApproval

    card = StyledAIToolApproval("call_1", "<b>evil</b>", '<img src="file://attacker/x.png">')
    try:
        labels = card.findChildren(QLabel)
        assert len(labels) >= 2
        for lbl in labels:
            assert lbl.textFormat() == Qt.PlainText
    finally:
        card.deleteLater()


def test_py7z_password_inserted_before_double_dash() -> None:
    """py7z_core 必须把 -p{password} 插在 -- 之前，否则带密码选择性解压失败。"""
    from sopeek.core.native.bridges.py7z_core import Py7zCore

    core = object.__new__(Py7zCore)
    core._7z_exe_path = "7z.exe"
    core._command_timeout = 10

    captured_cmd: list[str] = []

    def fake_run(cmd, **_kwargs):
        captured_cmd.extend(cmd)
        return MagicMock(returncode=0, stdout="", stderr="")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "sopeek.core.native.bridges.py7z_core.run_with_limited_output",
            fake_run,
        )
        core._run_7z_command(
            ["x", "a.7z", "-oout", "--", "secret.txt"], password="mypwd"
        )

    assert "-pmypwd" in captured_cmd
    assert captured_cmd.index("-pmypwd") < captured_cmd.index("--")


def test_subprocess_cancelled_error_redacts_arguments() -> None:
    """SubprocessCancelled 不得把命令行参数（含 -p<password>）原样拼进异常文本。"""
    from sopeek.utils.subprocess_utils import SubprocessCancelled, _wait_with_cancel

    fake_proc = MagicMock()
    fake_proc.args = ["7z.exe", "x", "-pSUPER_SECRET_PWD", "a.7z"]
    fake_proc.poll.return_value = 0

    with pytest.raises(SubprocessCancelled) as exc_info:
        _wait_with_cancel(
            fake_proc, timeout=5.0, should_stop=lambda: True, poll_interval=0.05
        )

    assert "SUPER_SECRET_PWD" not in str(exc_info.value)


def test_storage_layout_is_within_uses_realpath(tmp_path: Path) -> None:
    """storage_layout._is_within 必须能正确判定包含与越界路径。"""
    from sopeek.storage_layout import _is_within

    base = tmp_path / "base"
    base.mkdir()
    inside = base / "sub" / "file.txt"
    outside = tmp_path / "base_evil" / "file.txt"
    assert _is_within(inside, base) is True
    assert _is_within(outside, base) is False
