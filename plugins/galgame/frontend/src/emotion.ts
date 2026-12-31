/** 情绪标签 -> 中文，用于气泡与记录面板。 */
export const EMOTION_ZH: Record<string, string> = {
  normal: "平静",
  smile: "微笑",
  happy: "开心",
  shy: "害羞",
  sad: "难过",
  surprised: "惊讶",
  angry: "生气",
  think: "思考",
  love: "动心",
  question: "疑惑",
  sigh: "叹气",
  sweat: "紧张",
  awkward: "尴尬",
  speechless: "无语",
  disgust: "嫌弃",
  shock: "震惊",
};

export function emotionLabel(label?: string): string {
  if (!label) return "";
  return EMOTION_ZH[label] || label;
}

/**
 * 立绘差分只有 4 套（normal / smile / sad / surprised，与后端
 * prefetch_sprites 默认值一致），台词里的 16 种情绪标签映射到最接近的一张，
 * 表情演出保持有限成本。TTS 与气泡文字仍用原始标签。
 */
export const SPRITE_DIFFS = ["normal", "smile", "sad", "surprised"] as const;

const EMOTION_TO_DIFF: Record<string, string> = {
  normal: "normal",
  think: "normal",
  sigh: "normal",
  sweat: "normal",
  speechless: "normal",
  smile: "smile",
  happy: "smile",
  shy: "smile",
  love: "smile",
  sad: "sad",
  awkward: "sad",
  disgust: "sad",
  surprised: "surprised",
  question: "surprised",
  shock: "surprised",
  angry: "surprised",
};

export function diffOf(emotion?: string): string {
  const label = String(emotion || "normal").trim().toLowerCase();
  return EMOTION_TO_DIFF[label] || "normal";
}

