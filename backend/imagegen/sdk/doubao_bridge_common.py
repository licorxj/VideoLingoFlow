#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""豆包画布桥接（doubao-canvas-bridge 6680 HTTP API）共享客户端。

被 imagegen / videogen 的「豆包日免」SDK wrapper 共用，实现：

  * ``submit_task``：POST /v1/generate 或 /v1/video 提交异步任务，拿 ``task_id``
  * ``poll_task``：GET /v1/tasks/<id> 轮询到 ``succeeded`` / ``failed`` 终态
  * ``material_obj``：把本地路径 / URL / data URI / tos uri 转成桥接认识的素材对象
  * ``save_artifacts``：从 task.result.artifacts / task.assets 取产物并落盘

关键约定（取自桥接文档与 api_6680.py 源码）：

  * **业务错误多数是 HTTP 200 + ``ok:false``**，必须按 ``ok`` 字段判断成败；
  * 素材对象支持 ``uri/path/url/base64/data_uri`` 五种键，本地 ``path`` 由桥接内部上传换 uri；
  * 任务终态 ``succeeded`` / ``failed``，``queued`` 不等于开始执行；
  * 产物 artifact 含 ``url`` / ``uri`` / ``format``；assets 含 ``local_path`` / ``remote_url``，
    按「artifact.url → asset.local_path → asset.remote_url → /v1/asset_url 签名链接」顺序回退。

