"""s09_tts: Text-to-speech synthesis from JSON or pandas dubbing task sheets."""
import os
import shutil
import json
import csv
import wave
import struct
import time
from typing import Callable, Optional, List, Dict

try:
    import numpy as np
except ImportError:
    np = None
from backend.steps.base_step import BaseStep, find_artifact
from backend.config.config_manager import config
from backend.utils.audio_segmenter import split_audio_by_timestamps
from backend.utils.audio_speed import get_audio_duration as probe_audio_duration


class S09TTS(BaseStep):
    step_id = "s09_tts"
    step_name = "语音合成(TTS)"
    dependencies = ["s08_dub_task"]
    artifacts = ["cache/dub_audio", "cache/dub_temp"]

    @staticmethod
    def _get_canonical_dub_task_path(task_dir: str) -> str:
        return find_artifact(os.path.join(task_dir, "cache"), "dub_task.json") or ""

    @classmethod
    def _has_complete_tts_cache(cls, task_dir: str) -> bool:
        """判断 TTS 缓存是否完整。

        仅存在旧 wav 文件并不代表缓存可复用；还要求 dub_task.json 中
        每段都能对应到有效音频且 real_duration 已写回。
        """
        dub_task_path = cls._get_canonical_dub_task_path(task_dir)
        if not os.path.exists(dub_task_path):
            return False

        try:
            with open(dub_task_path, "r", encoding="utf-8") as f:
                dub_data = json.load(f)
        except Exception:
            return False

        segments = dub_data.get("segments", [])
        if not segments:
            return False

        valid_count = 0
        for i, seg in enumerate(segments):
            audio_rel = str(seg.get("audio_file") or f"cache/dub_temp/{i:04d}.wav").strip()
            audio_path = audio_rel if os.path.isabs(audio_rel) else os.path.join(task_dir, audio_rel)
            if not os.path.exists(audio_path) or os.path.getsize(audio_path) <= 0:
                return False

            try:
                real_dur = float(seg.get("real_duration", 0) or 0)
            except (TypeError, ValueError):
                real_dur = 0
            if real_dur <= 0:
                return False
            valid_count += 1

        return valid_count == len(segments)

    @staticmethod
    def _clear_downstream_fields(segments: List[Dict]) -> int:
        """移除下游步骤写回的临时字段，恢复为 TTS 的标准任务单。"""
        removable_fields = (
            "audio_file_adjusted",
            "adjusted_duration",
            "video_speed_ratio",
            "overflow",
            "need_truncate",
            "truncate_target_dur",
            "target_start",
            "target_end",
            "theory_gap",
            "new_start",
            "new_end",
        )
        cleared = 0
        for seg in segments:
            for field in removable_fields:
                if field in seg:
                    del seg[field]
                    cleared += 1
        return cleared

    def check_artifact(self, task_dir: str) -> bool:
        # 覆盖已有音频：跳过完成度检测，直接从头重新配音
        node_cfg = getattr(self, "_node_config", {}) or {}
        if node_cfg.get("overwrite_generate", False):
            return False

        cache_dir = os.path.join(task_dir, "cache")
        if not os.path.exists(cache_dir):
            return False

        # 仅有旧 wav 文件并不足以跳过；任务单也必须包含完整真实时长。
        if self._has_complete_tts_cache(task_dir):
            return True

        # 兼容旧缓存格式：legacy dub_audio 文件存在时，仍要求 canonical json 完整。
        legacy_audio_files = [
            f for f in os.listdir(cache_dir)
            if f.startswith("dub_audio_") and f.endswith(".wav")
        ]
        if legacy_audio_files and self._has_complete_tts_cache(task_dir):
            return True

        return False

    def validate_inputs(self, task_dir: str) -> bool:
        cache_dir = os.path.join(task_dir, "cache")
        return bool(
            find_artifact(cache_dir, "dub_task.json")
            or find_artifact(cache_dir, "dub_task.csv")
        )

    def rollback(self, task_dir: str):
        """重跑前清理产物。

        保留 ``cache/dub_temp`` 已生成的配音片段，避免单节点执行 / 断点续跑时
        把已配好的 wav 清掉；这些片段由 ``run()`` 按 ``overwrite_generate`` 复用或覆盖。
        """
        for artifact in self.artifacts:
            if artifact == "cache/dub_temp":
                continue
            path = os.path.join(task_dir, artifact)
            if os.path.isfile(path):
                os.remove(path)
            elif os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)

    @staticmethod
    def _to_float(value, default=0.0):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    @classmethod
    def _load_segments_from_csv(cls, csv_path: str):
        try:
            import pandas as pd

            rows = pd.read_csv(csv_path).fillna("").to_dict(orient="records")
        except Exception:
            with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))

        segments = []
        for index, row in enumerate(rows):
            read_text = str(row.get("read_text") or row.get("朗读文本") or row.get("text") or "").strip()
            segments.append({
                "index": int(cls._to_float(row.get("index"), index)),
                "text": str(row.get("text") or "").strip(),
                "read_text": read_text,
                "read_tone_desc": str(row.get("read_tone_desc") or row.get("朗读语气") or "").strip(),
                "start": cls._to_float(row.get("start")),
                "end": cls._to_float(row.get("end")),
                "duration": cls._to_float(row.get("duration"), cls._to_float(row.get("end")) - cls._to_float(row.get("start"))),
                "original_duration": cls._to_float(row.get("original_duration"), cls._to_float(row.get("duration"), 0.0)),
                "gap_after": cls._to_float(row.get("gap_after")),
                "speed_ratio": cls._to_float(row.get("speed_ratio"), 1.0),
                "audio_file": str(row.get("audio_file") or f"cache/dub_temp/{index:04d}.wav").strip(),
                "character_id": int(cls._to_float(row.get("character_id"), 0)),
                "read_character_id": int(cls._to_float(row.get("read_character_id"), cls._to_float(row.get("character_id"), 0))),
                "character_voice_desc": str(row.get("character_voice_desc") or "").strip(),
                "dialect": str(row.get("dialect") or row.get("方言") or "").strip(),
                "方言": str(row.get("方言") or row.get("dialect") or "").strip(),
            })
        return segments

    @classmethod
    def _load_dub_task(cls, task_dir: str, step_inputs: dict):
        pandas_path = step_inputs.get("pandas") or ""

        if pandas_path:
            if not os.path.isabs(pandas_path):
                pandas_path = os.path.join(task_dir, pandas_path)
            segments = cls._load_segments_from_csv(pandas_path)
            dub_data = {
                "segments": segments,
                "total_segments": len(segments),
            }
            canonical_json_path = find_artifact(os.path.join(task_dir, "cache"), "dub_task.json") or \
                os.path.join(task_dir, "cache", "dub_task.json")
            with open(canonical_json_path, "w", encoding="utf-8") as f:
                json.dump(dub_data, f, ensure_ascii=False, indent=2)
            return dub_data, canonical_json_path

        # 处理 text 端口（JSON 任务单）：兼容内存数据 / 文件路径 / 内联 JSON
        raw = step_inputs.get("text")
        if isinstance(raw, (dict, list)):
            dub_data = raw
            canonical_json_path = find_artifact(os.path.join(task_dir, "cache"), "dub_task.json") or \
                os.path.join(task_dir, "cache", "dub_task.json")
            with open(canonical_json_path, "w", encoding="utf-8") as f:
                json.dump(dub_data, f, ensure_ascii=False, indent=2)
            return dub_data, canonical_json_path
        if isinstance(raw, str) and raw.strip():
            v = raw.strip()
            candidates = []
            if os.path.isabs(v) and os.path.isfile(v):
                candidates.append(v)
            rel = os.path.join(task_dir, v)
            if os.path.isfile(rel):
                candidates.append(rel)
            if candidates:
                p = candidates[0]
                with open(p, "r", encoding="utf-8") as f:
                    return json.load(f), p
            try:
                data = json.loads(v)
                canonical_json_path = find_artifact(os.path.join(task_dir, "cache"), "dub_task.json") or \
                    os.path.join(task_dir, "cache", "dub_task.json")
                with open(canonical_json_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                return data, canonical_json_path
            except json.JSONDecodeError:
                raise ValueError(f"TTS 任务单 JSON 解析失败：{v[:60]}")

        # 回退：读取 cache 默认 dub_task.json
        fallback = find_artifact(os.path.join(task_dir, "cache"), "dub_task.json") or \
            os.path.join(task_dir, "cache", "dub_task.json")
        with open(fallback, "r", encoding="utf-8") as f:
            return json.load(f), fallback

    def _create_placeholder_audio(self, text: str, output_path: str, duration: float):
        """Create a placeholder silent WAV file using wave module."""
        sample_rate = 16000
        num_samples = int(sample_rate * duration)

        with wave.open(output_path, 'w') as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(sample_rate)
            for _ in range(num_samples):
                wav_file.writeframes(struct.pack('<h', 0))

    def _parse_tts_config(self) -> Dict:
        """解析TTS配置参数"""
        node_cfg = getattr(self, "_node_config", {}) or {}

        # 处理tts_mode为数组的情况，取第一个值
        tts_mode_raw = node_cfg.get("tts_mode", ["preset_voice"])
        if isinstance(tts_mode_raw, list):
            tts_mode = tts_mode_raw[0] if tts_mode_raw else "preset_voice"
        else:
            tts_mode = tts_mode_raw

        tts_config = {
            "mode": tts_mode,
            "engine": node_cfg.get("tts_engine") or config.get("tts.method") or "edge_tts",
            "model": node_cfg.get("tts_model") or "",
            "clone_source": node_cfg.get("clone_source", "fixed"),
            "cc_colloquial_desc": str(node_cfg.get("cc_colloquial_desc") or "").strip(),
            "ref_audio_path": node_cfg.get("ref_audio_path", ""),
            "ref_audio_roles": [
                node_cfg.get("ref_audio_role_1", ""),
                node_cfg.get("ref_audio_role_2", ""),
                node_cfg.get("ref_audio_role_3", ""),
                node_cfg.get("ref_audio_role_4", ""),
            ],
            "voice_roles": [
                node_cfg.get("voice_role_1", ""),
                node_cfg.get("voice_role_2", ""),
                node_cfg.get("voice_role_3", ""),
                node_cfg.get("voice_role_4", ""),
            ],
            "voice_design_roles": [
                node_cfg.get("voice_design_role_1_desc", ""),
                node_cfg.get("voice_design_role_2_desc", ""),
                node_cfg.get("voice_design_role_3_desc", ""),
                node_cfg.get("voice_design_role_4_desc", ""),
            ],
        }

        print(f"\n{'='*60}")
        print(f"[TTS] 配置参数:")
        print(f"  - TTS模式: {tts_config['mode']}")
        print(f"  - 配音引擎: {tts_config['engine']}")
        print(f"  - 克隆来源: {tts_config['clone_source']}")
        print(f"  - 参考音频: {tts_config['ref_audio_path'] or '(未设置)'}")
        print(f"  - 角色音频: {[a or '(未设置)' for a in tts_config['ref_audio_roles']]}")
        print(f"  - 预置音色: {[v or '(未设置)' for v in tts_config['voice_roles']]}")
        print(f"  - 音色描述: {[d or '(未设置)' for d in tts_config['voice_design_roles']]}")
        print(f"{'='*60}\n")

        return tts_config

    def _validate_engine_capability(self, engine_id: str, mode: str):
        """验证TTS引擎是否支持指定模式"""
        from backend.tts.tts_interface_manager import get_tts_interface_manager

        manager = get_tts_interface_manager()
        iface = manager.get(engine_id)

        if not iface:
            raise ValueError(f"TTS引擎 '{engine_id}' 不存在")

        modes = iface.get("config", {}).get("modes", {})
        if mode not in modes or not modes[mode].get("enabled"):
            supported = [m for m, cfg in modes.items() if cfg.get("enabled")]
            supported_str = ", ".join(supported) if supported else "无"
            raise ValueError(
                f"TTS引擎 '{iface.get('name')}' 不支持 '{mode}' 模式。"
                f"支持的模式: {supported_str}"
            )

        print(f"[TTS] 引擎能力验证通过: {engine_id} 支持 {mode}")
        return True

    @staticmethod
    def _is_untimed(segments: List[Dict]) -> bool:
        """判断是否为「无时间戳」的一般文本配音模式。

        只要存在任一段缺少 start/end/duration 时间戳（为 None 或 <=0），
        即视为无时间轴配音：跳过调速与字幕缩减，且不做参考音频切割
        （逐段参考切割依赖原始音频时间戳，必须在配音前完成）。
        """
        for seg in segments:
            start = seg.get("start")
            end = seg.get("end")
            duration = seg.get("duration")
            if start is None or end is None or duration is None:
                return True
            try:
                if float(start) <= 0 and float(end) <= 0:
                    return True
            except (TypeError, ValueError):
                return True
        return False

    def _resolve_source_audio(self, task_dir: str, step_inputs: dict = None) -> Optional[str]:
        """解析用于切割参考音频的原始音频路径。

        - 优先使用连线传入的 source_audio 输入点
        - 回退到任务缓存中常见的原始/人声音频文件
        """
        step_inputs = step_inputs or {}
        src = step_inputs.get("source_audio") or ""
        if src:
            src_abs = src if os.path.isabs(src) else os.path.join(task_dir, src)
            if os.path.exists(src_abs):
                return src_abs

        cache_dir = os.path.join(task_dir, "cache")
        audio_candidates = [
            os.path.join(cache_dir, "vocal.wav"),
            os.path.join(cache_dir, "extracted_audio.wav"),
            find_artifact(os.path.join(task_dir, "output"), "extracted_audio.wav"),
        ]
        for path in audio_candidates:
            if path and os.path.exists(path):
                return path
        return None

    def _extract_reference_audio(self, segments: List[Dict], task_dir: str,
                                 source_audio: str = None) -> Dict[int, str]:
        """按句子时间段切割原始音频作为参考音频（要求 segments 必须带时间戳）

        切割发生在配音之前：参考音频取自原始音频的 start/end 时间轴，
        与配音完成后才产生的 real_duration 无关，因此无时间戳时不做切割。

        Args:
            segments: 配音片段列表（必须带 start/end 时间戳）
            task_dir: 任务目录
            source_audio: 指定原始音频路径（连线传入的 source_audio），为空则自动查找

        Returns:
            Dict[int, str]: {segment_index: ref_audio_path}
        """
        audio_path = source_audio or self._resolve_source_audio(task_dir)
        if not audio_path:
            print("[TTS] 警告: 未找到原始音频文件，无法切割参考音频")
            return {}

        # 创建参考音频目录
        ref_dir = os.path.join(task_dir, "cache", "refe")

        print(f"[TTS] 开始切割参考音频，原始音频: {audio_path}")
        print(f"[TTS] 参考音频输出目录: {ref_dir}")

        # 索引归一化：index 缺失时按位置回填，避免多段共用默认值 0 写同名文件相互覆盖
        missing_index = 0
        for pos, seg in enumerate(segments):
            if seg.get("index") is None:
                seg["index"] = pos
                missing_index += 1
        if missing_index:
            print(f"[TTS] 已为 {missing_index} 个缺少 index 的片段回填索引（按位置）")

        # 使用统一的音频切割工具，读取全局配置（内含片段长度校验，越界直接抛错）
        ref_map = split_audio_by_timestamps(
            audio_path=audio_path,
            segments=segments,
            output_dir=ref_dir,
        )

        # 切割产物数量校验：每个句子都应有对应的参考音频
        expected_ids = {seg.get("index", 0) for seg in segments}
        missing_ids = sorted(expected_ids - set(ref_map.keys()))
        if not missing_ids:
            print(f"[TTS] 参考音频切割完成，共 {len(ref_map)} 段，数量与句子数一致（{len(expected_ids)} 句）")
            return ref_map

        print(f"[TTS] 警告: 参考音频切割数量不一致，期望 {len(expected_ids)} 段、实际 {len(ref_map)} 段，"
              f"缺失索引: {missing_ids}")

        # 二次补充切割：仅对缺失的句子重切一次
        retry_segments = [seg for seg in segments if seg.get("index", 0) in set(missing_ids)]
        if retry_segments:
            print(f"[TTS] 对 {len(retry_segments)} 个缺失片段执行二次补充切割")
            retry_map = split_audio_by_timestamps(
                audio_path=audio_path,
                segments=retry_segments,
                output_dir=ref_dir,
            )
            ref_map.update(retry_map)

        still_missing = sorted(expected_ids - set(ref_map.keys()))
        if still_missing:
            print(f"[TTS] 警告: 二次补充切割后仍有 {len(still_missing)} 段缺失，索引: {still_missing}，"
                  f"这些片段将使用默认参考音频")
        else:
            print(f"[TTS] 二次补充切割完成，参考音频已补全，共 {len(ref_map)} 段")

        return ref_map

    @staticmethod
    def _generate_sequential_timestamps(segments: List[Dict]) -> None:
        """无时间戳模式下，根据每段真实配音时长生成连续的顺序时间戳。

        这样下游 s10 合并音频时可以按真实朗读时长逐段拼接，并生成对齐的字幕。
        同时把 duration/original_duration 回填为真实时长，避免合并时缺字段。
        """
        cursor = 0.0
        for seg in segments:
            real_dur = float(seg.get("real_duration") or 0)
            if real_dur <= 0:
                real_dur = 0.0
            seg["start"] = round(cursor, 4)
            seg["end"] = round(cursor + real_dur, 4)
            seg["duration"] = round(real_dur, 4)
            seg["original_duration"] = round(real_dur, 4)
            seg["gap_after"] = 0.0
            cursor = seg["end"]
        print(f"[TTS] 已为 {len(segments)} 段生成顺序时间戳，总时长 {cursor:.3f}s")

    def _resolve_reference_audio(self, seg: Dict, tts_config: dict, task_dir: str, ref_map: Dict[int, str] = None) -> Optional[str]:
        """根据克隆模式解析参考音频路径"""
        mode = tts_config["mode"]
        clone_source = tts_config["clone_source"]

        if mode not in ["clone", "controllable_clone"]:
            return None

        if clone_source == "fixed":
            ref = tts_config["ref_audio_path"]
            if ref and not os.path.isabs(ref):
                ref = os.path.join(task_dir, ref)
            return ref or None

        elif clone_source == "multi_role":
            role_id = seg.get("read_character_id", 0)
            roles = tts_config["ref_audio_roles"]
            if 0 <= role_id < len(roles) and roles[role_id]:
                ref = roles[role_id]
                if ref and not os.path.isabs(ref):
                    ref = os.path.join(task_dir, ref)
                return ref
            return None

        elif clone_source == "per_segment":
            # 原文逐段参考：使用切割后的参考音频
            if ref_map:
                idx = seg.get("index", 0)
                return ref_map.get(idx)
            return None

        return None

    def _resolve_voice(self, seg: Dict, tts_config: dict) -> str:
        """根据角色解析预置音色"""
        mode = tts_config["mode"]

        if mode != "preset_voice":
            return ""

        role_id = seg.get("read_character_id", 0)
        voice_roles = tts_config["voice_roles"]

        if 0 <= role_id < len(voice_roles) and voice_roles[role_id]:
            return voice_roles[role_id]

        return voice_roles[0] if voice_roles[0] else ""

    def _build_voice_design_instruction(self, seg: Dict, tts_config: dict) -> str:
        """构建音色设计指令
        
        - voice_design模式: 使用对应角色的音色描述 + 朗读语气
        - controllable_clone模式: 口语化描述(如有)前拼 + TTS任务表中的朗读语气作为指令
        """
        mode = tts_config["mode"]
        tone_desc = seg.get("read_tone_desc", "")
        role_id = seg.get("read_character_id", 0)

        if mode == "voice_design":
            # 获取对应角色的音色描述
            voice_design_roles = tts_config.get("voice_design_roles", [])
            role_desc = ""
            if 0 <= role_id < len(voice_design_roles):
                role_desc = voice_design_roles[role_id]
            elif voice_design_roles:
                role_desc = voice_design_roles[0]
            
            # 组合音色描述和朗读语气
            if tone_desc and role_desc:
                return f"{role_desc}，{tone_desc}"
            return role_desc or tone_desc or ""

        elif mode == "controllable_clone":
            # 指令克隆模式：口语化描述前拼并补逗号，实现方言口语化配音
            colloquial = str(tts_config.get("cc_colloquial_desc") or "").strip()
            if colloquial and tone_desc:
                return f"{colloquial}，{tone_desc}"
            return colloquial or tone_desc or ""

        return ""

    @staticmethod
    def _get_audio_duration(audio_path: str) -> float:
        """获取音频文件的真实时长（秒）"""
        return probe_audio_duration(audio_path)

    @staticmethod
    def _collect_incomplete_segments(segments: List[Dict], task_dir: str) -> List[int]:
        """收集配音不完整的片段索引。

        判定条件（满足其一即视为不完整）：
          - 音频文件不存在，或大小为空（size <= 0）；
          - real_duration 未写回或 <= 0（合成/调速后未正确回写真实时长）。

        用于合成结束、调速结束两次完整性校验，避免“部分片段缺失或静音
        却静默标记节点完成”带入下游合并。
        """
        missing = []
        for i, seg in enumerate(segments):
            audio_rel = seg.get("audio_file", "")
            audio_path = audio_rel if os.path.isabs(audio_rel) else os.path.join(task_dir, audio_rel)
            try:
                size_ok = os.path.exists(audio_path) and os.path.getsize(audio_path) > 0
            except OSError:
                size_ok = False
            try:
                dur = float(seg.get("real_duration", 0) or 0)
            except (TypeError, ValueError):
                dur = 0.0
            if not size_ok or dur <= 0:
                missing.append(i)
        return missing

    def _regenerate_incomplete_segments(self, segments: List[Dict], task_dir: str,
                                        tts_config: dict, ref_map: Dict[int, str],
                                        missing: List[int], callback=None) -> List[int]:
        """对不完整的配音片段做一轮补充生成。

        逐个删除可能缺失/损坏的旧文件后重新合成（含 1 次重试），成功者回写
        real_duration。返回最终仍不完整的片段索引，供调用方决定抛错。
        """
        if not missing:
            return []
        print(f"\n[TTTS] 补充生成 {len(missing)} 个不完整片段...")
        still_missing = []
        for i in missing:
            seg = segments[i]
            audio_rel = seg.get("audio_file", "")
            audio_path = audio_rel if os.path.isabs(audio_rel) else os.path.join(task_dir, audio_rel)
            # 从干净状态重合成：删除缺失/损坏/静音的旧文件
            if os.path.exists(audio_path):
                try:
                    os.remove(audio_path)
                except OSError:
                    pass
            ok = self._try_real_tts(seg, tts_config, audio_path, task_dir, ref_map)
            if not ok:
                time.sleep(1)
                ok = self._try_real_tts(seg, tts_config, audio_path, task_dir, ref_map)
            if ok and os.path.exists(audio_path) and os.path.getsize(audio_path) > 0:
                real_dur = self._get_audio_duration(audio_path)
                if real_dur > 0:
                    seg["real_duration"] = round(real_dur, 4)
                    print(f"  [{seg.get('index', i)}] 补充生成完成: {real_dur:.2f}s")
                else:
                    still_missing.append(i)
                    print(f"  [{seg.get('index', i)}] 补充生成后时长探测为 0，仍不完整")
            else:
                still_missing.append(i)
                print(f"  [{seg.get('index', i)}] 补充生成失败")
        if callback:
            callback(98, f"补充生成完成: {len(missing) - len(still_missing)}/{len(missing)} 段恢复")
        return still_missing

    def _match_characters(self, segments: List[Dict], tts_config: dict) -> None:
        """前置角色匹配检查：校验角色数量并填充 read_character_id。
        
        根据当前模式和配置的角色列表，检查任务中的 character_id 是否超出配置范围，
        超出的降级到第一个角色，并将匹配结果写入每个 segment 的 read_character_id。
        """
        mode = tts_config["mode"]
        clone_source = tts_config.get("clone_source", "fixed")

        # 确定当前模式下使用的角色列表和配置的角色数
        if mode == "preset_voice":
            role_list = [v for v in tts_config.get("voice_roles", []) if v]
            role_label = "预置音色"
        elif mode in ["clone", "controllable_clone"]:
            if clone_source == "multi_role":
                role_list = [r for r in tts_config.get("ref_audio_roles", []) if r]
                role_label = "角色参考音频"
            else:
                # fixed / per_segment 模式不需要多角色匹配
                return
        elif mode == "voice_design":
            role_list = [d for d in tts_config.get("voice_design_roles", []) if d]
            role_label = "音色设计描述"
        else:
            return

        # 收集任务中所有唯一的 character_id
        all_char_ids = sorted(set(
            seg.get("character_id", 0) for seg in segments
        ))
        max_configured = len(role_list)

        print(f"\n[TTS] 角色匹配检查:")
        print(f"  - 模式: {mode}")
        print(f"  - 配置的{role_label}数量: {max_configured}")
        print(f"  - 任务中的角色ID: {all_char_ids}")

        # 检查溢出
        overflow_ids = [cid for cid in all_char_ids if cid >= max_configured]
        if overflow_ids:
            print(f"  ⚠ 警告: 角色ID {overflow_ids} 超出配置范围(0~{max_configured - 1})，"
                  f"将使用第1个角色(ID=0)代替")

        # 填充 read_character_id：将溢出的 character_id 降级到 0
        for seg in segments:
            char_id = seg.get("character_id", 0)
            if char_id >= max_configured:
                seg["read_character_id"] = 0
            else:
                seg["read_character_id"] = char_id

        # 统计匹配结果
        matched_count = sum(1 for seg in segments if seg.get("read_character_id") == seg.get("character_id", 0))
        fallback_count = len(segments) - matched_count
        print(f"  - 正常匹配: {matched_count} 段")
        if fallback_count > 0:
            print(f"  - 降级到默认角色: {fallback_count} 段")
        print(f"[TTS] 角色匹配完成\n")

    def _try_real_tts(self, seg: Dict, tts_config: dict, output_path: str, task_dir: str, ref_map: Dict[int, str] = None, speed: float = None) -> bool:
        """尝试使用真实TTS引擎

        Args:
            seg: 配音片段数据
            tts_config: TTS配置
            output_path: 输出音频路径
            task_dir: 任务目录
            ref_map: 参考音频映射（per_segment模式）
            speed: 可选的语速参数（用于调速重生成）
        """
        try:
            from backend.tts.tts_factory import get_tts_engine
            from backend.tts.tts_interface_manager import get_tts_interface_manager

            engine_id = tts_config["engine"]
            mode = tts_config["mode"]

            # 验证引擎能力
            self._validate_engine_capability(engine_id, mode)

            # 获取引擎
            engine = get_tts_engine(engine_id)

            # 解析参数
            text = seg.get("read_text") or seg.get("text", "")
            ref_text = seg.get("text", "") if mode in ["clone", "controllable_clone"] else ""
            ref_audio = self._resolve_reference_audio(seg, tts_config, task_dir, ref_map)
            voice = self._resolve_voice(seg, tts_config)
            voice_design = self._build_voice_design_instruction(seg, tts_config)
            model = tts_config.get("model", "") or ""

            # 根据模式决定是否传递克隆指令
            cc_instruction = voice_design if mode == "controllable_clone" else ""

            seg_index = seg.get("index", 0)
            print(f"\n[TTS] 合成第 {seg_index} 段:")
            print(f"  - 文本: {text[:80]}{'...' if len(text) > 80 else ''}")
            print(f"  - 模式: {mode}")
            print(f"  - 引擎: {engine_id}")
            print(f"  - 参考音频: {ref_audio or '(无)'}")
            if ref_text:
                print(f"  - 参考文本: {ref_text[:60]}{'...' if len(ref_text) > 60 else ''}")
            print(f"  - 音色: {voice or '(默认)'}")
            if voice_design:
                print(f"  - 音色指令: {voice_design}")
            if cc_instruction:
                print(f"  - 克隆指令: {cc_instruction}")
            if speed:
                print(f"  - 语速: {speed:.2f}x")

            # 构建请求参数
            manager = get_tts_interface_manager()
            params = manager.build_request_params(
                iface_id=engine_id,
                text=text,
                output_path=output_path,
                ref_audio=ref_audio,
                mode=mode,
                voice_design=voice_design,
                controllable_clone=cc_instruction,
                voice=voice,
                model=model,
                ref_text=ref_text
            )

            # 执行合成 - 只传递 synthesize 方法接受的参数
            if hasattr(engine, 'synthesize'):
                try:
                    engine.synthesize(
                        text, output_path,
                        ref_audio=ref_audio,
                        mode=mode,
                        voice_design=voice_design,
                        controllable_clone=cc_instruction,
                        voice=voice,
                        model=model,
                        ref_text=ref_text,
                        speed=speed,
                    )
                except TypeError:
                    # 引擎不支持 speed 参数，回退到普通合成
                    engine.synthesize(
                        text, output_path,
                        ref_audio=ref_audio,
                        mode=mode,
                        voice_design=voice_design,
                        controllable_clone=cc_instruction,
                        voice=voice,
                        model=model,
                        ref_text=ref_text,
                    )
            else:
                raise ValueError(f"引擎 {engine_id} 没有 synthesize 方法")

            print(f"  ✓ 合成成功: {output_path}")
            return True

        except Exception as e:
            print(f"  ✗ 合成失败: {e}")
            return False

    def run(self, task_dir: str, callback: Optional[Callable] = None) -> dict:
        if callback:
            callback(5, "解析TTS配置...")

        # 解析TTS配置
        tts_config = self._parse_tts_config()

        # 保存TTS配置供下游（s10 配音片段合并对齐）使用
        tts_config_path = os.path.join(task_dir, "cache", "tts_config.json")
        os.makedirs(os.path.dirname(tts_config_path), exist_ok=True)
        with open(tts_config_path, "w", encoding="utf-8") as f:
            json.dump(tts_config, f, ensure_ascii=False, indent=2)

        if callback:
            callback(10, "加载配音任务...")

        # 加载配音任务
        step_inputs = getattr(self, "_step_inputs", {}) or {}
        dub_data, dub_task_path = self._load_dub_task(task_dir, step_inputs)

        segments = dub_data.get("segments", [])
        total = len(segments)

        cleared = self._clear_downstream_fields(segments)
        if cleared > 0:
            print(f"[TTS] 已清理下游残留字段: {cleared} 个")

        print(f"[TTS] 共 {total} 个片段需要合成")
        print(f"[TTS] TTS模式: {tts_config['mode']}, 克隆来源: {tts_config['clone_source']}")

        # 前置角色匹配检查：校验角色数量并填充 read_character_id
        self._match_characters(segments, tts_config)

        # 无时间戳（一般文本配音）模式判定：跳过调速与字幕缩减
        untimed = self._is_untimed(segments)
        if untimed:
            print("[TTS] 检测到无时间戳文本配音模式：跳过调速与字幕缩减")

        # 解析连线传入的原始音频（用于决定切割哪份原始音频作为参考）
        source_audio = step_inputs.get("source_audio") or ""
        if source_audio and not os.path.isabs(source_audio):
            source_audio = os.path.join(task_dir, source_audio)

        # 原文逐段参考模式：在配音前切割参考音频
        # 切割依赖原始音频的 start/end 时间戳（real_duration 要配音后才产生，无法用于切割），
        # 且必须连接 source_audio 输入点提供原始音频。二者缺一都会导致每段克隆拿不到参考音频，
        # 最终以难懂的「no ref_audio / 合成失败」报错，因此在此前置校验并明确提示原因。
        ref_map = {}
        if tts_config["mode"] in ["clone", "controllable_clone"] and tts_config["clone_source"] == "per_segment":
            if not source_audio:
                raise RuntimeError(
                    "「语音合成(TTS)」已选择【原文逐段参考】克隆，但未连接【原始音频(切割参考)】输入点。"
                    "逐段克隆需要按句切割原始音频作为每段参考音频，请把上游的原始音频连线到本节点的 "
                    "source_audio 输入点；若无需逐段参考，请把「克隆音频来源」改为【固定克隆音频】"
                    "并在面板中选择参考音频。"
                )
            if not os.path.isfile(source_audio):
                raise RuntimeError(
                    f"「语音合成(TTS)」【原文逐段参考】连接的原始音频文件不存在：{source_audio}。"
                    "请检查输入点连线或文件路径是否正确。"
                )
            if untimed:
                raise RuntimeError(
                    "「语音合成(TTS)」【原文逐段参考】需要带时间戳的字幕/配音任务单才能按句切割参考音频，"
                    "但当前任务单没有时间戳（无时间戳文本配音模式）。请改用带时间戳的上游数据，"
                    "或把「克隆音频来源」改为【固定克隆音频】。"
                )
            if callback:
                callback(10, "切割参考音频...")
            print("[TTS] 原文逐段参考模式：开始切割参考音频")
            ref_map = self._extract_reference_audio(segments, task_dir, source_audio=source_audio)
            if not ref_map:
                raise RuntimeError(
                    "「语音合成(TTS)」【原文逐段参考】切割参考音频失败，未产出任何参考片段。"
                    f"请检查原始音频是否可读取、任务单时间戳是否都在音频时长范围内：{source_audio}"
                )

        if callback:
            callback(15, f"准备合成 {total} 个音频片段...")

        # 创建音频目录
        audio_dir = os.path.join(task_dir, "cache", "dub_temp")
        os.makedirs(audio_dir, exist_ok=True)

        # 处理每个segment
        success_count = 0
        fail_count = 0
        skip_count = 0
        processed_count = 0

        # 读取覆盖生成配置：True=覆盖已有文件，False=跳过已有文件
        node_cfg = getattr(self, "_node_config", {}) or {}
        overwrite_generate = node_cfg.get("overwrite_generate", False)

        # 并发上限：取 TTS 引擎配置里的 max_concurrent（get_tts_engine 同时绑定），默认 1
        from backend.tts.tts_factory import get_tts_engine_concurrency
        engine_id = tts_config.get("engine") or ""
        concurrency = get_tts_engine_concurrency(engine_id) if engine_id else 1
        print(f"[TTS] 并发合成上限: {concurrency}")

        # 预筛：跳过已存在且非空的文件，剩余片段并发合成
        todo = []
        for seg in segments:
            audio_file = os.path.join(task_dir, seg["audio_file"])
            if not overwrite_generate and os.path.exists(audio_file) and os.path.getsize(audio_file) > 0:
                skip_count += 1
            else:
                todo.append(seg)

        def _synthesize_one(seg):
            """单段合成（含 1 次重试），返回 (seg, 是否成功)。线程安全。"""
            audio_file = os.path.join(task_dir, seg["audio_file"])
            text = seg.get("read_text") or seg.get("text", "")
            text = text.replace("[待翻译]", "").replace("[To translate]", "").strip()
            if not text:
                text = "placeholder"
            ok = self._try_real_tts(seg, tts_config, audio_file, task_dir, ref_map)
            if not ok:
                time.sleep(1)
                ok = self._try_real_tts(seg, tts_config, audio_file, task_dir, ref_map)
            return seg, ok

        if todo:
            import threading
            from concurrent.futures import ThreadPoolExecutor, as_completed
            _done_lock = threading.Lock()
            _done = 0
            with ThreadPoolExecutor(max_workers=concurrency) as executor:
                futures = [executor.submit(_synthesize_one, seg) for seg in todo]
                for fut in as_completed(futures):
                    seg, ok = fut.result()
                    with _done_lock:
                        _done += 1
                        processed_count = skip_count + _done
                        if ok:
                            success_count += 1
                        else:
                            fail_count += 1
                    progress = 15 + int((processed_count / total) * 80)
                    if callback:
                        callback(progress, f"合成进度: {processed_count}/{total} 句")
                    if not ok:
                        print(f"[TTS] 错误: 第 {seg.get('index', '?')} 段合成失败（已重试1次）")
        else:
            print("[TTS] 全部片段已存在，跳过合成")

        # 打印汇总
        print(f"\n{'='*60}")
        print(f"[TTS] 合成完成汇总:")
        print(f"  - 总计: {total} 段")
        print(f"  - 成功: {success_count} 段")
        print(f"  - 失败: {fail_count} 段")
        print(f"  - 跳过: {skip_count} 段")
        print(f"{'='*60}\n")

        # 更新 real_duration：获取每个配音片段的真实时长
        if callback:
            callback(90, "更新配音片段真实时长...")

        print("[TTS] 获取配音片段真实时长...")
        updated_count = 0
        for seg in segments:
            audio_file = os.path.join(task_dir, seg.get("audio_file", ""))
            if os.path.exists(audio_file) and os.path.getsize(audio_file) > 0:
                real_dur = self._get_audio_duration(audio_file)
                if real_dur > 0:
                    seg["real_duration"] = round(real_dur, 4)
                    updated_count += 1
        print(f"[TTS] 已更新 {updated_count}/{total} 段的真实时长")

        # ═══════════ 校验：必须每个片段都生成有效音频，否则抛错 ═══════════
        # 避免“部分片段未合成却静默标记节点完成”的问题。
        # 判定：音频文件存在且非空，且 real_duration 已正确回写（>0）。
        missing = self._collect_incomplete_segments(segments, task_dir)
        if missing:
            # 先对缺失/静音片段做一轮补充生成，失败再抛错
            missing = self._regenerate_incomplete_segments(
                segments, task_dir, tts_config, ref_map, missing, callback
            )
            if missing:
                raise RuntimeError(
                    f"[TTS] 有 {len(missing)} 个配音片段未生成有效音频"
                    f"（段落索引: {missing}），请检查 TTS 引擎配置、参考音频与网络后重试。"
                )

        # ═══════════ 调速重生成 + AI字幕长度调整 ═══════════
        node_cfg = getattr(self, "_node_config", {}) or {}
        speed_regenerate = node_cfg.get("speed_regenerate", True)
        ai_subtitle_reduction = node_cfg.get("ai_subtitle_reduction", True)
        speed_rounds = node_cfg.get("speed_rounds", 1)
        ai_rounds = node_cfg.get("ai_rounds", 1)

        # 无时间戳模式不存在时间槽约束：跳过调速重生成与字幕长度调整，并强制关闭相关选项
        if untimed:
            speed_regenerate = False
            ai_subtitle_reduction = False

        if speed_regenerate or ai_subtitle_reduction:
            speed_cfg = config.get("video.speed", {}) or {}
            # 变速阈值只取节点设置（前端卡片「调速阈值最快值/最慢值」），
            # 未配置时用内置默认 1.8 / 0.7；不再读取全局 video.speed.max/min，
            # 以保证「卡片上显示的值」与「实际执行判定用的值」一致。
            speed_max = self._to_float(node_cfg.get("speed_max"), 1.8)
            speed_min = self._to_float(node_cfg.get("speed_min"), 0.7)
            # 最快值需 >=1（加速上限），最慢值需 <=1（减速下限），并保证 max >= min
            speed_max = min(5.0, max(1.0, speed_max))
            speed_min = max(0.1, min(1.0, speed_min))
            if speed_max < speed_min:
                speed_max = speed_min
            gap_threshold = speed_cfg.get("gap_threshold", 0.1)

            print(f"[S09] 变速阈值: 最快 {speed_max:g} / 最慢 {speed_min:g}"
                  f"（节点设置优先，全局 gap_threshold={gap_threshold}）")

            try:
                self._speed_and_reduce_loop(
                    segments, tts_config, task_dir, dub_data, dub_task_path,
                    speed_regenerate, ai_subtitle_reduction,
                    speed_max, speed_min, gap_threshold,
                    speed_rounds, ai_rounds, ref_map, callback
                )
            except Exception as e:
                print(f"[S09] 调速重生成/缩减字幕异常: {e}")
                import traceback
                traceback.print_exc()

        # ═══════════ 调速/重配后二次完整性校验 ═══════════
        # 调速重生成与 AI 缩减重配会先删除旧音频再重新合成，若失败会留下
        # 缺失/静音文件；此时必须再次校验，避免带着破损片段进入下游合并。
        # 判定标准与合成后一致：音频存在且非空，且 real_duration > 0。
        missing = self._collect_incomplete_segments(segments, task_dir)
        if missing:
            # 先对不完整片段做一轮补充生成，失败再抛错
            missing = self._regenerate_incomplete_segments(
                segments, task_dir, tts_config, ref_map, missing, callback
            )
            if missing:
                raise RuntimeError(
                    f"[TTS] 调速/字幕缩减后有 {len(missing)} 个配音片段不完整"
                    f"（段落索引: {missing}），请检查 TTS 引擎配置、参考音频与网络后重试。"
                )

        # 无时间戳模式：根据生成配音的真实时长生成顺序时间戳，供下游合并对齐
        if untimed:
            self._generate_sequential_timestamps(segments)

        # 写回 dub_task.json
        dub_data["segments"] = segments
        with open(dub_task_path, "w", encoding="utf-8") as f:
            json.dump(dub_data, f, ensure_ascii=False, indent=2)
        print(f"[TTS] 已更新任务文件: {dub_task_path}")

        # 写回 dub_task.csv
        csv_path = find_artifact(os.path.join(task_dir, "cache"), "dub_task.csv") or \
            os.path.join(task_dir, "cache", "dub_task.csv")
        self._write_dub_task_csv(segments, csv_path)

        if callback:
            callback(100, f"完成: {success_count}/{total} 句成功, {fail_count} 句失败, {skip_count} 句跳过")

        return {
            "artifacts": ["cache/dub_audio", "cache/dub_temp"],
            "outputs": {
                "text": os.path.relpath(dub_task_path, task_dir).replace("\\", "/"),
                "pandas": os.path.relpath(csv_path, task_dir).replace("\\", "/"),
            },
        }

    @staticmethod
    def _write_dub_task_csv(segments: List[Dict], csv_path: str) -> None:
        """将segments写入CSV文件"""
        if not segments:
            return
        fieldnames = [
            "index", "text", "read_text", "read_tone_desc",
            "start", "end", "duration", "original_duration", "real_duration",
            "gap_after", "speed_ratio", "audio_file",
            "character_id", "read_character_id", "character_voice_desc",
            "dialect",
        ]
        try:
            with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
                writer.writeheader()
                for seg in segments:
                    writer.writerow(seg)
            print(f"[TTS] 已更新CSV: {csv_path}")
        except Exception as e:
            print(f"[TTS] 写入CSV失败: {e}")


    # ═══════════ 调速重生成 + AI缩减字幕 辅助方法 ═══════════

    @staticmethod
    def _analyze_speed_factors(segments: List[Dict], speed_min: float,
                               speed_max: float, gap_threshold: float) -> None:
        """遍历所有 segment，计算每个的变速倍数。

        两类时间槽不匹配会被检出（阈值均取节点设置，不再读取全局 video.speed.slow_limit）：
        - 超速（音频比时间槽长）：需加速，标记 ``need_speed``；所需倍率超过
          节点「最快值」``speed_max`` 的记为溢出，交给字幕缩减兜底。
        - 偏慢/偏短（音频短于时间槽）：需减速填充，标记 ``need_slow``。
          仅按「槽空档 > SLOW_FILL_MIN_GAP(0.3s)」判定，减速下限为节点「最慢值」
          ``speed_min``（恰好填满所需的倍率被钳制在 [speed_min, 1.0]）。
        """
        # 减速填充的触发门槛：绝对空档超过该秒数才值得重合成
        SLOW_FILL_MIN_GAP = 0.3
        print("\n[S09] 分析变速倍数")
        for seg in segments:
            duration = seg.get("duration", 0)
            real_dur = seg.get("real_duration", 0)
            gap = seg.get("gap_after", 0)

            if duration <= 0 or real_dur <= 0:
                seg["speed_factor"] = 1.0
                seg["raw_speed_factor"] = 1.0
                seg["raw_slow_factor"] = 1.0
                seg["need_speed"] = False
                seg["need_slow"] = False
                continue

            # 超速：音频比时间槽长，需要加速（上限为节点「最快值」）
            if real_dur > duration:
                available = duration + gap * gap_threshold
                if available > 0:
                    raw_factor = real_dur / available
                elif duration > 0:
                    raw_factor = real_dur / duration
                else:
                    raw_factor = 1.0
                seg["raw_speed_factor"] = round(raw_factor, 4)
                capped_factor = max(speed_min, min(raw_factor, speed_max))
                seg["speed_factor"] = round(capped_factor, 4)
                seg["need_speed"] = capped_factor > 1.01
                seg["need_slow"] = False
                seg["raw_slow_factor"] = 1.0
            # 偏慢/偏短：音频短于时间槽且空档超过 0.3s，减速填充（下限为节点「最慢值」）
            elif (duration - real_dur) > SLOW_FILL_MIN_GAP:
                raw_slow = real_dur / duration if duration > 0 else 1.0
                seg["raw_slow_factor"] = round(raw_slow, 4)
                # 恰好填满需 speed=raw_slow；但不慢于节点「最慢值」，也不快于 1.0
                capped = min(1.0, max(raw_slow, speed_min))
                seg["speed_factor"] = round(capped, 4)
                seg["need_slow"] = capped < 0.99
                seg["need_speed"] = False
                seg["raw_speed_factor"] = 1.0
            else:
                seg["speed_factor"] = 1.0
                seg["raw_speed_factor"] = 1.0
                seg["raw_slow_factor"] = real_dur / duration if duration > 0 else 1.0
                seg["need_speed"] = False
                seg["need_slow"] = False

        need_count = sum(1 for s in segments if s.get("need_speed") or s.get("need_slow"))
        overflow_count = sum(1 for s in segments
                             if s.get("need_speed") and s.get("raw_speed_factor", 1.0) > speed_max)
        slow_count = sum(1 for s in segments if s.get("need_slow"))
        print(f"  - 需要变速: {need_count} 段（加速/溢出 {overflow_count} 段，减速填充 {slow_count} 段）")

    def _speed_and_reduce_loop(self, segments: List[Dict], tts_config: dict,
                               task_dir: str, dub_data: dict, dub_task_path: str,
                               speed_regenerate: bool, ai_subtitle_reduction: bool,
                               speed_max: float, speed_min: float,
                               gap_threshold: float,
                               speed_rounds: int = 1,
                               ai_rounds: int = 1,
                               ref_map: Dict[int, str] = None,
                               callback: Optional[Callable] = None) -> None:
        """调速重生成 + AI字幕长度调整主循环。"""
        print("\n" + "=" * 60)
        print("[S09] 调速重生成 + AI字幕长度调整")
        print("=" * 60)

        # Step 1: 分析变速倍数
        self._analyze_speed_factors(segments, speed_min, speed_max, gap_threshold)

        # Step 2: 调速重生成（最多 speed_rounds 轮；加速溢出与偏慢/偏短合并重配）
        if speed_regenerate and speed_rounds > 0:
            for sr in range(1, speed_rounds + 1):
                overflow_segs = [s for s in segments
                                 if s.get("need_speed") and s.get("raw_speed_factor", 1.0) > speed_max]
                slow_segs = [s for s in segments if s.get("need_slow")]
                if not overflow_segs and not slow_segs:
                    print(f"  - 调速重生成第{sr}轮: 无需重生成")
                    break
                if callback:
                    callback(92, f"调速重生成 第{sr}轮 (加速{len(overflow_segs)}/减速{len(slow_segs)})...")
                print(f"  - 调速重生成第{sr}轮: 加速{len(overflow_segs)}段, 减速填充{len(slow_segs)}段")
                try:
                    self._speed_regenerate_tts(overflow_segs + slow_segs, tts_config, task_dir, ref_map)
                except Exception as e:
                    print(f"  ⚠ 调速重生成异常: {e}")
                    import traceback
                    traceback.print_exc()
                self._analyze_speed_factors(segments, speed_min, speed_max, gap_threshold)

        # Step 3: AI 字幕长度调整（超速与偏慢分开处理，最多 ai_rounds 轮）
        #  - 超速溢出：LLM 缩减朗读文本 → 重新配音
        #  - 偏慢偏短：LLM 无损丰富字数（带期望字数）→ 重新配音
        if ai_subtitle_reduction and ai_rounds > 0:
            for round_num in range(1, ai_rounds + 1):
                overflow_segs = [s for s in segments
                                 if s.get("need_speed") and s.get("raw_speed_factor", 1.0) > speed_max]
                slow_segs = [s for s in segments if s.get("need_slow")]
                if not overflow_segs and not slow_segs:
                    print(f"  - AI字幕调整第{round_num}轮: 无需调整")
                    break

                if overflow_segs:
                    if callback:
                        callback(94, f"AI缩减字幕 第{round_num}轮 ({len(overflow_segs)} 段)...")
                    print(f"  - AI缩减第{round_num}轮: {len(overflow_segs)} 段需要缩减")
                    try:
                        self._llm_reduce_subtitles(overflow_segs)
                    except Exception as e:
                        print(f"  ⚠ LLM缩减字幕异常: {e}")
                        import traceback
                        traceback.print_exc()
                    try:
                        self._retts_reduced(segments, task_dir, tts_config, overflow_segs, ref_map)
                    except Exception as e:
                        print(f"  ⚠ 重新配音异常: {e}")
                        import traceback
                        traceback.print_exc()

                if slow_segs:
                    if callback:
                        callback(95, f"AI丰富字数 第{round_num}轮 ({len(slow_segs)} 段)...")
                    print(f"  - AI丰富字数第{round_num}轮: {len(slow_segs)} 段偏短需要丰富")
                    try:
                        self._llm_expand_subtitles(slow_segs)
                    except Exception as e:
                        print(f"  ⚠ LLM丰富字数异常: {e}")
                        import traceback
                        traceback.print_exc()
                    try:
                        self._retts_expanded(segments, task_dir, tts_config, slow_segs, ref_map)
                    except Exception as e:
                        print(f"  ⚠ 重新配音异常: {e}")
                        import traceback
                        traceback.print_exc()

                self._analyze_speed_factors(segments, speed_min, speed_max, gap_threshold)

        # 标记最终仍 overflow 的段
        for seg in segments:
            seg["overflow"] = seg.get("need_speed") and seg.get("raw_speed_factor", 1.0) > speed_max

        overflow_count = sum(1 for s in segments if s.get("overflow"))
        print(f"[S09] 最终溢出段数: {overflow_count}")

    def _speed_regenerate_tts(self, overflow_segs: List[Dict], tts_config: dict,
                              task_dir: str, ref_map: Dict[int, str] = None) -> None:
        """对时间槽不匹配的 segment 带 speed 参数重新生成 TTS，完全复用原始TTS执行逻辑。

        传入的列表已包含两类：超速溢出（speed_factor>1 加速）与偏慢/偏短
        （speed_factor<1 减速填充），统一按各自 ``speed_factor`` 重配。
        """
        import math
        print(f"\n[S09] 调速重生成: {len(overflow_segs)} 段")

        regenerated = 0
        for seg in overflow_segs:
            idx = seg.get("index", "?")
            audio_file = os.path.join(task_dir, seg.get("audio_file", ""))
            # 目标速度取已计算并钳制后的 speed_factor（加速 >1 / 减速 <1 统一处理）
            raw_speed = seg.get("raw_speed_factor", seg.get("raw_slow_factor", 1.0))
            speed_factor = round(float(seg.get("speed_factor", 1.0)), 2)
            if speed_factor <= 0:
                speed_factor = 1.0

            # 检查文本是否有效
            text = seg.get("read_text") or seg.get("text", "")
            text = text.replace("[待翻译]", "").replace("[To translate]", "").strip()
            if not text:
                continue

            try:
                # 删除旧文件以便重新生成
                if os.path.exists(audio_file):
                    os.remove(audio_file)

                # 调速时不切换模式，保持原模式，仅把 speed 传给引擎，
                # 由服务层（build_request_params）按模式做变速容差处理
                # （克隆模式无原生语速时自动对参考音频做 ffmpeg atempo 变速）
                success = self._try_real_tts(seg, tts_config, audio_file, task_dir, ref_map, speed=speed_factor)
                if success:
                    # 更新 real_duration
                    real_dur = self._get_audio_duration(audio_file)
                    if real_dur > 0:
                        seg["real_duration"] = round(real_dur, 4)
                        regenerated += 1
                        print(f"  [{idx}] 调速重生成完成: {real_dur:.2f}s (raw={raw_speed:.2f} → speed={speed_factor:.1f})")
                else:
                    print(f"  [{idx}] 调速重生成失败")
            except Exception as e:
                print(f"  [{idx}] 调速重生成失败: {e}")

        print(f"  - 调速重生成完成: {regenerated}/{len(overflow_segs)} 段")

    @staticmethod
    def _llm_reduce_subtitles(overflow_segs: List[Dict]) -> None:
        """调用 LLM 缩减超长句子的朗读文本（委托共享缩减模块 backend/utils/subtitle_reduction）。"""
        from backend.utils.subtitle_reduction import reduce_overflow_texts
        reduce_overflow_texts(overflow_segs, step_name="s09_subtitle_reduction")

    @staticmethod
    def _llm_expand_subtitles(slow_segs: List[Dict]) -> None:
        """调用 LLM 无损丰富偏短句子的朗读文本（委托共享丰富模块 backend/utils/subtitle_expansion）。

        与缩减分开处理：超速溢出走「缩减字数」，偏慢偏短走「丰富字数」，
        提示词包含按时间槽估算的期望字数（target_units）。
        """
        from backend.utils.subtitle_expansion import expand_short_texts
        expand_short_texts(slow_segs, step_name="s09_subtitle_expansion")

    def _retts_reduced(self, segments: List[Dict], task_dir: str,
                       tts_config: dict, overflow_segs: List[Dict],
                       ref_map: Dict[int, str] = None) -> None:
        """对缩减后的句子重新调用 TTS 配音，完全复用原始TTS执行逻辑。"""
        reduced_segs = [s for s in overflow_segs if "read_text_original" in s]
        if not reduced_segs:
            return

        print(f"  - 重新 TTS 配音: {len(reduced_segs)} 段")

        for seg in reduced_segs:
            idx = seg.get("index", "?")
            audio_file = os.path.join(task_dir, seg.get("audio_file", ""))

            try:
                # 删除旧文件
                if os.path.exists(audio_file):
                    os.remove(audio_file)

                # 缩减后重配保持原模式（不切换），变速容差交由服务层处理
                success = self._try_real_tts(seg, tts_config, audio_file, task_dir, ref_map)
                if success:
                    real_dur = self._get_audio_duration(audio_file)
                    if real_dur > 0:
                        seg["real_duration"] = round(real_dur, 4)
                        print(f"    [{idx}] 重配完成: {real_dur:.2f}s")
                else:
                    print(f"    [{idx}] 重配失败")
            except Exception as e:
                print(f"    [{idx}] 重配失败: {e}")

    def _retts_expanded(self, segments: List[Dict], task_dir: str,
                        tts_config: dict, slow_segs: List[Dict],
                        ref_map: Dict[int, str] = None) -> None:
        """对丰富字数后的句子重新调用 TTS 配音。

        与缩减重配不同：丰富是为了让朗读更长，因此按**正常语速**（不传 speed）
        重新合成，避免边加字边减速导致过头。
        """
        expanded_segs = [s for s in slow_segs if s.get("read_text_expanded")]
        if not expanded_segs:
            return

        print(f"  - 丰富字数后重新 TTS 配音: {len(expanded_segs)} 段")

        for seg in expanded_segs:
            idx = seg.get("index", "?")
            audio_file = os.path.join(task_dir, seg.get("audio_file", ""))

            try:
                # 删除旧文件
                if os.path.exists(audio_file):
                    os.remove(audio_file)

                # 丰富后按正常语速重配，变速容差交由服务层处理
                success = self._try_real_tts(seg, tts_config, audio_file, task_dir, ref_map)
                if success:
                    real_dur = self._get_audio_duration(audio_file)
                    if real_dur > 0:
                        seg["real_duration"] = round(real_dur, 4)
                        print(f"    [{idx}] 重配完成: {real_dur:.2f}s")
                else:
                    print(f"    [{idx}] 重配失败")
            except Exception as e:
                print(f"    [{idx}] 重配失败: {e}")


StepTTS = S09TTS
