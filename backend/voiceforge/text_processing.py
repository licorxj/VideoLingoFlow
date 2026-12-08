import json
import re

from backend.llm.llm_client import LLMClient
from backend.voiceforge.prompting import (
    PROMPT_CHAPTER_SPLIT,
    PROMPT_DIALOGUE_EXTRACT,
    PROMPT_EMOTION_TAGGING,
    PROMPT_SENTENCE_SPLIT,
    assemble_prompt,
    limit_source,
    temperature_for,
)


def normalize_text(value: str):
    return re.sub(r"\s+", "", value or "")


def clean_text(value: str, chars_to_remove: str = "", wildcards: list[dict] | None = None, find_text: str = "", replace_text: str = ""):
    result = value or ""
    for item in wildcards or []:
        opening, closing = item.get("open", ""), item.get("close", "")
        if opening and closing:
            result = re.sub(re.escape(opening) + r"[\s\S]*?" + re.escape(closing), "", result)
    if chars_to_remove:
        result = result.translate(str.maketrans("", "", chars_to_remove))
    if find_text:
        result = result.replace(find_text, replace_text)
    return re.sub(r"\n{3,}", "\n\n", result).strip()


def split_text(value: str, symbols: list[str], max_length: int = 500):
    symbols = [item for item in symbols if item]
    if not symbols:
        raise ValueError("请至少选择一个分句符号")
    pattern = "(" + "|".join(re.escape(item) for item in sorted(symbols, key=len, reverse=True)) + ")"
    raw = re.split(pattern, value or "")
    result, current = [], ""
    for part in raw:
        current += part
        if part in symbols or len(current) >= max_length:
            item = current.strip()
            if item:
                result.append(item)
            current = ""
    if current.strip():
        result.append(current.strip())
    return result


def ai_split_sentences(value: str, max_length: int):
    source = limit_source(value)
    system_prompt, prompt = assemble_prompt(
        PROMPT_SENTENCE_SPLIT, {"max_length": max_length, "source": source}
    )
    if prompt is None:
        system_prompt = "你是文本分句助手。只能按原文切分，不得改写、删减或新增字符。严格返回 JSON：{\"sentences\":[\"原文片段\"]}。"
        prompt = f"最大单句长度：{max_length}\n原文：\n{source}"
    response = LLMClient().chat(PROMPT_SENTENCE_SPLIT, prompt, response_json=True, system_prompt=system_prompt, temperature=temperature_for(PROMPT_SENTENCE_SPLIT))
    items = response.get("sentences") if isinstance(response, dict) else None
    if not isinstance(items, list) or not all(isinstance(item, str) and item.strip() for item in items):
        raise ValueError("LLM 未返回有效分句结果")
    result = [item.strip() for item in items]
    if normalize_text("".join(result)) != normalize_text(source):
        raise ValueError("LLM 分句结果与原文不一致")
    return result


def ai_extract_dialogue(value: str, character_names: list[str], narration_mode: bool, narration_style: str):
    """仅从文本稿（小说、剧本等）中提取对话/旁白与说话人，不设计情绪与语气。"""
    source = limit_source(value)
    system_prompt, prompt = assemble_prompt(
        PROMPT_DIALOGUE_EXTRACT,
        {
            "narration_mode": "旁白加对话" if narration_mode else "仅对话",
            "narration_style": narration_style,
            "character_names": ", ".join(character_names),
            "source": source,
        },
    )
    if prompt is None:
        system_prompt = (
            "你是配音剧本对话提取助手。你的唯一职责是从文本稿（小说、剧本等）中提取需要朗读的对话与旁白，"
            "并为每句标注说话人。不要设计、猜测或输出任何情绪、语气、音色信息。"
            "严格返回 JSON：{\"characters\":[{\"name\":\"角色名\",\"character_type\":\"角色类型\",\"note\":\"说明\"}],"
            "\"sentences\":[{\"speaker\":\"角色或旁白\",\"text\":\"原文朗读文本\"}]}。不得输出 Markdown。"
        )
        prompt = f"模式：{'旁白加对话' if narration_mode else '仅对话'}\n旁白风格：{narration_style}\n已有角色：{', '.join(character_names)}\n原文：\n{source}"
    response = LLMClient().chat(PROMPT_DIALOGUE_EXTRACT, prompt, response_json=True, system_prompt=system_prompt, temperature=temperature_for(PROMPT_DIALOGUE_EXTRACT))
    if not isinstance(response, dict) or not isinstance(response.get("sentences"), list):
        raise ValueError("LLM 未返回有效对话结果")
    sentences = []
    for item in response["sentences"]:
        if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
            # 只保留说话人与文本；情绪/语气由「情绪设计」环节另行负责
            sentences.append({"speaker": str(item.get("speaker") or "旁白")[:100], "text": item["text"].strip()[:5000]})
    if not sentences:
        raise ValueError("LLM 未提取到可用配音文本")
    return {"characters": response.get("characters") if isinstance(response.get("characters"), list) else [], "sentences": sentences}


