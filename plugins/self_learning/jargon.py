"""群组黑话统计挖掘器（零 LLM 成本的候选预筛）。

参考 AstrBot self_learning 的 ``JargonStatisticalFilter``：对每条消息用 jieba
分词并维护词频表，再用三个统计信号给候选词打分，只把高分候选交给模型推断
含义。相比「把整段聊天丢给模型让它自己编黑话」，这样能显著降低噪声与成本。

三个信号（与 AstrBot 一致）：
1. 跨群 IDF —— 在本群高频、在其它群罕见（inside language）。
2. 爆发度 burst —— 单位时间内出现得越来越快（新梗）。
3. 用户集中度 —— 只有少数人用（小圈子用词）。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("self_learning")

import math
import re
import threading
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set

from src.logger import get_logger

log = get_logger("self_learning")

_WEIGHT_IDF = 0.4
_WEIGHT_BURST = 0.3
_WEIGHT_CONCENTRATION = 0.3

_MEDIA = re.compile(r"\[(?:图片|表情|语音|视频|文件|链接|动画表情|CQ:[^\]]+)\]", re.I)
_URL = re.compile(r"https?://\S+", re.I)
_MENTION = re.compile(r"@\S+")
_PURE_NUM = re.compile(r"^[\d\s]+$")
_PURE_PUNCT = re.compile(r"^[^\w]+$", re.UNICODE)

_MAX_CONTEXT_EXAMPLES = 5

# jieba 词典中词频高于该值即视为通用词，不作为黑话候选。
# 通用词（的/是）词频极高，而新梗（破防/躺平）词频很低，阈值取 100 可区分。
_JIEBA_FREQ_THRESHOLD = 100

_STOPWORDS = frozenset({
    "的", "了", "在", "是", "我", "有", "和", "就", "不", "人", "都", "一", "个",
    "上", "也", "很", "到", "说", "要", "去", "你", "会", "着", "没", "看", "好",
    "自", "这", "他", "她", "它", "们", "吗", "吧", "呢", "啊", "哦", "嗯", "呀",
    "哈", "那", "么", "什", "啦", "噢", "嘛", "哇", "来", "对", "把", "让", "被",
    "给", "从", "还", "比", "得", "过", "可", "能", "为", "以", "而", "但", "或",
    "如", "与", "等", "及", "其", "之", "这个", "那个", "什么", "怎么", "哪里",
    "这里", "那里", "自己", "大家", "我们", "你们", "他们", "她们", "谁", "哪个",
    "这些", "那些", "多少", "几个", "某个", "别人", "知道", "觉得", "感觉", "可以",
    "应该", "需要", "已经", "开始", "然后", "因为", "所以", "虽然", "如果", "不是",
    "没有", "不会", "不能", "不要", "不用", "不行", "出来", "出去", "进来", "起来",
    "下去", "回来", "过来", "喜欢", "希望", "想要", "能够", "可能", "一定", "必须",
    "告诉", "问题", "时候", "东西", "事情", "地方", "方面", "今天", "昨天", "明天",
    "现在", "刚才", "以前", "以后", "时间", "上午", "下午", "晚上", "早上", "中午",
    "真的", "确实", "其实", "当然", "特别", "非常", "一直", "还是", "而且", "只是",
    "只有", "所有", "一些", "比较", "最后", "首先", "接着", "终于", "竟然", "朋友",
    "老师", "同学", "学生", "家里", "公司", "学校", "手机", "电脑", "工作", "生活",
    "哈哈", "哈哈哈", "呵呵", "嘻嘻", "啊啊", "嗯嗯", "谢谢", "感谢", "抱歉",
    "不好意思", "没关系", "图片", "表情", "语音", "视频", "文件", "链接",
})


class JargonMiner:
    """按 scope 维护词频统计并产出黑话候选。线程安全。"""

    def __init__(self, config: Optional[Dict[str, Any]] = None, store: Any = None):
        cfg = (config or {}).get("jargon", {}) if isinstance(config, dict) else {}
        self.enabled = bool(cfg.get("enabled", True))
        self.min_freq = int(cfg.get("min_frequency", 4) or 4)
        self.min_term_chars = int(cfg.get("min_term_chars", 2) or 2)
        self.min_score = float(cfg.get("min_score", 0.12) or 0.0)
        self.exclude_terms: Set[str] = {
            str(t).strip().lower() for t in (cfg.get("exclude_terms") or []) if str(t).strip()
        }
        self.jieba_freq_threshold = int(
            cfg.get("jieba_freq_threshold", _JIEBA_FREQ_THRESHOLD) or _JIEBA_FREQ_THRESHOLD
        )
        self.store = store

        self._lock = threading.RLock()
        self._group_freq: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self._global_freq: Dict[str, int] = defaultdict(int)
        self._user_freq: Dict[str, Dict[str, Dict[str, int]]] = defaultdict(
            lambda: defaultdict(lambda: defaultdict(int))
        )
        self._first_seen: Dict[str, Dict[str, float]] = defaultdict(dict)
        self._contexts: Dict[str, Dict[str, List[str]]] = defaultdict(
            lambda: defaultdict(list)
        )
        self._dirty_scopes: Set[str] = set()
        self.debug = bool((config or {}).get("debug")) if isinstance(config, dict) else False

        self._jieba_loaded = False
        self._jieba_freq: Dict[str, int] = {}
        if self.store is not None:
            try:
                self._load_from_store()
            except Exception as exc:  # pragma: no cover
                if self.debug:
                    log.error(_i18n_t("self_learning_9a3ae3e0f8", "黑话统计恢复失败: {0}", (exc)))

    # ------------------------------------------------------------- lifecycle

    def warm_up(self) -> None:
        """在启动阶段预加载 jieba 词典，避免首条消息被词典加载阻塞。"""
        if self.enabled:
            self._ensure_jieba()

    def _ensure_jieba(self) -> bool:
        if self._jieba_loaded:
            return True
        try:
            import jieba
            jieba.setLogLevel(20)
            if not jieba.dt.initialized:
                jieba.initialize()
            self._jieba_freq = jieba.dt.FREQ
            self._jieba_loaded = True
            return True
        except Exception:
            return False

    def tokenize(self, text: str) -> List[str]:
        if not text or not self._ensure_jieba():
            return []
        import jieba

        text = _MENTION.sub(" ", text)
        text = _URL.sub(" ", text)
        text = _MEDIA.sub(" ", text)
        tokens: List[str] = []
        for word in jieba.cut(text):
            word = word.strip()
            if len(word) < self.min_term_chars:
                continue
            if word.lower() in _STOPWORDS or word in _STOPWORDS:
                continue
            if _PURE_NUM.match(word) or _PURE_PUNCT.match(word):
                continue
            if self._is_standard(word):
                continue
            tokens.append(word)
        return tokens

    def _is_standard(self, word: str) -> bool:
        if not self._jieba_loaded:
            return False
        return self._jieba_freq.get(word, 0) > self.jieba_freq_threshold

    # ---------------------------------------------------------------- update

    def update(self, scope: str, text: str, speaker: str = "") -> None:
        if not self.enabled or not scope or not text:
            return
        tokens = self.tokenize(text)
        if not tokens:
            return
        now = time.time()
        with self._lock:
            g = self._group_freq[scope]
            u = self._user_freq[scope]
            fs = self._first_seen[scope]
            ctx = self._contexts[scope]
            for token in tokens:
                g[token] += 1
                self._global_freq[token] += 1
                u[token][speaker or "_"] += 1
                if token not in fs:
                    fs[token] = now
                examples = ctx[token]
                if text not in examples and len(examples) < _MAX_CONTEXT_EXAMPLES:
                    examples.append(text)
            self._dirty_scopes.add(scope)

    # -------------------------------------------------------------- scoring

    def _burst(self, scope: str, term: str) -> float:
        first = self._first_seen.get(scope, {}).get(term, 0.0)
        if not first:
            return 0.0
        age_days = max((time.time() - first) / 86400.0, 1.0)
        return self._group_freq.get(scope, {}).get(term, 0) / age_days

    def score_term(self, scope: str, term: str) -> Dict[str, Any]:
        num_scopes = max(len(self._group_freq), 1)
        groups_with = sum(1 for g in self._group_freq.values() if term in g)
        idf = math.log(num_scopes / max(groups_with, 1))
        burst_raw = self._burst(scope, term)
        burst = min(1.0, burst_raw / 10.0)  # 归一到 0~1，避免爆文压过 IDF
        users = len(self._user_freq.get(scope, {}).get(term, {}))
        concentration = 1.0 / max(users, 1)
        score = idf * _WEIGHT_IDF + burst * _WEIGHT_BURST + concentration * _WEIGHT_CONCENTRATION
        return {
            "term": term,
            "score": round(score, 4),
            "frequency": self._group_freq.get(scope, {}).get(term, 0),
            "idf": round(idf, 4),
            "burst": round(burst, 4),
            "unique_users": users,
        }

    def candidates(self, scope: str, top_k: int = 15,
                   exclude_terms: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
        with self._lock:
            group = dict(self._group_freq.get(scope) or {})
        if not group:
            return []
        exclude = {t.lower() for t in (exclude_terms or set())} | self.exclude_terms
        out: List[Dict[str, Any]] = []
        for term, freq in group.items():
            if freq < self.min_freq:
                continue
            if term.lower() in exclude:
                continue
            info = self.score_term(scope, term)
            if info["score"] < self.min_score:
                continue
            info["contexts"] = list(self._contexts.get(scope, {}).get(term, []))[:4]
            out.append(info)
        out.sort(key=lambda x: x["score"], reverse=True)
        return out[:max(1, top_k)]

    # ------------------------------------------------------------ persistence

    def _load_from_store(self) -> None:
        if self.store is None:
            return
        rows = self.store.load_term_stats()
        for row in rows or []:
            scope = str(row.get("scope") or "")
            term = str(row.get("term") or "")
            if not scope or not term:
                continue
            self._group_freq[scope][term] = int(row.get("count") or 0)
            self._global_freq[term] += int(row.get("count") or 0)
            users = row.get("users") or {}
            if isinstance(users, dict):
                for user, count in users.items():
                    self._user_freq[scope][term][str(user)] = int(count or 0)
            first = row.get("first_seen")
            if first:
                self._first_seen[scope][term] = float(first)
            contexts = row.get("contexts") or []
            if isinstance(contexts, list):
                self._contexts[scope][term] = [str(c) for c in contexts][:_MAX_CONTEXT_EXAMPLES]

    def flush(self) -> None:
        """把脏 scope 的词频快照写回 store（重建后仍可继续挖掘）。"""
        if self.store is None:
            return
        with self._lock:
            scopes = list(self._dirty_scopes)
            self._dirty_scopes.clear()
            payload = []
            for scope in scopes:
                for term, count in (self._group_freq.get(scope) or {}).items():
                    payload.append({
                        "scope": scope,
                        "term": term,
                        "count": count,
                        "users": dict(self._user_freq.get(scope, {}).get(term, {})),
                        "first_seen": self._first_seen.get(scope, {}).get(term),
                        "contexts": list(self._contexts.get(scope, {}).get(term, [])),
                    })
        if payload:
            try:
                self.store.save_term_stats(payload)
            except Exception as exc:  # pragma: no cover
                if self.debug:
                    log.error(_i18n_t("self_learning_4ef2975a04", "黑话统计保存失败: {0}", (exc)))

    def reset_scope(self, scope: str) -> None:
        with self._lock:
            self._group_freq.pop(scope, None)
            self._user_freq.pop(scope, None)
            self._first_seen.pop(scope, None)
            self._contexts.pop(scope, None)
            self._dirty_scopes.add(scope)
