#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sopeek v1.0

Copyright (c) 2026 Dorufoc <dorufoc@outlook.com>

协议说明：本软件基于 AGPL-3.0 协议开源
1. 个人非商业使用：需保留本注释及开发者署名；

项目地址：https://github.com/Dorufoc/Sopeek
许可协议：https://github.com/Dorufoc/Sopeek/blob/main/LICENSE

7z 压缩包处理核心模块
使用 7z.exe 命令行工具处理所有压缩格式
"""

import os
import subprocess
import re
from datetime import datetime
from typing import List, Dict, Optional, Tuple

from sopeek.utils.app_logger import debug, info, warning, error, exception_details
from sopeek.utils.path_utils import validate_safe_path, contains_injection_chars
from sopeek.utils.perf_metrics import increment_perf_counter, set_perf_metadata, track_perf
from sopeek.utils.subprocess_utils import (
    SubprocessCancelled,
    run_with_limited_output,
)
from sopeek._paths import archive_7z_dir


class Py7zCore:
    """
    7z 压缩包处理核心类
    使用 7z.exe 命令行工具统一处理所有压缩格式
    """

    # 默认命令超时时间（秒）
    DEFAULT_COMMAND_TIMEOUT = 60
    # 解压命令默认超时时间（秒）：大包解压远长于列表；配合 should_stop 取消
    DEFAULT_EXTRACT_TIMEOUT = 1800

    # 安全限制常量
    MAX_ARCHIVE_FILES = 10000  # 压缩包内最大文件数量
    MAX_NESTED_DEPTH = 5       # 嵌套压缩包最大递归深度
    MAX_COMMAND_OUTPUT_BYTES = 8 * 1024 * 1024

    def __init__(self, command_timeout: int = None):
        """
        初始化 7z 核心模块

        Args:
            command_timeout: 命令执行超时时间（秒），默认60秒
        """
        self._7z_exe_path = None
        self._command_timeout = command_timeout or self.DEFAULT_COMMAND_TIMEOUT
        self._find_7z_exe()

    def _get_subprocess_kwargs(self) -> Dict:
        """
        获取适用于当前平台的 subprocess 参数
        在 Windows GUI 打包模式下隐藏控制台窗口，避免调用 7z.exe 时黑框闪烁
        """
        kwargs = {}

        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0

            kwargs["startupinfo"] = startupinfo
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        return kwargs

    def _find_7z_exe(self) -> str:
        """
        查找 7z.exe 的路径

        Returns:
            str: 7z.exe 的完整路径

        Raises:
            FileNotFoundError: 如果找不到 7z.exe
        """
        if self._7z_exe_path and os.path.exists(self._7z_exe_path):
            return self._7z_exe_path

        # 可能的 7z.exe 路径列表
        possible_paths = []

        # 1. 首先检查项目 core/7z 目录
        project_7z_path = str(archive_7z_dir() / "7z.exe")
        possible_paths.append(project_7z_path)

        # 2. 检查系统 PATH 中的 7z
        possible_paths.extend([
            "7z.exe",
            "7z",
        ])

        # 3. 检查常见的 7-Zip 安装路径
        program_files_paths = [
            os.path.expandvars(r"%ProgramFiles%\7-Zip\7z.exe"),
            os.path.expandvars(r"%ProgramFiles(x86)%\7-Zip\7z.exe"),
            r"C:\Program Files\7-Zip\7z.exe",
            r"C:\Program Files (x86)\7-Zip\7z.exe",
        ]
        possible_paths.extend(program_files_paths)

        # 查找第一个存在的路径
        for path in possible_paths:
            try:
                if os.path.exists(path):
                    self._7z_exe_path = path
                    return path
            except Exception:
                continue

        # 如果都找不到，尝试使用 where 命令
        try:
            result = run_with_limited_output(
                ["where", "7z.exe"],
                text=True,
                timeout=5,
                max_stdout_bytes=64 * 1024,
                max_stderr_bytes=64 * 1024,
                **self._get_subprocess_kwargs()
            )
            if result.returncode == 0 and result.stdout.strip():
                path = result.stdout.strip().split('\n')[0].strip()
                if os.path.exists(path):
                    self._7z_exe_path = path
                    return path
        except Exception as exc:
            debug(f"where 7z.exe 探测失败：{exc}")

        error("找不到 7z.exe，请确保 7-Zip 已安装或在项目 core/7z 目录中")
        raise FileNotFoundError("找不到 7z.exe，请确保 7-Zip 已安装")

    def _run_7z_command(
        self,
        args: List[str],
        encoding: str = "utf-8",
        timeout: int = None,
        password: Optional[str] = None,
        should_stop=None,
    ) -> Tuple[int, str, str]:
        """
        运行 7z 命令（带超时控制）

        Args:
            args: 命令参数列表
            encoding: 输出编码
            timeout: 命令执行超时时间（秒），默认使用实例配置
            password: 可选压缩包密码（拼 ``-p`` 参数；含控制字符/注入模式
                时直接拒绝并返回错误）。注意 7z CLI 限制：密码会随命令行
                短暂出现在进程列表中。
            should_stop: 可选取消回调（长耗时解压用；True 时抛
                ``SubprocessCancelled``）

        Returns:
            Tuple[int, str, str]: (返回码, 标准输出, 标准错误)

        Raises:
            SubprocessCancelled: ``should_stop`` 命中时（调用方处理取消态）。
        """
        with track_perf("py7z.run_command"):
            set_perf_metadata("py7z.run_command", "last_encoding", encoding)
            for arg in args:
                if contains_injection_chars(arg):
                    increment_perf_counter("py7z.run_command", "injection_blocked")
                    error(f"命令注入风险: {arg}")
                    return -1, "", "检测到命令注入风险"
            if password:
                if contains_injection_chars(password):
                    increment_perf_counter("py7z.run_command", "password_rejected")
                    return -1, "", "密码包含不支持的字符"
                args = list(args)
                # 必须把 -p{password} 插在 "--" 开关终止符之前，否则 7z 会把它当成文件名
                if "--" in args:
                    args.insert(args.index("--"), f"-p{password}")
                else:
                    args.append(f"-p{password}")

            cmd = [self._7z_exe_path] + args

            # 使用指定的超时时间或实例默认值
            actual_timeout = timeout if timeout is not None else self._command_timeout
            set_perf_metadata("py7z.run_command", "last_timeout", actual_timeout)
            subprocess_kwargs = self._get_subprocess_kwargs()

            try:
                # 对于 UTF-16 编码，不使用 text=True，而是手动解码
                if encoding.lower() in ['utf-16', 'utf-16le', 'utf-16be']:
                    result = run_with_limited_output(
                        cmd,
                        timeout=actual_timeout,
                        max_stdout_bytes=self.MAX_COMMAND_OUTPUT_BYTES,
                        max_stderr_bytes=self.MAX_COMMAND_OUTPUT_BYTES,
                        should_stop=should_stop,
                        **subprocess_kwargs
                    )
                    if getattr(result, "stdout_truncated", False) or getattr(result, "stderr_truncated", False):
                        increment_perf_counter("py7z.run_command", "output_truncated")
                        return -1, "", "7z 输出超过安全限制"

                    try:
                        if encoding.lower() == 'utf-16':
                            stdout = result.stdout.decode('utf-16', errors='replace')
                            stderr = result.stderr.decode('utf-16', errors='replace')
                        elif encoding.lower() == 'utf-16le':
                            stdout = result.stdout.decode('utf-16le', errors='replace')
                            stderr = result.stderr.decode('utf-16le', errors='replace')
                        else:  # utf-16be
                            stdout = result.stdout.decode('utf-16be', errors='replace')
                            stderr = result.stderr.decode('utf-16be', errors='replace')
                    except Exception:
                        increment_perf_counter("py7z.run_command", "decode_fallback")
                        stdout = result.stdout.decode('utf-8', errors='replace')
                        stderr = result.stderr.decode('utf-8', errors='replace')

                    increment_perf_counter(
                        "py7z.run_command",
                        "success" if result.returncode == 0 else "nonzero_exit",
                    )
                    return result.returncode, stdout, stderr
                else:
                    result = run_with_limited_output(
                        cmd,
                        text=True,
                        encoding=encoding,
                        errors="replace",
                        timeout=actual_timeout,
                        max_stdout_bytes=self.MAX_COMMAND_OUTPUT_BYTES,
                        max_stderr_bytes=self.MAX_COMMAND_OUTPUT_BYTES,
                        should_stop=should_stop,
                        **subprocess_kwargs
                    )
                    if getattr(result, "stdout_truncated", False) or getattr(result, "stderr_truncated", False):
                        increment_perf_counter("py7z.run_command", "output_truncated")
                        return -1, "", "7z 输出超过安全限制"

                    increment_perf_counter(
                        "py7z.run_command",
                        "success" if result.returncode == 0 else "nonzero_exit",
                    )
                    return result.returncode, result.stdout, result.stderr
            except SubprocessCancelled:
                # 协作式取消：向上抛出，由调用方（解压流程）转换取消态
                increment_perf_counter("py7z.run_command", "cancelled")
                raise
            except subprocess.TimeoutExpired:
                increment_perf_counter("py7z.run_command", "timeout")
                error(f"7z 命令超时({actual_timeout}s)")
                return -1, "", f"命令执行超时（{actual_timeout}秒）"
            except Exception as e:
                increment_perf_counter("py7z.run_command", "failure")
                error(f"7z 命令失败: {e}")
                return -1, "", str(e)

    def _detect_encoding_from_output(self, output: str, requested_encoding: str) -> str:
        """
        从 7z 输出中检测编码
        通过检查是否有 UTF8 特性标记来判断

        Args:
            output: 7z 命令输出
            requested_encoding: 用户请求的编码

        Returns:
            str: 检测到的编码
        """
        # 如果用户明确指定了非 UTF-8 编码，尊重用户选择
        if requested_encoding.lower() not in ['utf-8', 'utf8']:
            return requested_encoding

        # 查找是否有 UTF8 标记
        # 如果文件有 Characteristics = UTF8，说明使用 UTF-8 编码
        # 否则可能是 GBK/CP936

        # 检查输出中是否有乱码字符（替换字符）
        replacement_count = output.count('\ufffd')  # � 字符

        # 如果有替换字符，说明 UTF-8 解码失败，尝试 GBK
        if replacement_count > 0:
            return "gbk"

        return "utf-8"

    def list_archive(
        self,
        archive_path: str,
        current_path: str = "",
        encoding: str = "utf-8",
        nested_depth: int = 0
    ) -> List[Dict]:
        """列出压缩包内容（兼容入口；失败返回空列表）。

        委托 :meth:`list_archive_with_status`，仅返回条目列表；需要区分
        「需要密码 / 密码错误 / 其他错误」时请直接使用带状态版本。
        """
        files, _status, _message = self.list_archive_with_status(
            archive_path,
            current_path=current_path,
            encoding=encoding,
            nested_depth=nested_depth,
        )
        return files

    def list_archive_with_status(
        self,
        archive_path: str,
        current_path: str = "",
        encoding: str = "utf-8",
        nested_depth: int = 0,
        password: Optional[str] = None,
    ) -> Tuple[List[Dict], str, str]:
        """列出压缩包内容并返回状态（供加密流程区分错误类型）。

        命令执行/编码重试完成后，优先经 spk_core 原生解析 ``-slt`` 输出
        （:meth:`_try_native_parse_list_output`）；DLL 不可用或 native 返回
        ``None`` 时回退 :meth:`_parse_list_output`。

        Args:
            archive_path: 压缩包文件路径
            current_path: 当前浏览路径（用于显示子目录内容）
            encoding: 文件名字符编码
            nested_depth: 当前嵌套深度（用于递归调用时限制深度）
            password: 可选密码（加密压缩包；错误时返回 password_invalid）

        Returns:
            Tuple[List[Dict], str, str]: (条目列表, status, message)。
            status 取值：``"ok"`` / ``"password_required"`` /
            ``"password_invalid"`` / ``"error"``。条目字段与旧接口一致：
            name / path / is_dir / size / modified / suffix。
        """
        with track_perf("py7z.list_archive"):
            set_perf_metadata("py7z.list_archive", "last_nested_depth", nested_depth)
            # 验证路径安全
            try:
                archive_path = validate_safe_path(archive_path)
            except ValueError as e:
                increment_perf_counter("py7z.list_archive", "invalid_path")
                error(f"路径验证失败: {e}")
                return [], "error", f"路径验证失败: {e}"

            if not os.path.exists(archive_path):
                increment_perf_counter("py7z.list_archive", "missing_archive")
                error(f"压缩包不存在: {archive_path}")
                return [], "error", f"压缩包不存在: {archive_path}"

            # 检查嵌套深度限制
            if nested_depth >= self.MAX_NESTED_DEPTH:
                increment_perf_counter("py7z.list_archive", "depth_limited")
                warning(f"嵌套深度超限({self.MAX_NESTED_DEPTH}层): {archive_path}")
                return [], "error", f"嵌套深度超限({self.MAX_NESTED_DEPTH}层)"

            args = ["l", "-slt", archive_path]
            returncode, stdout, stderr = self._run_7z_command(args, encoding, password=password)

            if returncode != 0:
                increment_perf_counter("py7z.list_archive", "command_failure")
                status, message = self._classify_password_error(stdout, stderr, password)
                if status == "error":
                    error(f"列出压缩包失败: {stderr}")
                return [], status, message

            detected_encoding = self._detect_encoding_from_output(stdout, encoding)
            if detected_encoding != encoding:
                increment_perf_counter("py7z.list_archive", "encoding_retry")
                returncode, stdout, stderr = self._run_7z_command(
                    args, detected_encoding, password=password
                )
                if returncode != 0:
                    increment_perf_counter("py7z.list_archive", "command_failure")
                    status, message = self._classify_password_error(
                        stdout, stderr, password
                    )
                    if status == "error":
                        error(f"列出压缩包失败: {stderr}")
                    return [], status, message

            native_files = self._try_native_parse_list_output(stdout, current_path, archive_path)
            files = native_files if native_files is not None else self._parse_list_output(stdout, current_path, archive_path)

            if len(files) > self.MAX_ARCHIVE_FILES:
                increment_perf_counter("py7z.list_archive", "result_truncated")
                warning(f"文件数超限({len(files)}/{self.MAX_ARCHIVE_FILES}): {archive_path}")
                files = files[:self.MAX_ARCHIVE_FILES]

            increment_perf_counter("py7z.list_archive", "success")
            set_perf_metadata("py7z.list_archive", "last_result_count", len(files))
            return files, "ok", ""

    @staticmethod
    def _classify_password_error(
        stdout: str, stderr: str, password: Optional[str]
    ) -> Tuple[str, str]:
        """按 7z 输出判定密码相关错误类型。

        Returns:
            Tuple[str, str]: (status, message)；status 为
            ``"password_required"`` / ``"password_invalid"`` / ``"error"``。
        """
        combined = f"{stderr}\n{stdout}".lower()
        message = (stderr or stdout or "").strip()
        wrong_markers = ("wrong password", "密码错误", "password is incorrect")
        required_markers = (
            "enter password",
            "cannot open encrypted archive",
            "password is required",
            "需要密码",
        )
        if any(marker in combined for marker in wrong_markers):
            return "password_invalid", message or "密码错误"
        if any(marker in combined for marker in required_markers):
            return ("password_invalid" if password else "password_required"), (
                message or "需要密码"
            )
        return "error", message

    def _try_native_parse_list_output(
        self, output: str, current_path: str, archive_path: str = ""
    ) -> Optional[List[Dict]]:
        """
        尝试经 spk_core 原生解析 7z ``-slt`` 列表输出。

        仅在 DLL 可用且绑定 ``parse_7z_list`` 时生效；桥返回 ``None`` 或
        抛异常（含 DLL 缺失、绑定缺失、native 失败、非法载荷）一律返回
        ``None``，调用方（:meth:`list_archive`）回退 :meth:`_parse_list_output`。
        7z.exe 子进程与编码重试保留在本模块，本方法只吃 stdout 文本。

        Args:
            output: 7z 命令的 ``-slt`` 输出文本。
            current_path: 当前浏览路径（目录过滤基准）。
            archive_path: 压缩包路径（排除压缩包自身）。

        Returns:
            Optional[List[Dict]]: native 解析条目列表；不可用/失败返回
                ``None``。
        """
        try:
            from sopeek.core.native.bridges.spk_core_bridge import (
                get_spk_core_bridge,
            )

            bridge = get_spk_core_bridge()
            if bridge is None:
                return None
            return bridge.parse_7z_list(output, current_path, archive_path)
        except Exception:  # noqa: BLE001  # broad catch intentional at native FFI boundary
            return None

    def _parse_list_output(
        self,
        output: str,
        current_path: str,
        archive_path: str = "",
        flatten: bool = False,
    ) -> List[Dict]:
        """
        解析 7z l -slt 命令的输出

        Args:
            output: 7z 命令的输出文本
            current_path: 当前浏览路径
            archive_path: 压缩包路径（用于排除压缩包本身）
            flatten: 平铺模式（搜索用）：不做子目录折叠与 current_path
                过滤，每个文件/目录条目独立输出，``path`` 为包内完整相对
                路径并额外带 ``display`` 字段

        Returns:
            List[Dict]: 解析后的文件列表
        """
        with track_perf("py7z.parse_list_output"):
            files = []
            dirs = set()

            archive_name = os.path.basename(archive_path) if archive_path else ""

            current_path_normalized = current_path.replace('/', '\\') if current_path else ""
            blocks = re.split(r'\n(?=Path = )', output, maxsplit=self.MAX_ARCHIVE_FILES)
            increment_perf_counter("py7z.parse_list_output", "blocks_seen", len(blocks))

            for block in blocks:
                block = block.strip()
                if not block or not block.startswith("Path = "):
                    continue

                if len(files) >= self.MAX_ARCHIVE_FILES:
                    increment_perf_counter("py7z.parse_list_output", "max_files_reached")
                    break

                file_info = self._parse_file_block(block)
                if not file_info:
                    increment_perf_counter("py7z.parse_list_output", "invalid_block")
                    continue

                file_path = file_info.get("path", "")
                if not file_path:
                    increment_perf_counter("py7z.parse_list_output", "missing_path")
                    continue

                if file_path == archive_path or file_path == archive_name:
                    increment_perf_counter("py7z.parse_list_output", "self_skipped")
                    continue

                basename = os.path.basename(file_path.rstrip('\\/'))
                if basename.startswith('.'):
                    increment_perf_counter("py7z.parse_list_output", "hidden_skipped")
                    continue

                if flatten:
                    # 平铺模式（搜索）：完整相对路径独立成行，不做目录折叠
                    flat_path = file_path.replace('\\', '/')
                    flat_name = os.path.basename(flat_path.rstrip('/'))
                    flat_is_dir = bool(file_info.get("is_dir", False))
                    files.append({
                        "name": flat_name,
                        "path": flat_path,
                        "is_dir": flat_is_dir,
                        "size": 0 if flat_is_dir else file_info.get("size", 0),
                        "modified": "" if flat_is_dir else file_info.get("modified", ""),
                        "suffix": (
                            ""
                            if flat_is_dir or "." not in flat_name
                            else os.path.splitext(flat_name)[1].lower()[1:]
                        ),
                        "display": flat_path,
                    })
                    continue

                if current_path_normalized:
                    if not file_path.startswith(current_path_normalized + '\\'):
                        increment_perf_counter("py7z.parse_list_output", "path_filtered")
                        continue
                    rel_path = file_path[len(current_path_normalized) + 1:]
                else:
                    rel_path = file_path

                if not rel_path:
                    increment_perf_counter("py7z.parse_list_output", "empty_relative_path")
                    continue

                rel_path_normalized = rel_path.replace('\\', '/')
                file_path_normalized = file_path.replace('\\', '/')

                if '\\' in rel_path or '/' in rel_path:
                    sub_dir = rel_path_normalized.split('/')[0]
                    if sub_dir and sub_dir not in dirs:
                        dirs.add(sub_dir)
                        files.append({
                            "name": sub_dir,
                            "path": f"{current_path}/{sub_dir}" if current_path else sub_dir,
                            "is_dir": True,
                            "size": 0,
                            "modified": "",
                            "suffix": ""
                        })
                else:
                    is_dir = file_info.get("is_dir", False)
                    if is_dir:
                        dirs.add(rel_path_normalized)
                        files.append({
                            "name": rel_path_normalized,
                            "path": file_path_normalized,
                            "is_dir": True,
                            "size": 0,
                            "modified": "",
                            "suffix": ""
                        })
                    else:
                        files.append({
                            "name": rel_path_normalized,
                            "path": file_path_normalized,
                            "is_dir": False,
                            "size": file_info.get("size", 0),
                            "modified": file_info.get("modified", ""),
                            "suffix": os.path.splitext(rel_path_normalized)[1].lower()[1:] if '.' in rel_path_normalized else ''
                        })

            unique_files = {}
            for file in files:
                unique_files[file["path"] if flatten else file["name"]] = file

            if flatten:
                results = sorted(
                    unique_files.values(), key=lambda x: x["path"].lower()
                )
            else:
                results = sorted(
                    unique_files.values(),
                    key=lambda x: (not x["is_dir"], x["name"].lower()),
                )
            set_perf_metadata("py7z.parse_list_output", "last_result_count", len(results))
            increment_perf_counter("py7z.parse_list_output", "success")
            return results

    def _parse_file_block(self, block: str) -> Optional[Dict]:
        """
        解析单个文件信息块

        Args:
            block: 文件信息文本块

        Returns:
            Optional[Dict]: 文件信息字典，解析失败返回 None
        """
        info_dict = {}

        # 提取 Path - 使用非贪婪匹配和行限制防止回溯攻击
        path_match = re.search(r'^Path = ([^\n]+)$', block, re.MULTILINE)
        if not path_match:
            return None
        info_dict["path"] = path_match.group(1).strip()

        # 提取 Size
        size_match = re.search(r'^Size = (\d+)$', block, re.MULTILINE)
        if size_match:
            info_dict["size"] = int(size_match.group(1))
        else:
            info_dict["size"] = 0

        # 提取 Modified 时间 - 使用行限制防止回溯攻击
        modified_match = re.search(r'^Modified = ([^\n]+)$', block, re.MULTILINE)
        if modified_match:
            modified_str = modified_match.group(1).strip()
            try:
                # 7z 输出的时间格式: 2023-01-15 10:30:00
                dt = datetime.strptime(modified_str, "%Y-%m-%d %H:%M:%S")
                info_dict["modified"] = dt.isoformat()
            except ValueError:
                info_dict["modified"] = ""
        else:
            info_dict["modified"] = ""

        # 判断是否为目录
        # 7z 输出中，目录的 Size 通常为 0，且 Attributes 包含 D
        attr_match = re.search(r'^Attributes = ([^\n]+)$', block, re.MULTILINE)
        if attr_match:
            attrs = attr_match.group(1).strip()
            info_dict["is_dir"] = 'D' in attrs
        else:
            # 如果没有 Attributes，通过路径末尾的 / 判断
            info_dict["is_dir"] = info_dict["path"].endswith('/')

        # 提取 CRC（可选）
        crc_match = re.search(r'^CRC = ([0-9A-F]+)$', block, re.MULTILINE)
        if crc_match:
            info_dict["crc"] = crc_match.group(1).strip()

        return info_dict

    def is_encrypted(self, archive_path: str, encoding: str = "utf-8") -> bool:
        """
        检测压缩包是否加密

        Args:
            archive_path: 压缩包文件路径
            encoding: 编码

        Returns:
            bool: 是否加密
        """
        # 验证路径安全
        try:
            archive_path = validate_safe_path(archive_path)
        except ValueError as e:
            error(f"路径验证失败: {e}")
            return False
        
        if not os.path.exists(archive_path):
            return False

        # 使用 7z l 命令，检查输出中是否有加密提示
        args = ["l", archive_path]
        returncode, stdout, stderr = self._run_7z_command(args, encoding)

        if returncode != 0:
            # 如果返回码非0，可能是需要密码
            error_lower = stderr.lower()
            if any(keyword in error_lower for keyword in ["password", "加密", "encrypted", "cannot open"]):
                return True

        # 检查输出中是否有加密相关的提示
        output_lower = stdout.lower()
        encrypted_keywords = [
            "encrypted",
            "password",
            "加密",
            "密码"
        ]

        for keyword in encrypted_keywords:
            if keyword in output_lower:
                return True

        # 尝试检测文件头是否加密
        # 使用 7z l -slt 查看是否有 Encrypted = + 标记
        args = ["l", "-slt", archive_path]
        returncode, stdout, stderr = self._run_7z_command(args, encoding)

        if "Encrypted = +" in stdout or "Encrypted = yes" in stdout.lower():
            return True

        return False

    def get_archive_type(self, archive_path: str) -> str:
        """
        获取压缩包类型

        Args:
            archive_path: 压缩包文件路径

        Returns:
            str: 压缩包类型（如 zip, rar, 7z, tar 等）
        """
        # 验证路径安全
        try:
            archive_path = validate_safe_path(archive_path)
        except ValueError as e:
            error(f"路径验证失败: {e}")
            return "unknown"
        
        if not os.path.exists(archive_path):
            return "unknown"

        # 使用 7z l 命令获取类型
        args = ["l", archive_path]
        returncode, stdout, stderr = self._run_7z_command(args)

        if returncode != 0:
            return "unknown"

        # 解析类型信息
        # 7z 输出格式中通常包含 "Type = " 行
        type_match = re.search(r'^Type = ([^\n]+)$', stdout, re.MULTILINE)
        if type_match:
            archive_type = type_match.group(1).strip().lower()
            return archive_type

        # 如果无法从输出解析，尝试从扩展名判断
        ext = os.path.splitext(archive_path)[1].lower()
        ext_map = {
            '.zip': 'zip',
            '.rar': 'rar',
            '.7z': '7z',
            '.tar': 'tar',
            '.gz': 'gzip',
            '.tgz': 'gzip',
            '.bz2': 'bzip2',
            '.xz': 'xz',
            '.iso': 'iso',
            '.cab': 'cab',
            '.arj': 'arj',
            '.lzh': 'lzh',
            '.chm': 'chm',
            '.z': 'z',
            '.rpm': 'rpm',
            '.deb': 'deb',
            '.dmg': 'dmg',
            '.xar': 'xar',
            '.wim': 'wim',
        }

        return ext_map.get(ext, 'unknown')

    def test_archive(self, archive_path: str, encoding: str = "utf-8") -> Tuple[bool, str]:
        """
        测试压缩包完整性

        Args:
            archive_path: 压缩包文件路径
            encoding: 编码

        Returns:
            Tuple[bool, str]: (是否有效, 错误信息)
        """
        # 验证路径安全
        try:
            archive_path = validate_safe_path(archive_path)
        except ValueError as e:
            return False, f"路径验证失败: {e}"
        
        if not os.path.exists(archive_path):
            return False, "文件不存在"

        args = ["t", archive_path]
        returncode, stdout, stderr = self._run_7z_command(args, encoding)

        if returncode == 0:
            return True, ""
        else:
            return False, stderr or stdout

    def search_archive(
        self,
        archive_path: str,
        keyword: str,
        encoding: str = "utf-8",
        password: Optional[str] = None,
    ) -> List[Dict]:
        """在压缩包内递归搜索（对完整相对路径做大小写不敏感包含过滤）。

        直接解析完整 ``7z l -slt`` 清单（平铺模式，不做子目录折叠）；
        隐藏文件与压缩包自身保持既有跳过规则，结果沿用
        ``MAX_ARCHIVE_FILES`` 上限并按路径排序。

        Args:
            archive_path: 压缩包文件路径。
            keyword: 搜索关键词（空串返回空列表）。
            encoding: 文件名字符编码。
            password: 可选密码（加密压缩包）。

        Returns:
            List[Dict]: 命中条目列表（字段同列表接口，另含 ``display``
                完整相对路径）；失败返回空列表。
        """
        keyword = (keyword or "").strip()
        if not keyword:
            return []
        try:
            archive_path = validate_safe_path(archive_path)
        except ValueError as e:
            error(f"路径验证失败: {e}")
            return []
        if not os.path.exists(archive_path):
            warning(f"压缩包不存在: {archive_path}")
            return []

        args = ["l", "-slt", archive_path]
        returncode, stdout, stderr = self._run_7z_command(
            args, encoding, password=password
        )
        if returncode != 0:
            warning(f"搜索压缩包失败: {stderr}")
            return []

        detected_encoding = self._detect_encoding_from_output(stdout, encoding)
        if detected_encoding != encoding:
            returncode, stdout, stderr = self._run_7z_command(
                args, detected_encoding, password=password
            )
            if returncode != 0:
                warning(f"搜索压缩包失败: {stderr}")
                return []

        entries = self._parse_list_output(
            stdout, "", archive_path, flatten=True
        )
        lowered = keyword.lower()
        matched = [
            entry
            for entry in entries
            if lowered in str(entry.get("path", "")).lower()
        ]
        return matched[: self.MAX_ARCHIVE_FILES]

    def extract_archive(
        self,
        archive_path: str,
        output_dir: str,
        entries: Optional[List[str]] = None,
        password: Optional[str] = None,
        encoding: str = "utf-8",
        should_stop=None,
        timeout: Optional[int] = None,
    ) -> Dict:
        """解压压缩包到目标目录（``-aou`` 同名自动改名，绝不覆盖已有文件）。

        命令：``7z x <archive> -o<dir> -y -aou [条目…]``；``should_stop``
        回调命中时 kill 7z 进程并返回取消态（可能残留部分已解压文件）。
        密码经命令行传递（7z CLI 限制：会短暂出现在进程列表）。

        Args:
            archive_path: 压缩包文件路径。
            output_dir: 输出目录（不存在时创建）。
            entries: 包内条目路径列表（None 表示全部解压）。
            password: 可选密码（加密压缩包）。
            encoding: 输出编码。
            should_stop: 可选取消回调（返回 True → 取消）。
            timeout: 解压超时（秒），默认 ``DEFAULT_EXTRACT_TIMEOUT``。

        Returns:
            Dict: ``{"success": int, "failed": int, "errors": List[str],
            "cancelled": bool}``。
        """
        result: Dict = {
            "success": 0,
            "failed": 0,
            "errors": [],
            "cancelled": False,
        }
        try:
            archive_path = validate_safe_path(archive_path)
        except ValueError as e:
            result["errors"].append(f"路径验证失败: {e}")
            return result
        if not os.path.exists(archive_path):
            result["errors"].append(f"压缩包不存在: {archive_path}")
            return result
        try:
            output_dir = validate_safe_path(output_dir)
        except ValueError as e:
            result["errors"].append(f"输出目录无效: {e}")
            return result
        if not os.path.isdir(output_dir):
            try:
                os.makedirs(output_dir, exist_ok=True)
            except OSError as e:
                result["errors"].append(f"无法创建输出目录: {e}")
                return result

        patterns: List[str] = []
        skipped = 0
        for item in entries or []:
            text = str(item or "").strip().replace("\\", "/")
            if (
                not text
                or contains_injection_chars(text)
                or text.startswith(("-", "@", "/"))
                or ".." in text.split("/")
                or (len(text) >= 2 and text[1] == ":")
            ):
                skipped += 1
                continue
            patterns.append(text)
        if entries and not patterns:
            result["errors"].append("没有可解压的合法条目")
            return result
        if skipped:
            result["errors"].append(f"已跳过 {skipped} 个不合法条目")

        args = ["x", archive_path, f"-o{output_dir}", "-y", "-aou"]
        if patterns:
            args.append("--")
            args.extend(patterns)
        effective_timeout = (
            timeout if timeout is not None else self.DEFAULT_EXTRACT_TIMEOUT
        )
        try:
            returncode, stdout, stderr = self._run_7z_command(
                args,
                encoding,
                timeout=effective_timeout,
                password=password,
                should_stop=should_stop,
            )
        except SubprocessCancelled:
            increment_perf_counter("py7z.extract", "cancelled")
            result["cancelled"] = True
            return result

        if returncode == 0:
            # 7z x 摘要含 "Files: N"（解出的条目数）；解析失败时退化为
            # 按请求条目数计成功（信息不精确但不影响正常成功路径）
            match = re.search(r"^Files:\s*(\d+)\s*$", stdout, re.MULTILINE)
            result["success"] = (
                int(match.group(1))
                if match
                else (len(patterns) if patterns else 1)
            )
            increment_perf_counter("py7z.extract", "success")
        else:
            result["failed"] = 1
            tail = (stderr or stdout or "").strip()
            result["errors"].append(tail[-2000:] if tail else "解压失败（无输出）")
            increment_perf_counter("py7z.extract", "command_failure")
        return result


# 全局单例实例
_7z_core_instance = None


def get_7z_core(command_timeout: int = None) -> Py7zCore:
    """
    获取 7z 核心模块的全局单例实例

    Args:
        command_timeout: 命令执行超时时间（秒），默认60秒

    Returns:
        Py7zCore: 7z 核心模块实例
    """
    global _7z_core_instance
    if _7z_core_instance is None:
        _7z_core_instance = Py7zCore(command_timeout=command_timeout)
    return _7z_core_instance


def list_archive(
    archive_path: str,
    current_path: str = "",
    encoding: str = "utf-8"
) -> List[Dict]:
    """
    便捷函数：列出压缩包内容

    Args:
        archive_path: 压缩包文件路径
        current_path: 当前浏览路径
        encoding: 编码

    Returns:
        List[Dict]: 文件列表
    """
    core = get_7z_core()
    return core.list_archive(archive_path, current_path, encoding)


def is_encrypted(archive_path: str, encoding: str = "utf-8") -> bool:
    """
    便捷函数：检测压缩包是否加密

    Args:
        archive_path: 压缩包文件路径
        encoding: 编码

    Returns:
        bool: 是否加密
    """
    core = get_7z_core()
    return core.is_encrypted(archive_path, encoding)


def get_archive_type(archive_path: str) -> str:
    """
    便捷函数：获取压缩包类型

    Args:
        archive_path: 压缩包文件路径

    Returns:
        str: 压缩包类型
    """
    core = get_7z_core()
    return core.get_archive_type(archive_path)


if __name__ == "__main__":
    # 测试代码
    info("7z Core Module Test")

    try:
        core = Py7zCore()
        info(f"7z.exe: {core._7z_exe_path}")

        test_dir = os.path.dirname(os.path.abspath(__file__))

        for filename in os.listdir(test_dir):
            if filename.endswith(('.zip', '.rar', '.7z', '.tar', '.gz')):
                archive_path = os.path.join(test_dir, filename)
                info(f"测试: {filename}")

                files = core.list_archive(archive_path)
                info(f"文件数: {len(files)}")
                for f in files[:5]:
                    type_str = "[DIR]" if f["is_dir"] else "[FILE]"
                if len(files) > 5:
                    pass
                break
        else:
            warning("未找到测试压缩包")

    except Exception as e:
        exception_details("测试失败", e)
