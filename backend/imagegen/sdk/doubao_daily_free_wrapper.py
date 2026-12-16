#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「豆包日免」生图接口：通过本机 doubao-canvas-bridge 6680 HTTP API 调用豆包画布。

对接端点（详见 ``X:/agent/doubao-canvas-bridge/docs/外部API调用指南.md``）：

  * ``POST /v1/generate`` 提交异步任务（立即返回 task_id，status=queued）
  * ``GET  /v1/tasks/<task_id>`` 轮询到 ``succeeded`` / ``failed`` 终态
  * ``POST /v1/upload`` 本地素材上传换 ``tos-cn-i-…`` uri（由桥接内部自动处理，通常无需显式调用）

本模块是 imagegen 工厂约定的 ``sdk_function`` 入口：``generate(...)`` 返回本地文件路径列表。

能力映射（项目 mode → 桥接 scenario）：

| 项目 mode | 桥接 scenario | 素材字段 |
|---|---|---|
| ``txt2img`` / ``grid`` / ``websearch`` | ``text_to_image`` | — |
| ``img2img`` | ``image_to_image`` | ``origin_image`` |
| ``fusion`` / ``i2grid`` / ``refs2grid`` | ``reference_to_image`` | ``images`` + prompt 内 ``{{ref:N}}`` |

素材对象支持 ``path`` / ``url`` / ``data_uri`` / ``uri``：本地路径由桥接内部上传换 uri
（图片上限 30MB），无需本项目再转 base64。桥接只绑 ``127.0.0.1``，**不需要 API Key**。

