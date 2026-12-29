"""AI HTTP transport and model discovery."""
from __future__ import annotations

import json
import mimetypes
import os
import threading
import uuid
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Iterable

from .models import AIAccountConfig, AICancelledError, AIHTTPError, AIProtocolError, AITimeoutError

_ALLOWED_SCHEMES = frozenset({"http", "https"})


def _validate_http_url(url: str) -> str:
    """校验 URL 仅使用 http/https 协议且包含有效主机，防止 file:// 等协议滥用。"""
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES or not parsed.netloc:
        raise AIProtocolError(f"不支持或非法的 AI 请求 URL: {url!r}")
    return url


class _SafeHTTPRedirectHandler(urllib.request.HTTPRedirectHandler):
    """限制 HTTP 重定向：禁止 https→http 降级，并在跨源重定向时剥离敏感认证头。"""

    _SENSITIVE_HEADERS = frozenset({"authorization", "x-api-key", "api-key"})

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        _validate_http_url(newurl)
        old_parsed = urllib.parse.urlsplit(req.full_url)
        new_parsed = urllib.parse.urlsplit(newurl)
        if old_parsed.scheme.lower() == "https" and new_parsed.scheme.lower() != "https":
            raise AIProtocolError("拒绝从 HTTPS 重定向降级到明文 HTTP")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            same_origin = (
                old_parsed.scheme.lower() == new_parsed.scheme.lower()
                and old_parsed.netloc.lower() == new_parsed.netloc.lower()
            )
            if not same_origin:
                for header_name in list(redirected.headers.keys()):
                    if header_name.lower() in self._SENSITIVE_HEADERS:
                        redirected.remove_header(header_name)
                for header_name in list(redirected.unredirected_hdrs.keys()):
                    if header_name.lower() in self._SENSITIVE_HEADERS:
                        redirected.unredirected_hdrs.pop(header_name, None)
        return redirected


def _urlopen_http(request: urllib.request.Request, *, timeout: float):
    """仅允许 http/https 的安全请求入口（含重定向协议校验）。"""
    _validate_http_url(request.full_url)
    opener = urllib.request.build_opener(_SafeHTTPRedirectHandler())
    return opener.open(request, timeout=timeout)


class HTTPTransport:
    def __init__(self, account: AIAccountConfig) -> None:
        self.account = account

    def post_stream(self, url: str, headers: dict[str, str], body: bytes, cancel: threading.Event | None = None) -> Iterable[bytes]:
        _validate_http_url(url)
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with _urlopen_http(request, timeout=self.account.timeout) as response:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise AICancelledError("AI 请求已取消")
                    chunk = response.read(4096)
                    if not chunk:
                        break
                    yield chunk
        except urllib.error.HTTPError as exc:
            try:
                payload = exc.read(2048).decode("utf-8", errors="replace")
            finally:
                exc.close()
            raise AIHTTPError(exc.code, payload) from exc
        except TimeoutError as exc:
            raise AITimeoutError("AI 请求超时") from exc
        except urllib.error.URLError as exc:
            raise AITimeoutError(str(exc.reason)) from exc

    def get_json(self, url: str, headers: dict[str, str]) -> dict[str, Any]:
        _validate_http_url(url)
        try:
            with _urlopen_http(urllib.request.Request(url, headers=headers), timeout=self.account.timeout) as response:
                value = json.loads(response.read(2_000_000).decode("utf-8"))
                return value if isinstance(value, dict) else {}
        except urllib.error.HTTPError as exc:
            try:
                payload = exc.read(2048).decode("utf-8", errors="replace")
            finally:
                exc.close()
            raise AIHTTPError(exc.code, payload) from exc
        except (TimeoutError, urllib.error.URLError) as exc:
            raise AITimeoutError(str(exc)) from exc

    def request_json(self, method: str, url: str, headers: dict[str, str], body: bytes | None = None) -> dict[str, Any]:
        _validate_http_url(url)
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with _urlopen_http(request, timeout=self.account.timeout) as response:
                value = json.loads(response.read(2_000_000).decode("utf-8"))
                return value if isinstance(value, dict) else {}
        except urllib.error.HTTPError as exc:
            try:
                payload = exc.read(4096).decode("utf-8", errors="replace")
            finally:
                exc.close()
            raise AIHTTPError(exc.code, payload) from exc
        except (TimeoutError, urllib.error.URLError) as exc:
            raise AITimeoutError(str(exc)) from exc

    def upload_file(self, path: str, purpose: str = "user_data") -> dict[str, Any]:
        file_path = os.path.abspath(path)
        if not os.path.isfile(file_path): raise ValueError("文件不存在")
        if os.path.getsize(file_path) > 64 * 1024 * 1024: raise ValueError("DeepSeek Files API 单文件上限为 64 MiB")
        boundary = uuid.uuid4().hex
        raw_filename = os.path.basename(file_path)
        safe_filename = raw_filename.replace("\r", "").replace("\n", "").replace("\\", "\\\\").replace('"', '\\"')
        safe_purpose = str(purpose or "user_data").replace("\r", "").replace("\n", "")
        mime = mimetypes.guess_type(raw_filename)[0] or "application/octet-stream"
        with open(file_path, "rb") as handle:
            file_bytes = handle.read()
        chunks = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"purpose\"\r\n\r\n{safe_purpose}\r\n".encode(),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{safe_filename}\"\r\nContent-Type: {mime}\r\n\r\n".encode(),
            file_bytes,
            f"\r\n--{boundary}--\r\n".encode(),
        ]
        return self.request_json("POST", self.account.base_url.rstrip("/") + "/files", {"Authorization": f"Bearer {self.account.api_key}", "Content-Type": f"multipart/form-data; boundary={boundary}"}, b"".join(chunks))

    def list_files(self) -> dict[str, Any]:
        return self.request_json("GET", self.account.base_url.rstrip("/") + "/files", {"Authorization": f"Bearer {self.account.api_key}"})

    def get_file(self, file_id: str) -> dict[str, Any]:
        return self.request_json("GET", self.account.base_url.rstrip("/") + "/files/" + urllib.parse.quote(file_id, safe=""), {"Authorization": f"Bearer {self.account.api_key}"})

    def delete_file(self, file_id: str) -> dict[str, Any]:
        return self.request_json("DELETE", self.account.base_url.rstrip("/") + "/files/" + urllib.parse.quote(file_id, safe=""), {"Authorization": f"Bearer {self.account.api_key}"})

    def get_balance(self) -> dict[str, Any]:
        return self.request_json("GET", self.account.base_url.rstrip("/") + "/user/balance", {"Authorization": f"Bearer {self.account.api_key}"})


__all__ = ["HTTPTransport"]
