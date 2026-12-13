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