`CLOUD = True`：生图算力在豆包云端，不占本机 GPU。
"""
import logging

from backend.imagegen.sdk import doubao_bridge_common as bridge

logger = logging.getLogger(__name__)

CLOUD = True

DEFAULT_BASE_URL = bridge.DEFAULT_BASE_URL

# 非订阅模型（来自 /v1/scenarios 的 models.image，subscription=false）
MODEL_OPTIONS = [
    "Seedream 5.5",
    "Seedream 5.0 Flash",
    "Seedream 4.5",
    "Seedream 4.0",
    "Seedream 5.0 Lite",
]
DEFAULT_MODEL = "Seedream 5.0 Flash"   # 桥接历史默认；5.5 是 UI 默认但每次消耗更高

RESOLUTIONS = ("1K", "2K", "4K")
ASPECT_RATIOS = ("1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9")

# 项目 mode → 桥接场景 / 素材字段
_MODE_MAP = {
    "txt2img": ("text_to_image", "none"),
    "grid": ("text_to_image", "none"),
    "websearch": ("text_to_image", "none"),
    "img2img": ("image_to_image", "origin"),
    "fusion": ("reference_to_image", "images"),
    "i2grid": ("reference_to_image", "images"),
    "refs2grid": ("reference_to_image", "images"),
}

MAX_IMAGES = 3                          # 桥接一次一张，多张串行创建任务


def _plan(mode: str, ref_images: list):
    """把项目 mode 映射为桥接场景与素材字段；素材不足时自动降级。"""
    scenario, field = _MODE_MAP.get(str(mode or "").strip().lower(), ("text_to_image", "none"))
    if field == "origin":
        if not ref_images:
            logger.warning("豆包日免: 模式 %s 需要一张输入图但未提供，降级为 text_to_image", mode)
            return "text_to_image", "none"
        return scenario, field
    if field == "images":
        if not ref_images:
            logger.warning("豆包日免: 模式 %s 需要参考图但未提供，降级为 text_to_image", mode)
            return "text_to_image", "none"
        return scenario, field
    return scenario, field


def generate(prompt, output_dir, model="", negative_prompt="", resolution="1K",
             aspect_ratio="1:1", num_images=1, ref_images=None, mode="txt2img",
             api_key="", **kwargs):
    """「豆包日免」生图入口（供 imagegen 工厂调用）。

    Args:
        prompt: 提示词（reference_to_image 场景可用 ``{{ref:1}}`` / ``{{ref:2}}`` 指代参考图）
        output_dir: 落盘目录
        model: 桥接模型显示名，默认 ``Seedream 5.0 Flash``（非订阅）
        negative_prompt: 负向提示词（桥接 images.generate 无独立字段，拼进 prompt 尾部）
        resolution: ``1K`` / ``2K`` / ``4K``，写入 image_param.resolution
        aspect_ratio: 比例，写入 image_param.ratio
        num_images: 张数（桥接一次一张，串行多次，上限 3）
        ref_images: 参考图（本地路径 / http(s) URL / data URI / tos uri）
        mode: 项目生图模式（见模块头部映射表）
        api_key: 忽略（本机桥接无鉴权）
        **kwargs: base_url / account / remove_watermark / timeout / poll_interval /
                  poll_timeout / on_progress（由 custom_params / sdk_extra_args 透传）

    Returns:
        本地文件路径列表；失败返回空列表。
    """
    base_url = bridge.get_base_url(kwargs.get("base_url", ""))
    account = str(kwargs.get("account") or "").strip()
    timeout = float(kwargs.get("timeout") or 600)
    poll_interval = float(kwargs.get("poll_interval") or 2.0)
    poll_timeout = float(kwargs.get("poll_timeout") or 900)
    remove_watermark = kwargs.get("remove_watermark", True)
    if isinstance(remove_watermark, str):
        remove_watermark = remove_watermark.strip().lower() in ("1", "true", "yes", "on")

    refs = [r for r in (ref_images or []) if r]
    scenario, material_field = _plan(mode, refs)
    chosen_model = (model or "").strip() or DEFAULT_MODEL

    full_prompt = str(prompt or "").strip()
    if negative_prompt:
        full_prompt = f"{full_prompt}\nAvoid: {negative_prompt}".strip()
    if material_field == "images" and refs and "{{ref:" not in full_prompt:
        # 桥接约定多图用 {{ref:N}} 指代；未写时补一版占位，避免素材传了却未被引用
        full_prompt += "\n" + " ".join(f"{{{{ref:{i}}}}}" for i in range(1, len(refs) + 1))

    payload = {
        "scenario": scenario,
        "prompt": full_prompt,
        "model": chosen_model,
        "ratio": str(aspect_ratio or "1:1"),
        "resolution": str(resolution or "1K"),
        "remove_watermark": bool(remove_watermark),
        "timeout": int(timeout),
    }
    if account:
        payload["account"] = account

    if material_field == "origin":
        payload["origin_image"] = bridge.material_obj(refs[0])
    elif material_field == "images":
        payload["images"] = [bridge.material_obj(r) for r in refs]

    count = max(1, min(int(num_images or 1), MAX_IMAGES))
    logger.info("豆包日免: base=%s scenario=%s model=%s ratio=%s res=%s refs=%d n=%d",
                base_url, scenario, chosen_model, payload["ratio"], payload["resolution"],
                len(refs), count)

    try:
        saved = []
        for _ in range(count):
            task_id = bridge.submit_task(base_url, "/v1/generate", payload, timeout=60)
            task = bridge.poll_task(
                base_url, task_id, timeout=poll_timeout,
                poll_interval=poll_interval, on_progress=kwargs.get("on_progress"),
            )
            saved.extend(bridge.save_artifacts(base_url, task, output_dir, kind="image", account=account))
            if not saved:
                logger.warning("豆包日免: 任务 %s 未产出图片，停止后续请求", task_id)
                break
        return saved
    except Exception as e:  # noqa: BLE001
        logger.error("豆包日免: 生图失败: %s", e)
        import traceback
        traceback.print_exc()
        return []


# ── 辅助能力 ─────────────────────────────────────────────────────────────────
def upload_file(file_path_or_url, api_key: str = "", base_url: str = "", **kwargs) -> str:
    """上传本地素材换 tos uri（供 ``POST /{iface_id}/upload`` 端点使用）。"""
    return bridge.upload_material(
        base_url, file_path_or_url, account=str(kwargs.get("account") or ""),
        timeout=float(kwargs.get("timeout") or 60),
    )


def list_models(api_key: str = "", base_url: str = "", **kwargs) -> list:
    """优先读桥接实时模型清单（过滤订阅模型），失败回退内置列表。"""
    data = bridge.list_scenarios(base_url)
    models = data.get("models") or {}
    names = [
        m.get("name") for m in (models.get("image") or [])
        if isinstance(m, dict) and m.get("name") and not m.get("subscription")
    ]
    return names or list(MODEL_OPTIONS)


def health(api_key: str = "", base_url: str = "", **kwargs) -> dict:
    """桥接健康检查（``GET /v1/server/status``，不触发生成）。"""
    result = bridge.server_status(base_url)
    result.setdefault("model", DEFAULT_MODEL)
    return result