桥接只绑 127.0.0.1，无需 API Key；地址可用参数或 ``DOUBAO_BRIDGE_BASE_URL`` 覆盖。
"""
import os
import time
import shutil
import logging
from urllib.parse import urlparse

from backend.imagegen.imagegen_retry import request_with_retry, download_with_retry

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "http://127.0.0.1:6680"
VIDEO_EXTS = ("mp4", "webm", "mov", "mkv")
IMAGE_EXTS = ("png", "jpg", "jpeg", "webp", "gif", "bmp", "heic")

# 桥接错误码业务含义（见文档 §6.1）
_ERROR_HINTS = {
    11005: "素材 uri 非法：须为 tos-cn-i-…/… 对象路径；请用 path/url/base64/data_uri 让桥接先上传",
    11901: "画布身份缺失或会话过期；用 doubao_probe 探活，仅 expired 才需重新捕获会话",
    12001: "输入被内容策略拦截；改写提示词或参考图主体（与会话过期无关）",
    12002: "当日额度耗尽，或订阅专属模型未开会员；看 msg 含不含「订阅/专属」区分",
    12003: "该能力需画布上下文，或服务端暂不可用；可退避重试",
    12004: "输出被内容策略拦截；换主体/换风格，不是参数问题",
    710012002: "豆包服务端『系统错误』：若换账号、最简 payload 仍失败，属豆包/桥接侧故障；可稍后重试，或在桥接控制台对该账号执行 init-canvas 重建画布",
    400001: "桥接入参结构不符；检查字段类型与场景必填项",
    710012001: "进程内未加载会话 Cookie；先 doubao_probe 探活",
    710012000: "同上，常见于冷启动；桥接已做 _ensure_session 兜底",
}


class DoubaoBridgeError(RuntimeError):
    """桥接返回的业务/传输错误。"""

    def __init__(self, message: str, *, code=0, kind="", hint="", status=0):
        super().__init__(message)
        self.code = code
        self.kind = kind
        self.status = status
        self.hint = hint or _ERROR_HINTS.get(int(code or 0), "")

    def full_text(self) -> str:
        return str(self) + (f"（code={self.code}）" if self.code else "") \
            + (f"。{self.hint}" if self.hint else "")


def get_base_url(base_url: str = "") -> str:
    """桥接地址：参数 > 环境变量 ``DOUBAO_BRIDGE_BASE_URL`` > 默认本机 6680。"""
    return (
        (base_url or "").strip()
        or (os.environ.get("DOUBAO_BRIDGE_BASE_URL", "") or "").strip()
        or DEFAULT_BASE_URL
    ).rstrip("/")


def api_request(base_url: str, method: str, path: str, *, body: dict = None,
                timeout: float = 60.0) -> dict:
    """请求 ``/v1/*``；兼容 HTTP 错误与 ``ok:false`` 两种失败形态。"""
    url = f"{get_base_url(base_url)}{path}"
    headers = {"Content-Type": "application/json"}
    kwargs = {"headers": headers, "timeout": timeout}
    if body is not None:
        kwargs["json"] = body
    try:
        resp = request_with_retry(method, url, **kwargs)
    except Exception as e:  # noqa: BLE001
        raise DoubaoBridgeError(f"桥接请求失败: {e}") from e

    if resp.status_code >= 400:
        raise DoubaoBridgeError(
            f"桥接 HTTP {resp.status_code} {(resp.text or '')[:200]}", status=resp.status_code
        )
    try:
        data = resp.json()
    except ValueError as e:
        raise DoubaoBridgeError(f"桥接响应不是合法 JSON: {(resp.text or '')[:200]}") from e

    if isinstance(data, dict) and data.get("ok") is False:
        code = data.get("code") or 0
        msg = str(data.get("msg") or data.get("error") or "桥接返回错误")
        hint = str(data.get("hint") or "")
        detail = str(data.get("detail") or "")
        if detail and detail not in msg:
            msg = f"{msg} | {detail[:200]}"
        raise DoubaoBridgeError(msg, code=code, kind=str(data.get("error_kind") or ""), hint=hint)
    if not isinstance(data, dict):
        raise DoubaoBridgeError(f"桥接响应格式异常: {str(data)[:200]}")
    return data


def submit_task(base_url: str, endpoint: str, payload: dict, *, timeout: float = 60.0) -> str:
    """提交异步任务（``/v1/generate`` 或 ``/v1/video``），返回 ``task_id``。"""
    data = api_request(base_url, "POST", endpoint, body=payload, timeout=timeout)
    task_id = data.get("task_id") or data.get("id") or ""
    if not task_id:
        raise DoubaoBridgeError(f"提交任务未返回 task_id: {str(data)[:200]}")
    logger.info("豆包桥接: 任务已提交 task_id=%s status=%s scenario=%s",
                task_id, data.get("status"), payload.get("scenario"))
    return str(task_id)


def poll_task(base_url: str, task_id: str, *, timeout: float = 900.0,
              poll_interval: float = 2.0, on_progress=None) -> dict:
    """轮询任务到终态；成功返回 task 字典，失败抛 ``DoubaoBridgeError``。"""
    interval = max(0.5, float(poll_interval or 2.0))
    deadline = time.monotonic() + max(10.0, float(timeout or 900.0))
    last_status = ""
    while time.monotonic() < deadline:
        data = api_request(base_url, "GET", f"/v1/tasks/{task_id}", timeout=60)
        task = data.get("task") if isinstance(data.get("task"), dict) else data
        status = str(task.get("status") or "")
        if status != last_status:
            logger.info("豆包桥接: task=%s status=%s", task_id, status or "?")
            last_status = status
        if callable(on_progress):
            try:
                on_progress(50 if status == "running" else (5 if status == "queued" else 100), status)
            except Exception as e:  # noqa: BLE001
                logger.debug("豆包桥接: on_progress 异常: %s", e)

        if status == "succeeded":
            return task
        if status == "failed":
            code = task.get("error_code") or 0
            err = task.get("error") or ""
            attempts = (task.get("result") or {}).get("attempts") if isinstance(task.get("result"), dict) else None
            detail = " | ".join(str(x) for x in (err, attempts) if x)
            raise DoubaoBridgeError(
                f"豆包生成失败{': ' + detail if detail else ''}", code=code,
                hint=_ERROR_HINTS.get(int(code or 0), ""),
            )
        if status and status not in ("queued", "running"):
            logger.warning("豆包桥接: task=%s 出现非预期状态 %s，继续轮询", task_id, status)
        time.sleep(interval)
    raise TimeoutError(f"豆包桥接: 任务轮询超时(>{timeout}s) task_id={task_id}")


def material_obj(ref) -> dict:
    """把参考素材转成桥接认识的素材对象。

    桥接内部 ``_prepare_assets`` / ``_prepare_origin`` 会把非 uri 素材上传换 uri，
    因此本地路径直接传 ``{"path": ...}`` 即可（图片上限 30MB）。
    """
    text = str(ref or "").strip()
    if not text:
        return {}
    if text.startswith(("http://", "https://")):
        return {"url": text}
    if text.startswith("data:"):
        return {"data_uri": text}
    if text.startswith("tos-cn-i-"):
        return {"uri": text}
    return {"path": text}


def _is_url(text: str) -> bool:
    return str(text or "").startswith(("http://", "https://"))


def _norm_ext(artifact: dict, kind: str) -> str:
    allowed = IMAGE_EXTS if kind == "image" else VIDEO_EXTS
    ext = str(artifact.get("format") or "").strip().lower()
    if ext in allowed:
        return "jpg" if ext == "jpeg" else ext
    url = str(artifact.get("url") or "")
    if url:
        suffix = os.path.splitext(urlparse(url).path)[1].lstrip(".").lower()
        if suffix in allowed:
            return "jpg" if suffix == "jpeg" else suffix
    return "png" if kind == "image" else "mp4"


def _artifacts_of(task: dict) -> list:
    """从 task.result.artifacts 与 task.assets 汇总产物（去重 uri/url）。"""
    out: list = []
    result = task.get("result") if isinstance(task.get("result"), dict) else {}
    for item in (result.get("artifacts") or []):
        if isinstance(item, dict):
            out.append(dict(item))
    for item in (task.get("assets") or []):
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").lower()
        if kind and kind not in ("image", "video"):
            continue
        out.append({
            "type": kind,
            "uri": item.get("uri"),
            "url": item.get("remote_url"),
            "local_path": item.get("local_path"),
            "format": item.get("format"),
            "asset_id": item.get("asset_id"),
        })
    seen = set()
    unique = []
    for item in out:
        key = (str(item.get("uri") or ""), str(item.get("url") or ""))
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def save_artifacts(base_url: str, task: dict, output_dir: str, *, kind: str,
                   account: str = "") -> list:
    """把任务产物落盘为 ``output_{i}.{ext}``，返回本地路径列表。

    回退顺序：``artifact.url`` → ``asset.local_path``（桥接已下载）→
    ``asset.remote_url`` → ``POST /v1/asset_url`` 取签名直链。
    """
    os.makedirs(output_dir, exist_ok=True)
    saved = []
    for artifact in _artifacts_of(task):
        try:
            dst = os.path.join(output_dir, f"output_{len(saved)}.{_norm_ext(artifact, kind)}")
            url = str(artifact.get("url") or "")
            local = str(artifact.get("local_path") or "")
            uri = str(artifact.get("uri") or "")

            if local and os.path.isfile(local):
                if os.path.abspath(local) != os.path.abspath(dst):
                    shutil.copyfile(local, dst)
            elif _is_url(url):
                download_with_retry(url, dst, timeout=300)
            elif uri:
                payload = {
                    "uri": uri,
                    "type": "video" if kind == "video" else "image",
                    "format": "jpeg" if kind == "image" else "png",
                    "expire_second": 3600,
                }
                if account:
                    payload["account"] = account
                signed = api_request(base_url, "POST", "/v1/asset_url", body=payload, timeout=60)
                urls = signed.get("file_urls") or []
                main = str((urls[0].get("main_url") if urls else "") or "")
                back = str((urls[0].get("back_url") if urls else "") or "")
                target = main or back
                if not target:
                    raise RuntimeError(f"asset_url 未返回直链: {str(signed)[:200]}")
                download_with_retry(target, dst, timeout=300)
            else:
                raise RuntimeError(f"产物无可用 URL/uri/local_path: {str(artifact)[:200]}")
            saved.append(dst)
        except Exception as e:  # noqa: BLE001
            logger.error("豆包桥接: 产物落盘失败: %s", e)
    return saved


def upload_material(base_url: str, ref, *, account: str = "", timeout: float = 60.0) -> str:
    """把本地素材上传到桥接，返回 ``tos-cn-i-…`` uri（供 API 设置页上传端点使用）。"""
    obj = material_obj(ref)
    if not obj:
        return ""
    if "uri" in obj:
        return obj["uri"]
    payload = dict(obj)
    if account:
        payload["account"] = account
    data = api_request(base_url, "POST", "/v1/upload", body=payload, timeout=timeout)
    uri = str(data.get("uri") or "")
    if not uri:
        raise DoubaoBridgeError(f"上传未返回 uri: {str(data)[:200]}")
    return uri


def server_status(base_url: str) -> dict:
    """健康检查（不触发生成）。"""
    try:
        return api_request(base_url, "GET", "/v1/server/status", timeout=10)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e), "base_url": get_base_url(base_url)}


def list_scenarios(base_url: str) -> dict:
    """拉取场景/模型清单（供 list_models 用）。"""
    try:
        return api_request(base_url, "GET", "/v1/scenarios", timeout=15)
    except Exception as e:  # noqa: BLE001
        logger.warning("豆包桥接: 拉取场景清单失败: %s", e)
        return {}
