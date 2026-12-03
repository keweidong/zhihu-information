"""Local settings with user-scoped Windows DPAPI credential protection."""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import unicodedata

from domain import InputError
from model_client import validate_base_url
from zhihu import ZhihuError


DEFAULT_MODEL = "zhida-thinking-1p5"
BUILTIN_MODELS = (
    {"id": DEFAULT_MODEL, "label": "知乎直答 · 深度思考", "provider": "zhihu",
     "model": DEFAULT_MODEL, "base_url": "", "builtin": True},
    {"id": "zhida-fast-1p5", "label": "知乎直答 · 快速", "provider": "zhihu",
     "model": "zhida-fast-1p5", "base_url": "", "builtin": True},
)
_BUILTIN_IDS = frozenset(p["id"] for p in BUILTIN_MODELS)
_LOCK = threading.RLock()
_ENCRYPTION_PREFIX = "dpapi-v1:"
_MAX_FILE_BYTES = 1024 * 1024
_CORRUPT = "本地配置文件损坏或无法读取，请先修复或移走 .local/settings.json；未覆盖原文件。"


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(data: bytes, decrypt: bool) -> bytes:
    if os.name != "nt":
        raise InputError("当前系统不支持 Windows DPAPI，无法保存或读取密钥；可使用环境变量提供知乎密钥。")
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        blob_pointer = ctypes.POINTER(_DataBlob)
        crypt32.CryptProtectData.argtypes = [blob_pointer, wintypes.LPCWSTR, blob_pointer,
                                             ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                             blob_pointer]
        crypt32.CryptProtectData.restype = wintypes.BOOL
        crypt32.CryptUnprotectData.argtypes = [blob_pointer, ctypes.c_void_p, blob_pointer,
                                               ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                               blob_pointer]
        crypt32.CryptUnprotectData.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        source = _DataBlob(len(data), buffer)
        output = _DataBlob()
        # UI forbidden; deliberately omit CRYPTPROTECT_LOCAL_MACHINE so that only
        # this Windows account can decrypt the credentials.
        if decrypt:
            success = crypt32.CryptUnprotectData(ctypes.byref(source), None, None,
                                                None, None, 1, ctypes.byref(output))
        else:
            success = crypt32.CryptProtectData(ctypes.byref(source), "Zhihu Insight",
                                              None, None, None, 1, ctypes.byref(output))
        if not success:
            raise OSError()
        try:
            return ctypes.string_at(output.pbData, output.cbData)
        finally:
            kernel32.LocalFree(output.pbData)
    except (OSError, ValueError, AttributeError):
        raise InputError("本地密钥加密或解密失败，请使用保存密钥时的 Windows 账号。") from None


def _protect_secret(secret: str) -> str:
    return _ENCRYPTION_PREFIX + base64.b64encode(_dpapi(secret.encode("utf-8"), False)).decode("ascii")


def _ciphertext(value) -> str:
    if not isinstance(value, str) or not value.startswith(_ENCRYPTION_PREFIX) or len(value) > 40000:
        raise InputError(_CORRUPT)
    try:
        if not base64.b64decode(value[len(_ENCRYPTION_PREFIX):], validate=True):
            raise ValueError()
    except (ValueError, UnicodeError):
        raise InputError(_CORRUPT) from None
    return value


def _unprotect_secret(value: str) -> str:
    _ciphertext(value)
    try:
        result = _dpapi(base64.b64decode(value[len(_ENCRYPTION_PREFIX):], validate=True), True).decode("utf-8")
    except (ValueError, UnicodeError):
        raise InputError(_CORRUPT) from None
    if not result:
        raise InputError(_CORRUPT)
    return _secret(result)


def _secret(value) -> str:
    if not isinstance(value, str):
        raise InputError("密钥必须是文本。")
    value = value.strip()
    if len(value) > 8192 or any(ord(c) < 33 or ord(c) > 126 for c in value):
        raise InputError("密钥须为不含空白的 ASCII 文本，且不超过 8192 字符。")
    return value


def _flag(data: dict, name: str) -> bool:
    value = data.get(name, False)
    if not isinstance(value, bool):
        raise InputError("清除密钥选项必须为布尔值。")
    return value


def _identifier(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}", value):
        raise InputError("模型配置 ID 须为 1–80 位字母、数字、下划线、点、冒号或连字符，并以字母或数字开头。")
    return value


