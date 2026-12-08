import { useEffect, useMemo, useState } from "react";
import { Bot, Loader2, WandSparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { voiceForgeApi, type VoiceForgeEmotionTag, type VoiceForgeSentence } from "@/api/voiceforge";

interface EmotionDesignModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projectId: string;
  sentences: VoiceForgeSentence[];
  emotionTags: VoiceForgeEmotionTag[];
  onApplied: () => void;
  busy: boolean;
}

interface EmotionDesignResult {
  id: string;
  index: number;
  speaker: string;
  text: string;
  emotion: string;
  tone_description: string;
  selected: boolean;
}

export function EmotionDesignModal({
  open,
  onOpenChange,
  projectId,
  sentences,
  emotionTags,
  onApplied,
  busy,
}: EmotionDesignModalProps) {
  const [results, setResults] = useState<EmotionDesignResult[]>([]);
  const [designing, setDesigning] = useState(false);
  const [applying, setApplying] = useState(false);
  const [error, setError] = useState("");

  const tagNames = useMemo(
    () => emotionTags.map((tag) => tag.name).filter((name) => !!name.trim()),
    [emotionTags],
  );
  const defaultEmotion = useMemo(
    () => tagNames.find((name) => name === "平静") ?? tagNames[0] ?? "",
    [tagNames],
  );

  useEffect(() => {
    if (open) {
      setResults([]);
      setError("");
    }
  }, [open]);

  const sourceSentences = useMemo(
    () =>
      sentences.map((s) => ({
        id: s.id,
        speaker: s.character_name || "旁白",
        text: s.edited_text || s.text,
      })),
    [sentences],
  );

  const handleDesign = async () => {
    if (sourceSentences.length === 0) {
      setError("当前页面没有可设计的对话，请先提取对话");
      return;
    }
    if (tagNames.length === 0) {
      setError("请先在设置中配置情绪标签");
      return;
    }
    setDesigning(true);
    setError("");
    try {
      const res = await voiceForgeApi.aiEmotionDesign(projectId, {
        sentences: sourceSentences,
      });
      const allowed = new Set(tagNames);
      const parsed: EmotionDesignResult[] = (res.data?.sentences ?? []).map(
        (item, index) => ({
          id: item.id || sourceSentences[index]?.id || "",
          index,
          speaker: item.speaker || sourceSentences[index]?.speaker || "旁白",
          text: item.text || sourceSentences[index]?.text || "",
          // 二次保护：只接受数据库既有标签，杜绝前端展示越界标签
          emotion: allowed.has(item.emotion) ? item.emotion : defaultEmotion,
          tone_description: item.tone_description || "",
          selected: true,
        }),
      );
      if (parsed.length === 0) {
        setError("AI 未返回有效的情绪设计结果");
      }
      setResults(parsed);
    } catch (err: unknown) {
      const detail =
        (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "AI 情绪设计失败");
    } finally {
      setDesigning(false);
    }
  };

  const toggleSelect = (index: number) =>
    setResults((prev) =>
      prev.map((r, i) => (i === index ? { ...r, selected: !r.selected } : r)),
    );

  const toggleAll = () => {
    const allSelected = results.every((r) => r.selected);
    setResults((prev) => prev.map((r) => ({ ...r, selected: !allSelected })));
  };

  const updateResult = (index: number, patch: Partial<EmotionDesignResult>) =>
    setResults((prev) =>
      prev.map((r, i) => (i === index ? { ...r, ...patch } : r)),
    );

  const handleApply = async () => {
    const selected = results.filter((r) => r.selected && r.id);
    if (selected.length === 0) return;
    setApplying(true);
    setError("");
    try {
      await voiceForgeApi.applyEmotionDesign(
        projectId,
        selected.map((r) => ({
          id: r.id,
          emotion: r.emotion,
          tone_description: r.tone_description,
        })),
      );
      onApplied();
      onOpenChange(false);
    } catch (err: unknown) {
      const detail =
        (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "应用情绪设计失败");
    } finally {
      setApplying(false);
    }
  };

  const handleOpenChange = (value: boolean) => {
    if (!value) setResults([]);
    onOpenChange(value);
  };

  const disabled = designing || applying || busy;

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-4xl max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <WandSparkles className="h-5 w-5 text-purple-400" />
            情绪设计
          </DialogTitle>
          <DialogDescription>
            对当前页面已提取的对话逐句设计情绪与语气。情绪标签只能从数据库已设定的标签中选取，不能随意发挥；调用默认 LLM 接口完成。
          </DialogDescription>
        </DialogHeader>

        {/* 可用情绪标签 */}
        <div>
          <label className="mb-1 block text-xs font-medium text-muted-foreground">
            可用情绪标签（共 {tagNames.length} 个，来自数据库）
          </label>
          {tagNames.length > 0 ? (
            <div className="flex flex-wrap gap-1.5">
              {tagNames.map((name) => (
                <span
                  key={name}
                  className="rounded-full border border-border/60 bg-muted/30 px-2 py-0.5 text-xs text-muted-foreground"
                >
                  {name}
                </span>
              ))}
            </div>
          ) : (
            <div className="text-xs text-destructive">
              尚未配置情绪标签，请先在设置中添加。
            </div>
          )}
        </div>

        <div className="text-xs text-muted-foreground">
          待设计对话：{sourceSentences.length} 句（当前页面已提取的对话）
        </div>

        {error && <div className="text-xs text-destructive">{error}</div>}

        <Button
          onClick={handleDesign}
          disabled={disabled || sourceSentences.length === 0 || tagNames.length === 0}
          className="w-full gap-2 border-purple-500/30 bg-purple-500/20 text-purple-400 hover:bg-purple-500/30"
          variant="outline"
        >
          {disabled ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <Bot className="h-4 w-4" />
          )}
          {designing ? "设计中…" : results.length > 0 ? "重新设计" : "开始设计"}
        </Button>

        {/* 结果表格 */}
        {results.length > 0 && (
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <h4 className="text-sm font-medium">
                设计结果{" "}
                <span className="text-muted-foreground">
                  ({results.filter((r) => r.selected).length}/{results.length})
                </span>
              </h4>
              <Button
                variant="ghost"
                size="sm"
                onClick={toggleAll}
                className="h-7 text-xs text-muted-foreground"
              >
                {results.every((r) => r.selected) ? "取消全选" : "全选"}
              </Button>
            </div>

            <div className="max-h-72 overflow-y-auto rounded-lg border border-border/60">
              <table className="w-full text-sm">
                <thead className="sticky top-0 bg-background/95 backdrop-blur">
                  <tr className="border-b border-border/60 text-xs text-muted-foreground">
                    <th className="w-10 p-2"></th>
                    <th className="w-10 p-2 text-center">#</th>
                    <th className="p-2 text-left">说话人</th>
                    <th className="p-2 text-left">文本</th>
                    <th className="w-32 p-2 text-left">情绪</th>
                    <th className="w-48 p-2 text-left">语气描述</th>
                  </tr>
                </thead>
                <tbody>
                  {results.map((r, idx) => (
                    <tr
                      key={`${r.id}-${idx}`}
                      className={`border-b border-border/30 transition ${
                        r.selected ? "bg-primary/5" : "opacity-60"
                      }`}
                    >
                      <td className="p-2 text-center">
                        <input
                          type="checkbox"
                          checked={r.selected}
                          onChange={() => toggleSelect(idx)}
                          className="h-4 w-4 rounded border-input"
                        />
                      </td>
                      <td className="p-2 text-center text-muted-foreground">
                        {idx + 1}
                      </td>
                      <td className="p-2">
                        <span
                          className={`text-sm font-medium ${
                            r.speaker === "旁白"
                              ? "text-blue-400"
                              : "text-purple-400"
                          }`}
                        >
                          {r.speaker}
                        </span>
                      </td>
                      <td className="max-w-[240px] truncate p-2 text-sm" title={r.text}>
                        {r.text}
                      </td>
                      <td className="p-2">
                        <select
                          value={r.emotion}
                          onChange={(e) => updateResult(idx, { emotion: e.target.value })}
                          className="h-8 w-full rounded-md border border-input bg-background px-1.5 text-xs"
                        >
                          {tagNames.map((name) => (
                            <option key={name} value={name}>
                              {name}
                            </option>
                          ))}
                        </select>
                      </td>
                      <td className="p-2">
                        <input
                          value={r.tone_description}
                          onChange={(e) =>
                            updateResult(idx, { tone_description: e.target.value })
                          }
                          placeholder="语气说明"
                          className="voice-input h-8 w-full text-xs"
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        <DialogFooter>
          <Button variant="outline" onClick={() => handleOpenChange(false)}>
            取消
          </Button>
          {results.length > 0 && (
            <Button
              onClick={handleApply}
              disabled={disabled || !results.some((r) => r.selected && r.id)}
            >
              <WandSparkles className="mr-1.5 h-4 w-4" />
              {applying ? "应用中…" : `应用选中 (${results.filter((r) => r.selected && r.id).length})`}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
