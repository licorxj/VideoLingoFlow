#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「豆包日免」生视频接口：通过本机 doubao-canvas-bridge 6680 HTTP API 调用豆包画布。

对接端点（详见 ``X:/agent/doubao-canvas-bridge/docs/外部API调用指南.md``）：

  * ``POST /v1/video`` 提交异步任务（``workspace_video=false``走 task 通道，更稳定）
  * ``GET  /v1/tasks/<task_id>`` 轮询到 ``succeeded`` / ``failed`` 终态
  * ``POST /v1/upload`` 本地图片上传换 uri（图片上限 30MB；视频/音频素材桥接不支持）

本模块是 videogen 工厂约定的 ``sdk_function`` 入口：``generate(...)`` 返回本地文件路径列表。

能力映射（项目 mode → 桥接 scenario）：

| 项目 mode | 桥接 scenario | 素材字段 |
|---|---|---|
| ``txt2video`` | ``text_to_video`` | — |
| ``img2video`` | ``image_to_video`` | ``origin_image`` |
| ``flf2video`` | ``multi_image_to_video`` | ``images``（首帧、尾帧） |
| ``autovideo`` | ``multi_image_to_video`` | ``images``（桥接不支持视频/音频参考，忽略并告警） |

桥接视频 ``video_param`` 只接受 ``duration`` / ``ratio``；``resolution`` 由豆包侧决定，
本项目在 payload 里**不传** resolution（源码 operation.py 会显式丢弃）。