def _has_controls(value: str) -> bool:
    return any(unicodedata.category(c).startswith("C") for c in value)


def _base_url(value) -> str:
    try:
        return validate_base_url(value)
    except ZhihuError as error:
        # Configuration mistakes remain HTTP 400 through app's InputError
        # handler, while inference failures remain provider errors.
        raise InputError(str(error)) from None


def _profile(raw) -> dict:
    if not isinstance(raw, dict):
        raise InputError("每个模型配置必须是对象。")
    profile_id = _identifier(raw.get("id"))
    if profile_id in _BUILTIN_IDS or profile_id == "zhihu":
        raise InputError("自定义模型 ID 不得与内置模型或知乎密钥标识重复。")
    label, model, provider = raw.get("label"), raw.get("model"), raw.get("provider")
    if not isinstance(label, str) or not label.strip() or len(label) > 80 or _has_controls(label):
        raise InputError("模型显示名称须为 1–80 个字符且不含控制字符。")
    if not isinstance(model, str) or not 1 <= len(model) <= 200 or any(c.isspace() for c in model) or _has_controls(model):
        raise InputError("模型名称须为 1–200 个字符且不含空白或控制字符。")
    if not isinstance(provider, str) or provider not in {"zhihu", "openai_compatible"}:
        raise InputError("不支持该模型服务类型。")
    return {"id": profile_id, "label": label.strip(), "provider": provider, "model": model,
            "base_url": _base_url(raw.get("base_url")) if provider == "openai_compatible" else ""}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def _empty() -> dict:
    return {"version": 1, "zhihu_secret_encrypted": "", "models": [], "default_model": DEFAULT_MODEL}


class SettingsStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else Path(__file__).resolve().parent / ".local" / "settings.json"

    def _read(self) -> dict:
        try:
            with self.path.open("rb") as handle:
                data = handle.read(_MAX_FILE_BYTES + 1)
        except FileNotFoundError:
            return _empty()
        except OSError:
            raise InputError(_CORRUPT) from None
        try:
            if len(data) > _MAX_FILE_BYTES:
                raise ValueError()
            doc = json.loads(data, object_pairs_hook=_unique_object,
                             parse_constant=lambda value: (_ for _ in ()).throw(ValueError()))
            if not isinstance(doc, dict) or set(doc) != set(_empty()) or type(doc["version"]) is not int or doc["version"] != 1:
                raise ValueError()
            encrypted = doc["zhihu_secret_encrypted"]
            if encrypted != "":
                _unprotect_secret(encrypted)
            models = doc["models"]
            if not isinstance(models, list) or len(models) > 20:
                raise ValueError()
            ids = set(_BUILTIN_IDS)
            for raw in models:
                clean = _profile(raw)
                if set(raw) != set(clean) | {"api_key_encrypted"} or clean != {k: raw[k] for k in clean}:
                    raise ValueError()
                if clean["id"] in ids:
                    raise ValueError()
                ids.add(clean["id"])
                if raw["api_key_encrypted"] != "":
                    _unprotect_secret(raw["api_key_encrypted"])
                    if clean["provider"] == "zhihu":
                        raise ValueError()
            if doc["default_model"] not in ids:
                raise ValueError()
            return doc
        except (ValueError, TypeError, KeyError, RecursionError, UnicodeError):
            raise InputError(_CORRUPT) from None

    def _write(self, doc: dict):
        pending = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            data = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
            with tempfile.NamedTemporaryFile(mode="wb", prefix=".settings-", suffix=".tmp",
                                             dir=self.path.parent, delete=False) as handle:
                pending = Path(handle.name)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(pending, self.path)
        except OSError:
            raise InputError("本地配置保存失败，原配置未更改；请检查目录写入权限。") from None
        finally:
            if pending is not None:
                try:
                    pending.unlink(missing_ok=True)
                except OSError:
                    pass

    def _public(self, doc: dict) -> dict:
        saved = bool(doc["zhihu_secret_encrypted"])
        environment = bool(os.environ.get("ZHIHU_ACCESS_SECRET", "").strip())
        models = [dict(p, has_api_key=False) for p in BUILTIN_MODELS]
        for p in doc["models"]:
            models.append({k: p[k] for k in ("id", "label", "provider", "model", "base_url")} |
                          {"builtin": False, "has_api_key": bool(p["api_key_encrypted"])})
        return {"has_secret": saved or environment, "secret_source": "saved" if saved else "environment" if environment else "none",
                "saved_secret": saved, "models": models, "default_model": doc["default_model"]}

    def public_config(self) -> dict:
        with _LOCK:
            return self._public(self._read())

    def update(self, payload) -> dict:
        if not isinstance(payload, dict):
            raise InputError("配置必须为对象。")
        if set(payload) - {"zhihu_secret", "clear_zhihu_secret", "models", "default_model"}:
            raise InputError("配置含不支持的字段。")
        with _LOCK:
            doc = self._read()
            clear = _flag(payload, "clear_zhihu_secret")
            secret = _secret(payload.get("zhihu_secret", ""))
            if clear and secret:
                raise InputError("不能同时填写并清除知乎密钥。")
            if clear:
                doc["zhihu_secret_encrypted"] = ""
            elif secret:
                doc["zhihu_secret_encrypted"] = _protect_secret(secret)
            if "models" in payload:
                raw_models = payload["models"]
                if not isinstance(raw_models, list) or len(raw_models) > 20:
                    raise InputError("自定义模型必须为数组，且最多支持 20 项。")
                old_models = {p["id"]: p for p in doc["models"]}
                models, seen = [], set()
                for raw in raw_models:
                    profile = _profile(raw)
                    if profile["id"] in seen:
                        raise InputError("自定义模型 ID 不得重复。")
                    seen.add(profile["id"])
                    if set(raw) - {"id", "label", "provider", "model", "base_url", "api_key", "clear_api_key", "builtin", "has_api_key"}:
                        raise InputError("模型配置含不支持的字段。")
                    key, clear_key = _secret(raw.get("api_key", "")), _flag(raw, "clear_api_key")
                    if key and clear_key:
                        raise InputError("不能同时填写并清除模型密钥。")
                    previous = old_models.get(profile["id"])
                    endpoint_changed = previous is not None and (previous["provider"], previous["base_url"]) != (profile["provider"], profile["base_url"])
                    if endpoint_changed and previous["api_key_encrypted"] and not key and not clear_key:
                        raise InputError("模型接口地址或服务类型已改变，请重新填写 API Key 或明确清除密钥后保存。")
                    if profile["provider"] == "zhihu":
                        if key:
                            raise InputError("知乎模型共用 Access Secret，不需要独立 API Key。")
                        encrypted = ""
                    elif clear_key:
                        encrypted = ""
                    elif key:
                        encrypted = _protect_secret(key)
                    else:
                        encrypted = previous["api_key_encrypted"] if previous and not endpoint_changed else ""
                    models.append(dict(profile, api_key_encrypted=encrypted))
                doc["models"] = models
            ids = _BUILTIN_IDS | {p["id"] for p in doc["models"]}
            if "default_model" in payload:
                selected = payload["default_model"]
                if not isinstance(selected, str) or selected not in ids:
                    raise InputError("默认模型配置不存在，请重新选择。")
                doc["default_model"] = selected
            elif doc["default_model"] not in ids:
                doc["default_model"] = DEFAULT_MODEL
            self._write(doc)
            return self._public(doc)

    def zhihu_secret(self) -> str:
        with _LOCK:
            encrypted = self._read()["zhihu_secret_encrypted"]
            return _unprotect_secret(encrypted) if encrypted else _secret(os.environ.get("ZHIHU_ACCESS_SECRET", ""))

    def model_profile(self, id=None) -> dict:
        with _LOCK:
            doc = self._read()
            profile_id = doc["default_model"] if id is None else id
            for p in BUILTIN_MODELS:
                if p["id"] == profile_id:
                    return dict(p, api_key="", has_api_key=False)
            for p in doc["models"]:
                if p["id"] == profile_id:
                    encrypted = p["api_key_encrypted"]
                    result = {k: p[k] for k in ("id", "label", "provider", "model", "base_url")}
                    return dict(result, builtin=False, has_api_key=bool(encrypted),
                                api_key=_unprotect_secret(encrypted) if encrypted else "")
            raise InputError("模型配置不存在，请重新选择或添加配置。")

    def reveal(self, target) -> str:
        if not isinstance(target, str) or not target:
            raise InputError("请选择需要显示密钥的配置。")
        if target == "zhihu":
            return self.zhihu_secret()
        return self.model_profile(target)["api_key"]
