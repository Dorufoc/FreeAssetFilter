#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sopeek v1.0

Copyright (c) 2026 Dorufoc <dorufoc@outlook.com>

协议说明：本软件基于 AGPL-3.0 协议开源
1. 个人非商业使用：需保留本注释及开发者署名；

项目地址：https://github.com/Dorufoc/Sopeek
许可协议：https://github.com/Dorufoc/Sopeek/blob/main/LICENSE

媒体元数据提取服务
负责从各类媒体文件中提取元数据（封面、音频标签、编码参数等），
将提取逻辑与 UI 组件解耦以便复用和测试。
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

# 可选依赖：mutagen 未安装时静默降级
try:
    from mutagen import File as mutagen_file
except ImportError:
    mutagen_file = None

from sopeek.services.base import BaseService


class MediaMetadataService(BaseService):
    """媒体元数据提取服务。

    纯数据提取，不含任何 UI 逻辑。支持音频封面、标签与编码参数等
    元数据的提取。

    使用方式::

        svc = MediaMetadataService()
        svc.initialize()

        cover = svc.extract_audio_cover("song.mp3")
        meta = svc.extract_audio_metadata("song.mp3")

        svc.dispose()
    """

    # ── BaseService 生命周期 ────────────────────────────────────────

    def _do_initialize(self) -> None:
        """初始化服务（无资源需要分配）。"""
        pass

    def _do_dispose(self) -> None:
        """释放服务资源（无资源需要清理）。"""
        pass

    # ── 公开 API ────────────────────────────────────────────────────

    def extract_audio_cover(self, file_path: str) -> Optional[bytes]:
        """从音频文件中提取封面图像数据。

        内部复用 :meth:`extract_audio_metadata` 的单次 mutagen 打开结果，
        不再独立二次打开文件（todo-30 单次打开优化）。

        Args:
            file_path: 音频文件路径。

        Returns:
            封面图像的二进制数据（JPEG/PNG），无封面或失败时返回 None。
        """
        meta: Optional[Dict[str, Any]] = self.extract_audio_metadata(file_path)
        if meta is None:
            return None
        return meta.get("cover_data")

    def extract_audio_metadata(self, file_path: str) -> Optional[Dict[str, Any]]:
        """单次 mutagen 打开同时提取标签、封面与编码参数（todo-30）。

        原 ``extract_audio_tags``（标签）与 ``extract_audio_cover``（封面）
        各调一次 ``mutagen_file``，共两次打开同一文件；本方法把二者连同
        媒体字段（时长/比特率/声道/采样率/格式）合并为**单次打开**，供 UI
        后台任务一次取全，杜绝重复解析文件头。

        Args:
            file_path: 音频文件路径。

        Returns:
            dict：固定 schema —— ``title``/``artist``/``album``/``cover_data``
            （与 :meth:`extract_audio_tags` 一致），外加 ``duration``/
            ``duration_str``/``bitrate``/``bitrate_str``/``channels``/
            ``sample_rate``/``audio_format``（缺失时为 None/空字符串）。
            文件不存在时返回 ``None``；解析失败或缺少 mutagen 时返回空 schema。
        """
        if not os.path.isfile(file_path):
            return None

        empty_schema: Dict[str, Any] = {
            "title": "",
            "artist": "",
            "album": "",
            "cover_data": None,
            "duration": None,
            "duration_str": "",
            "bitrate": None,
            "bitrate_str": "",
            "channels": None,
            "sample_rate": None,
            "audio_format": "",
        }
        if not mutagen_file:
            return empty_schema

        try:
            # 唯一一次 mutagen 打开：同时服务标签、封面与编码参数三组字段
            audio = mutagen_file(file_path)
            if audio is None:
                return empty_schema

            result: Dict[str, Any] = dict(empty_schema)
            tags = getattr(audio, "tags", None)

            # —— 标签（复刻旧 extract_audio_tags 的键映射）——
            tag_mapping = {
                "title": ["TIT2", "TITLE", "\u00a9nam"],
                "artist": ["TPE1", "ARTIST", "\u00a9ART"],
                "album": ["TALB", "ALBUM", "\u00a9alb"],
            }
            for field, keys in tag_mapping.items():
                for key in keys:
                    raw = self._get_tag_value(tags, key)
                    if raw is not None:
                        value = self._collapse_tag(raw)
                        if value:
                            result[field] = value
                            break

            # —— 封面（复刻旧 extract_audio_cover 的两段查找逻辑）——
            result["cover_data"] = self._extract_cover_from_audio(audio)

            # —— 编码参数 ——
            if hasattr(audio, 'info'):
                audio_info = audio.info

                if hasattr(audio_info, 'length') and audio_info.length:
                    result["duration"] = float(audio_info.length)
                    result["duration_str"] = self._format_duration(
                        audio_info.length
                    )

                if hasattr(audio_info, 'bitrate') and audio_info.bitrate:
                    result["bitrate"] = int(audio_info.bitrate)
                    result["bitrate_str"] = self._format_bitrate(
                        audio_info.bitrate
                    )

                if hasattr(audio_info, 'channels'):
                    result["channels"] = int(audio_info.channels)

                if hasattr(audio_info, 'sample_rate'):
                    result["sample_rate"] = int(audio_info.sample_rate)

            mime_list = getattr(audio, 'mime', None)
            if mime_list:
                result["audio_format"] = str(mime_list[0])

            return result
        except Exception:  # noqa: BLE001 — 外部库可能抛出任意异常，宽泛捕获以保证健壮性
            return empty_schema

    def extract_audio_tags(self, file_path: str) -> Optional[Dict[str, Any]]:
        """从音频文件中提取常见标签与封面数据。

        返回的字段均为固定 schema，缺失字段使用空字符串填充，以保证 UI
        调用方无需做 ``None`` 检查：

        - ``title``: 曲目名
        - ``artist``: 艺术家
        - ``album``: 专辑名
        - ``cover_data``: 封面图像二进制数据（JPEG/PNG）

        支持的标签映射：

        - **MP3 ID3**: ``TIT2`` / ``TPE1`` / ``TALB``
        - **Vorbis Comment**: ``TITLE`` / ``ARTIST`` / ``ALBUM``
        - **MP4 / M4A**: ``©nam`` / ``©ART`` / ``©alb``

        Args:
            file_path: 音频文件路径。

        Returns:
            包含 ``title`` / ``artist`` / ``album`` / ``cover_data`` 的字典；
            文件不存在时返回 ``None``；解析失败或缺少 mutagen 时返回空 schema。
        """
        # todo-30：复用 extract_audio_metadata 的单次打开结果（封面已并入），
        # 只取标签子集保持旧契约不变；历史两处 mutagen_file 打开合并为一处。
        meta: Optional[Dict[str, Any]] = self.extract_audio_metadata(file_path)
        if meta is None:
            return None
        return {
            key: meta.get(key) for key in ("title", "artist", "album", "cover_data")
        }

    # ── 工具方法 ────────────────────────────────────────────────────

    @staticmethod
    def _format_duration(seconds: float) -> str:
        """将秒数格式化为 ``MM:SS`` 或 ``HH:MM:SS``。"""
        if seconds < 0:
            return "无法获取"
        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        secs = int(seconds % 60)
        if hours > 0:
            return f"{hours:02d}:{minutes:02d}:{secs:02d}"
        return f"{minutes:02d}:{secs:02d}"

    @staticmethod
    def _format_bitrate(bitrate: int) -> str:
        """将 bps 格式化为 Kbps / Mbps。"""
        if bitrate < 0:
            return "无法获取"
        if bitrate < 1000:
            return f"{bitrate} bps"
        if bitrate < 1_000_000:
            return f"{bitrate / 1000:.1f} Kbps"
        return f"{bitrate / 1_000_000:.1f} Mbps"

    # ── 内部辅助 ────────────────────────────────────────────────────

    @staticmethod
    def _get_tag_value(tags: Any, key: str) -> Any:
        """从 tags 对象中安全读取指定 key 的原始值。

        同时兼容 dict 风格的 Vorbis/MP4 tags 和 ID3 风格的 frame 容器。
        """
        if tags is None:
            return None
        try:
            if isinstance(tags, dict):
                return tags.get(key)
            return tags[key]
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _collapse_tag(value: Any) -> str:
        """把标签原始值折叠为单一字符串。

        - ID3 frame 对象会读取其 ``text`` 属性（列表）
        - 列表/元组会按 ``, `` 连接
        - 其它类型按 ``str()`` 转换
        """
        if value is None:
            return ""
        if hasattr(value, "text"):
            value = value.text
        if isinstance(value, (list, tuple)):
            return ", ".join(str(item) for item in value)
        return str(value)

    @staticmethod
    def _extract_cover_from_audio(audio: Any) -> Optional[bytes]:
        """从 mutagen 音频对象中查找封面图像数据。

        与旧 ``extract_audio_cover`` 的两段查找逻辑逐字一致（方法1 按常见
        key 直取，方法2 按魔术字节扫描），供 :meth:`extract_audio_metadata`
        单次打开复用时调用。
        """
        # 方法1: 从 tags 中按常见 key 查找封面数据
        tags = getattr(audio, 'tags', None)
        if tags:
            for key in ('cover', ' Cover', 'APIC:', 'covr', 'albumart'):
                if key in tags:
                    data = tags[key].data
                    if isinstance(data, bytes):
                        return data

        # 方法2: 遍历所有 tag 值，按魔术字节识别图片
        if tags:
            for tag in tags.values():
                if hasattr(tag, 'data') and isinstance(tag.data, bytes):
                    data: bytes = tag.data
                    if len(data) > 10 and MediaMetadataService._looks_like_image(data):
                        return data

        return None

    @staticmethod
    def _looks_like_image(data: bytes) -> bool:
        """通过魔术字节判断是否为常见图像格式。"""
        return (
            len(data) >= 2
            and (
                data[:3] == b'\xff\xd8\xff'   # JPEG
                or data[:4] == b'\x89PNG'     # PNG
                or data[:2] in (b'BM', b'GI', b'CI')  # BMP / GIF / ...
            )
        )