`CLOUD = True`：生视频算力在豆包云端，不占本机 GPU。
"""
import logging

from backend.imagegen.sdk import doubao_bridge_common as bridge

logger = logging.getLogger(__name__)

CLOUD = True

DEFAULT_BASE_URL = bridge.DEFAULT_BASE_URL

# 非订阅视频模型（来自 /v1/scenarios 的 models.video）
MODEL_OPTIONS = [
    "Seedance 2.0",
    "Seedance 2.0 Fast",
    "Seedance 2.5",
    "Seedance 2.5 Flash",
]
DEFAULT_MODEL = "Seedance 2.0"          # 桥接默认视频模型

RATIOS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
SECONDS_MIN, SECONDS_MAX, SECONDS_DEFAULT = 2, 30, 5

_MODE_MAP = {
    "txt2video": ("text_to_video", "none"),
    "img2video": ("image_to_video", "origin"),
    "flf2video": ("multi_image_to_video", "images"),
    "autovideo": ("multi_image_to_video", "images"),
}

MAX_VIDEOS = 3                          # 桥接一次一条，多条串行创建任务


def _plan(mode: str, ref_images: list, ref_videos: list, ref_audios: list):
    """项目 mode → 桥接场景/素材字段；素材不足时降级为 text_to_video。"""
    scenario, field = _MODE_MAP.get(str(mode or "").strip().lower(), ("text_to_video", "none"))
    if ref_videos or ref_audios:
        logger.warning(
            "豆包日免: 桥接仅支持图片参考，已忽略 %d 个参考视频 / %d 段参考音频；"
            "如需视频/音频参考请改用 Seedance 原生接口",
            len(ref_videos or []), len(ref_audios or []),
        )
    if field == "origin" and not ref_images:
        logger.warning("豆包日免: 模式 %s 需要首帧图但未提供，降级为 text_to_video", mode)
        return "text_to_video", "none"
    if field == "images" and not ref_images:
        logger.warning("豆包日免: 模式 %s 需要参考图但未提供，降级为 text_to_video", mode)
        return "text_to_video", "none"
    return scenario, field


def _norm_ratio(ratio: str) -> str:
    value = str(ratio or "").strip()
    if not value or value.lower() == "auto":
        return "16:9"
    if value not in RATIOS:
        logger.warning("豆包日免: 不支持的比例 %s，回落 16:9", value)
        return "16:9"
    return value


def _norm_duration(duration) -> int:
    try:
        value = int(float(duration))
    except (TypeError, ValueError):
        value = SECONDS_DEFAULT
    return max(SECONDS_MIN, min(SECONDS_MAX, value))


def generate(prompt, output_dir, model="", negative_prompt="", resolution="720P",
             ratio="16:9", duration=5, num_videos=1, ref_images=None, ref_videos=None,
             ref_audios=None, audio=None, mode="txt2video", api_key="", **kwargs):
    """「豆包日免」生视频入口（供 videogen 工厂调用）。

    Args:
        prompt: 提示词（多图场景可用 ``{{ref:N}}`` 指代参考图）
        output_dir: 落盘目录
        model: 桥接模型显示名，默认 ``Seedance 2.0``
        negative_prompt: 负向提示词（桥接无独立字段，拼进 prompt 尾部）
        resolution: 仅作兼容占位，桥接视频不接受该字段（由豆包侧决定）
        ratio: 画幅比例，写入 video_param.ratio
        duration: 秒数，写入 video_param.duration
        num_videos: 条数（桥接一次一条，串行多次，上限 3）
        ref_images: 参考图/首帧（本地路径 / http(s) URL / data URI / tos uri）
        ref_videos / ref_audios: 桥接不支持，忽略并告警
        audio: 桥接无独立开关，忽略
        mode: ``txt2video`` / ``img2video`` / ``flf2video`` / ``autovideo``
        api_key: 忽略（本机桥接无鉴权）
        **kwargs: base_url / account / workspace_video / remove_watermark / timeout /
                  poll_interval / poll_timeout / on_progress

    Returns:
        本地文件路径列表；失败返回空列表。
    """
    base_url = bridge.get_base_url(kwargs.get("base_url", ""))
    account = str(kwargs.get("account") or "").strip()
    timeout = float(kwargs.get("timeout") or 600)
    poll_interval = float(kwargs.get("poll_interval") or 2.0)
    poll_timeout = float(kwargs.get("poll_timeout") or 1200)
    workspace_video = kwargs.get("workspace_video", False)
    if isinstance(workspace_video, str):
        workspace_video = workspace_video.strip().lower() in ("1", "true", "yes", "on")
    remove_watermark = kwargs.get("remove_watermark", True)
    if isinstance(remove_watermark, str):
        remove_watermark = remove_watermark.strip().lower() in ("1", "true", "yes", "on")

    refs = [r for r in (ref_images or []) if r]
    scenario, material_field = _plan(mode, refs, ref_videos, ref_audios)
    chosen_model = (model or "").strip() or DEFAULT_MODEL

    full_prompt = str(prompt or "").strip()
    if negative_prompt:
        full_prompt = f"{full_prompt}\nAvoid: {negative_prompt}".strip()
    if material_field == "images" and refs and "{{ref:" not in full_prompt:
        full_prompt += "\n" + " ".join(f"{{{{ref:{i}}}}}" for i in range(1, len(refs) + 1))

    payload = {
        "scenario": scenario,
        "prompt": full_prompt,
        "model": chosen_model,
        "ratio": _norm_ratio(ratio),
        "duration": _norm_duration(duration),
        "workspace_video": bool(workspace_video),
        "remove_watermark": bool(remove_watermark),
        "timeout": int(timeout),
    }
    if account:
        payload["account"] = account

    if material_field == "origin":
        payload["origin_image"] = bridge.material_obj(refs[0])
    elif material_field == "images":
        payload["images"] = [bridge.material_obj(r) for r in refs]

    count = max(1, min(int(num_videos or 1), MAX_VIDEOS))
    logger.info("豆包日免: base=%s scenario=%s model=%s ratio=%s duration=%ss workspace=%s refs=%d n=%d",
                base_url, scenario, chosen_model, payload["ratio"], payload["duration"],
                payload["workspace_video"], len(refs), count)

    try:
        saved = []
        for _ in range(count):
            task_id = bridge.submit_task(base_url, "/v1/video", payload, timeout=60)
            task = bridge.poll_task(
                base_url, task_id, timeout=poll_timeout,
                poll_interval=poll_interval, on_progress=kwargs.get("on_progress"),
            )
            saved.extend(bridge.save_artifacts(base_url, task, output_dir, kind="video", account=account))
            if not saved:
                logger.warning("豆包日免: 任务 %s 未产出视频，停止后续请求", task_id)
                break
        return saved
    except Exception as e:  # noqa: BLE001
        logger.error("豆包日免: 生视频失败: %s", e)
        import traceback
        traceback.print_exc()
        return []


# ── 辅助能力 ─────────────────────────────────────────────────────────────────
def upload_file(file_path_or_url, api_key: str = "", base_url: str = "", **kwargs) -> str:
    """上传本地**图片**换 tos uri（桥接 /v1/upload 只接受图片，上限 30MB）。"""
    return bridge.upload_material(
        base_url, file_path_or_url, account=str(kwargs.get("account") or ""),
        timeout=float(kwargs.get("timeout") or 60),
    )


def list_models(api_key: str = "", base_url: str = "", **kwargs) -> list:
    """优先读桥接实时模型清单（过滤订阅模型），失败回退内置列表。"""
    data = bridge.list_scenarios(base_url)
    models = data.get("models") or {}
    names = [
        m.get("name") for m in (models.get("video") or [])
        if isinstance(m, dict) and m.get("name") and not m.get("subscription")
    ]
    return names or list(MODEL_OPTIONS)


def health(api_key: str = "", base_url: str = "", **kwargs) -> dict:
    """桥接健康检查（``GET /v1/server/status``，不触发生成）。"""
    result = bridge.server_status(base_url)
    result.setdefault("model", DEFAULT_MODEL)
    return result
