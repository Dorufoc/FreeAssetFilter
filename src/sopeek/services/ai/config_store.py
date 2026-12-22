"""Encrypted multi-account AI configuration store (Windows DPAPI)."""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
from typing import Any

from sopeek._paths import ai_accounts_file
from sopeek.utils.app_logger import warning
from sopeek.utils.atomic_json import read_json, write_json_atomic
from .models import AIAccountConfig, AIConfigError, AIProvider


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _dpapi_functions() -> tuple[Any, Any, Any]:
    """返回声明完整 argtypes/restype 的 DPAPI 与 LocalFree 函数。"""
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    protect = crypt32.CryptProtectData
    protect.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    protect.restype = wintypes.BOOL

    unprotect = crypt32.CryptUnprotectData
    unprotect.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    unprotect.restype = wintypes.BOOL

    local_free = kernel32.LocalFree
    local_free.argtypes = [wintypes.HLOCAL]
    local_free.restype = wintypes.HLOCAL

    return protect, unprotect, local_free


class AIConfigStore:
    def __init__(self, path: str | None = None) -> None:
        from sopeek.storage_layout import ensure_layout

        ensure_layout()
        self.path = Path(path or ai_accounts_file())

    @staticmethod
    def _protect(value: str) -> str:
        if os.name != "nt":
            raise AIConfigError("DPAPI 仅支持 Windows")
        protect, _unprotect, local_free = _dpapi_functions()
        raw = value.encode("utf-8")
        buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw) if raw else None
        inp = _DATA_BLOB(len(raw), buf)
        out = _DATA_BLOB()
        if not protect(ctypes.byref(inp), None, None, None, None, 0, ctypes.byref(out)):
            raise AIConfigError("DPAPI 加密失败")
        try:
            return base64.b64encode(ctypes.string_at(out.pbData, out.cbData)).decode("ascii")
        finally:
            if out.pbData:
                local_free(ctypes.cast(out.pbData, ctypes.c_void_p))

    @staticmethod
    def _unprotect(value: str) -> str:
        if os.name != "nt":
            raise AIConfigError("DPAPI 仅支持 Windows")
        _protect, unprotect, local_free = _dpapi_functions()
        try:
            raw = base64.b64decode(value)
        except Exception as exc:
            raise AIConfigError("DPAPI 密文格式无效") from exc
        buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw) if raw else None
        inp = _DATA_BLOB(len(raw), buf)
        out = _DATA_BLOB()
        if not unprotect(ctypes.byref(inp), None, None, None, None, 0, ctypes.byref(out)):
            raise AIConfigError("DPAPI 解密失败")
        try:
            return ctypes.string_at(out.pbData, out.cbData).decode("utf-8")
        finally:
            if out.pbData:
                local_free(ctypes.cast(out.pbData, ctypes.c_void_p))

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"version": 1, "current": "", "accounts": []}
        value = read_json(self.path, default=None, use_backup=True, quarantine=True)
        if value is None:
            raise AIConfigError("AI 配置损坏")
        return value if isinstance(value, dict) else {}

    def save(self, accounts: list[AIAccountConfig], current: str = "") -> None:
        payload = {"version": 1, "current": current, "accounts": []}
        for account in accounts:
            item = {"account_id": account.account_id, "name": account.name, "provider": account.provider.value, "base_url": account.base_url, "model": account.model, "api_key": self._protect(account.api_key), "temperature": account.temperature, "max_tokens": account.max_tokens, "timeout": account.timeout, "headers": dict(account.headers), "reasoning_enabled": account.reasoning_enabled, "reasoning_effort": account.reasoning_effort, "reasoning_budget": account.reasoning_budget, "top_p": account.top_p, "response_format": account.response_format, "tool_choice": account.tool_choice, "user": account.user, "prefix": account.prefix, "strict_tools": account.strict_tools}
            payload["accounts"].append(item)
        write_json_atomic(self.path, payload, indent=2, backup=True)

    def accounts(self) -> list[AIAccountConfig]:
        result = []
        raw_accounts = self.load().get("accounts", [])
        if not isinstance(raw_accounts, list):
            warning("[AIConfigStore] accounts 字段格式无效，已忽略")
            return result
        for idx, item in enumerate(raw_accounts):
            if not isinstance(item, dict):
                warning(f"[AIConfigStore] 跳过第 {idx} 个非法账号条目（非字典）")
                continue
            try:
                result.append(
                    AIAccountConfig(
                        item["account_id"],
                        item["name"],
                        AIProvider(item["provider"]),
                        item["base_url"],
                        item["model"],
                        self._unprotect(item["api_key"]),
                        item.get("temperature"),
                        int(item.get("max_tokens", 4096)),
                        float(item.get("timeout", 90)),
                        item.get("headers", {}),
                        item.get("reasoning_enabled"),
                        item.get("reasoning_effort"),
                        item.get("reasoning_budget"),
                        item.get("top_p"),
                        item.get("response_format"),
                        item.get("tool_choice"),
                        item.get("user"),
                        item.get("prefix", False),
                        item.get("strict_tools", False),
                    )
                )
            except (KeyError, ValueError, TypeError, AIConfigError) as exc:
                account_id = item.get("account_id", f"#{idx}")
                warning(f"[AIConfigStore] 跳过损坏的 AI 账号配置 ({account_id}): {exc}")
                continue
        return result


__all__ = ["AIConfigStore"]