def ai_design_emotions(sentences: list[dict], emotion_tags: list[str]):
    """对已提取的对话逐句设计情绪与语气。

    emotion_tags 必须来自数据库 vf_emotion_tags 的既有标签，作为 LLM 输出的白名单：
    LLM 返回的情绪不在名单内时一律回退到默认标签，杜绝模型随意发挥。
    使用默认 LLM 接口（不指定自定义模型/接口，走全局大模型路由器）。
    """
    if not sentences:
        raise ValueError("没有可设计情绪的对话")
    allowed = [str(tag).strip() for tag in emotion_tags if str(tag).strip()]
    if not allowed:
        raise ValueError("请先在设置中配置情绪标签")
    # 回退标签优先选语义中性的既有标签，避免把「兴奋」等强情绪误设为默认
    default_emotion = next(
        (name for name in ("平静", "neutral", "中性") if name in allowed),
        allowed[0],
    )
    payload = [
        {"index": index, "speaker": str(item.get("speaker") or "旁白"), "text": str(item.get("text") or "")}
        for index, item in enumerate(sentences)
    ]
    source = limit_source(json.dumps(payload, ensure_ascii=False))
    tags_text = json.dumps(allowed, ensure_ascii=False)
    system_prompt, prompt = assemble_prompt(
        PROMPT_EMOTION_TAGGING,
        {"emotion_tags": tags_text, "sentences": source},
    )
    if prompt is None:
        system_prompt = (
            "你是配音导演，负责为已提取的对话逐句设计情绪与语气。"
            "情绪标签只能从给定的标签名单中选取，绝对不能自造标签；语气描述用简短中文说明。"
            "严格返回 JSON：{\"sentences\":[{\"index\":0,\"emotion\":\"名单内的标签\",\"tone_description\":\"中文语气说明\"}]}。"
            "index 必须与输入的句子序号一一对应，数量必须一致。不得输出 Markdown。"
        )
        prompt = f"可用情绪标签（只能从中选取）：\n{tags_text}\n待设计的对话（JSON 数组，index 为句子序号）：\n{source}"
    response = LLMClient().chat(PROMPT_EMOTION_TAGGING, prompt, response_json=True, system_prompt=system_prompt, temperature=temperature_for(PROMPT_EMOTION_TAGGING))
    items = response.get("sentences") if isinstance(response, dict) else None
    if not isinstance(items, list):
        raise ValueError("LLM 未返回有效情绪设计结果")
    by_index = {}
    for entry in items:
        if not isinstance(entry, dict):
            continue
        try:
            index = int(entry.get("index"))
        except (TypeError, ValueError):
            continue
        by_index[index] = entry
    designed = []
    for index, item in enumerate(sentences):
        entry = by_index.get(index) or {}
        emotion = str(entry.get("emotion") or "").strip()
        # 服务端白名单校验：非既有标签一律回退
        if emotion not in allowed:
            emotion = default_emotion
        designed.append({
            "index": index,
            "speaker": str(item.get("speaker") or "旁白"),
            "text": str(item.get("text") or ""),
            "emotion": emotion,
            "tone_description": str(entry.get("tone_description") or "").strip()[:1000],
        })
    return {"sentences": designed}


def ai_split_chapters(value: str, max_chars: int):
    source = limit_source(value)
    system_prompt, prompt = assemble_prompt(
        PROMPT_CHAPTER_SPLIT, {"max_chars": max_chars, "source": source}
    )
    if prompt is None:
        system_prompt = "你是文本章节规划助手。输出扁平章节，不要树结构。严格返回 JSON：{\"chapters\":[{\"title\":\"章节标题\",\"text\":\"原文片段\"}]}。章节文本只能来自原文，按顺序完整覆盖原文。"
        prompt = f"每章最多 {max_chars} 字。原文：\n{source}"
    response = LLMClient().chat(PROMPT_CHAPTER_SPLIT, prompt, response_json=True, system_prompt=system_prompt, temperature=temperature_for(PROMPT_CHAPTER_SPLIT))
    items = response.get("chapters") if isinstance(response, dict) else None
    if not isinstance(items, list):
        raise ValueError("LLM 未返回有效章节结果")
    chapters = [{"title": str(item.get("title") or f"章节 {index + 1}")[:200], "text": str(item.get("text") or "").strip()} for index, item in enumerate(items) if isinstance(item, dict) and str(item.get("text") or "").strip()]
    if not chapters or normalize_text("".join(item["text"] for item in chapters)) != normalize_text(source):
        raise ValueError("LLM 分章结果与原文不一致")
    return chapters
