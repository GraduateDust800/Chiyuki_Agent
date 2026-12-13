"""知识库文本处理：分词、分块与关键词打分。

对齐 miyu 的检索思路但做了简化：关键词命中给内容 +90、文件名 +140，再叠加
词项覆盖率与命中窗口分。语义检索开启并在关键词分较弱时才会混合。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Sequence, Set, Tuple

_WORD_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]")

# 停用词（中英混合，足够覆盖检索场景）
_STOPWORDS: Set[str] = {
    "的", "了", "是", "在", "我", "有", "和", "就", "不", "人", "都", "一",
    "一个", "上", "也", "很", "到", "说", "要", "去", "你", "会", "着", "没有",
    "看", "好", "自己", "这", "那", "怎么", "什么", "如何", "为什么", "可以",
    "the", "a", "an", "of", "to", "in", "is", "are", "and", "or", "for",
    "on", "with", "how", "what", "why", "can", "do", "does",
}


def tokenize(text: str) -> List[str]:
    """中英混合分词：优先 jieba，失败时回退正则。"""
    text = text or ""
    tokens: List[str] = []
    try:
        import jieba

        for tok in jieba.cut(text):
            tok = tok.strip().lower()
            if tok and tok not in _STOPWORDS:
                tokens.append(tok)
    except Exception:
        for tok in _WORD_RE.findall(text.lower()):
            if tok not in _STOPWORDS:
                tokens.append(tok)
    return tokens


def terms(query: str) -> List[str]:
    """检索词项：分词后去重，保留原查询里的英文/数字片段。"""
    out: List[str] = []
    seen: Set[str] = set()
    for tok in tokenize(query):
        if tok and tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def chunk_text(text: str, chunk_size: int = 600, overlap: int = 80) -> List[Dict[str, Any]]:
    """按段落/行把长文本切成带行号范围的块。"""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return []
    chunk_size = max(120, int(chunk_size or 600))
    overlap = max(0, min(int(overlap or 0), chunk_size // 2))

    lines = text.split("\n")
    # (start_line, end_line, content)
    raw_chunks: List[Tuple[int, int, str]] = []
    buf: List[str] = []
    start_line = 1
    length = 0

    def flush(end_line: int) -> None:
        nonlocal buf, start_line, length
        if buf:
            raw_chunks.append((start_line, end_line, "\n".join(buf).strip()))
            buf = []
            length = 0

    for index, line in enumerate(lines, 1):
        line_len = len(line) + 1
        if length + line_len > chunk_size and buf:
            flush(index - 1)
            start_line = index
            # 重叠：把上一块尾部若干行带回
            if overlap > 0 and raw_chunks:
                tail = raw_chunks[-1][2][-overlap:]
                buf.append(tail)
                length += len(tail)
        if not buf:
            start_line = index
        buf.append(line)
        length += line_len
    flush(len(lines))

    chunks: List[Dict[str, Any]] = []
    for start, end, content in raw_chunks:
        if content.strip():
            chunks.append({"start_line": start, "end_line": end, "text": content})
    return chunks


def keyword_score(query: str, filename: str, content: str,
                  cfg: Dict[str, Any]) -> Tuple[float, List[str]]:
    """返回 (分数, 命中词列表)。分数越高越相关。"""
    q_terms = terms(query)
    if not q_terms:
        return 0.0, []

    fname_lower = (filename or "").lower()
    content_lower = (content or "").lower()
    fname_weight = float(cfg.get("filename_weight", 140) or 140)
    content_weight = float(cfg.get("content_weight", 90) or 90)

    hits: List[str] = []
    score = 0.0
    content_hits = 0
    for term in q_terms:
        in_name = term in fname_lower
        count = content_lower.count(term)
        if in_name:
            score += fname_weight
            hits.append(term)
        if count:
            score += content_weight
            # 词频收益递减
            score += min(count - 1, 4) * 6
            content_hits += 1
            if term not in hits:
                hits.append(term)

    coverage = content_hits / max(1, len(q_terms))
    score += coverage * 40

    # 查询整体（短语）命中额外加分
    phrase = query.strip().lower()
    if len(phrase) >= 2 and phrase in content_lower:
        score += 60

    return score, hits


def extract_snippet(content: str, hits: Sequence[str], max_chars: int = 300) -> str:
    """围绕第一个命中词截取一段摘要。"""
    text = content or ""
    if not text:
        return ""
    lower = text.lower()
    pos = -1
    for term in hits:
        found = lower.find(term.lower())
        if found >= 0 and (pos < 0 or found < pos):
            pos = found
    if pos < 0:
        snippet = text[:max_chars]
    else:
        start = max(0, pos - max_chars // 3)
        snippet = text[start:start + max_chars]
    snippet = snippet.strip()
    if len(text) > len(snippet):
        snippet = ("…" if pos > 0 else "") + snippet + "…"
    return snippet


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / ((na ** 0.5) * (nb ** 0.5))
