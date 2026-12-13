"""self_learning 学习引擎：缓冲消息、质量过滤、LLM 提取、统计挖黑话、加权检索。

相比早期 MVP，本版本增加了：

- **样本质量过滤**（``sampling``）：命令 / 日志 / 灌水不进学习样本；
- **本地 few-shot 对话对**：从相邻 ``user -> assistant`` 轮次直接构造，零 LLM 成本；
- **统计黑话挖掘**（``jargon``）：jieba 词频 + IDF/爆发度/集中度预筛，只让模型
  对候选词推断含义，避免凭空编造；
- **加权检索**：置信度 × 活跃权重 × 查询相关度，并区分不同知识类型；
- **时间衰减**：长期不活跃的知识权重下降，常被引用的知识得到强化。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("self_learning")

import json
import queue
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from .sampling import is_learnable
from .store import LearningStore

from src.logger import get_logger

log = get_logger("self_learning")

_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
_WORD = re.compile(r"[a-z0-9_]{2,}")


def _extract_json(text: str) -> Optional[dict]:
    """从模型输出里容忍地取出第一个 JSON 对象。"""
    if not text:
        return None
    raw = text.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        pass
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(raw[start:end + 1])
            return data if isinstance(data, dict) else None
        except Exception:
            return None
    return None


def _tokens(text: str) -> set:
    """轻量查询分词：ASCII 词 + 中文二元组（不依赖 jieba，检索足够用）。"""
    lowered = (text or "").lower()
    out = set(_WORD.findall(lowered))
    for run in _CJK_RUN.findall(lowered):
        if len(run) == 1:
            out.add(run)
            continue
        for i in range(len(run) - 1):
            out.add(run[i:i + 2])
    return out


def _relevance(query_tokens: set, *texts: str) -> float:
    if not query_tokens:
        return 0.0
    item_tokens: set = set()
    for text in texts:
        item_tokens |= _tokens(text)
    if not item_tokens:
        return 0.0
    return len(query_tokens & item_tokens) / max(len(query_tokens), 1)


class Learner:
    def __init__(self, store: LearningStore, summary_client: Any,
                 config: Dict[str, Any], jargon_miner: Any = None):
        self.store = store
        self.summary = summary_client
        self.config = config or {}
        self.jargon = jargon_miner
        self.debug = bool(config.get("debug"))

        self._lock = threading.Lock()
        self._buffers: Dict[str, Dict[str, Any]] = {}
        self._queue: "queue.Queue[Optional[tuple]]" = queue.Queue()
        self._stop = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._jargon_tick: Dict[str, int] = {}
        self._last_decay = 0.0

        coll = config.get("consolidation", {}) or {}
        self.interval_turns = int(coll.get("interval_turns", 8) or 0)
        self.idle_seconds = float(coll.get("idle_seconds", 180) or 0)
        self.max_buffer = int(coll.get("max_buffer", 200) or 200)

    # --------------------------------------------------------------- lifecycle

    def start(self) -> None:
        if self._worker is not None:
            return
        self._stop.clear()
        self._worker = threading.Thread(target=self._worker_loop,
                                        name="self-learning", daemon=True)
        self._worker.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass
        if self._worker is not None:
            try:
                self._worker.join(timeout=2.0)
            except Exception:
                pass
            self._worker = None

    # ----------------------------------------------------------------- buffer

    def record(self, scope: str, person: str, message: str, answer: str = "",
               source: str = "") -> bool:
        """记录一轮对话，返回是否触发学习。"""
        if not (self.config.get("collect", {}) or {}).get("enabled", True):
            return False

        # 统计黑话词频：只喂用户文本，且通过质量过滤，避免命令/日志污染。
        if self.jargon is not None and message and is_learnable(message, self.config):
            try:
                self.jargon.update(scope, message, person or "")
            except Exception as exc:
                if self.debug:
                    log.error(_i18n_t("self_learning_a2035807be", "黑话统计失败: {0}", (exc)))

        entry: List[Dict[str, str]] = []
        if message:
            entry.append({"role": "user", "content": message, "speaker": person or ""})
        if answer:
            entry.append({"role": "assistant", "content": answer, "speaker": ""})
        if not entry:
            return False
        should_flush = False
        with self._lock:
            buf = self._buffers.get(scope)
            if buf is None:
                buf = {"messages": [], "person": person, "source": source,
                       "last_active": 0.0, "turns": 0}
                self._buffers[scope] = buf
            buf["messages"].extend(entry)
            if self.max_buffer and len(buf["messages"]) > self.max_buffer:
                buf["messages"] = buf["messages"][-self.max_buffer:]
            buf["person"] = person or buf.get("person", "")
            buf["source"] = source or buf.get("source", "")
            buf["last_active"] = time.time()
            buf["turns"] += 1
            if self.interval_turns > 0 and buf["turns"] % self.interval_turns == 0:
                should_flush = True
        if should_flush:
            self.flush(scope)
        return should_flush

    def flush(self, scope: str) -> None:
        with self._lock:
            buf = self._buffers.pop(scope, None)
        if not buf or not buf.get("messages"):
            return
        self._queue.put((scope, buf["messages"], buf.get("person", ""),
                         buf.get("source", "")))

    def flush_idle(self) -> None:
        if self.idle_seconds <= 0:
            return
        now = time.time()
        with self._lock:
            stale = [scope for scope, buf in self._buffers.items()
                     if buf.get("messages") and now - buf.get("last_active", now) >= self.idle_seconds]
        for scope in stale:
            self.flush(scope)

    def flush_all_now(self) -> int:
        with self._lock:
            scopes = list(self._buffers.keys())
        for scope in scopes:
            self.flush(scope)
        if self.jargon is not None:
            try:
                self.jargon.flush()
            except Exception:
                pass
        return len(scopes)

    def _worker_loop(self) -> None:
        while True:
            if self._stop.is_set() and self._queue.empty():
                break
            try:
                item = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            if item is None:
                break
            scope, messages, person, source = item
            try:
                self.consolidate(scope, messages, person, source)
            except Exception as exc:
                if self.debug:
                    log.error(_i18n_t("self_learning_1ffda19411", "学习失败 ({0}): {1}", (scope), (exc)))

    # ------------------------------------------------------------ extraction

    def _transcript(self, messages: List[Dict[str, str]]) -> str:
        limit = int((self.config.get("consolidation", {}) or {}).get("recent_message_count", 60) or 60)
        messages = messages[-limit:]
        lines: List[str] = []
        for msg in messages:
            role = "user" if msg.get("role") == "user" else "assistant"
            content = str(msg.get("content") or "").strip()
            if not content:
                continue
            if role == "user":
                speaker = str(msg.get("speaker") or "").strip()
                label = f"{speaker}: " if speaker else ""
                lines.append(f"[user] {label}{content}")
            else:
                lines.append(f"[assistant] {content}")
        return "\n".join(lines)

    def _excluded_names(self) -> set:
        extraction = self.config.get("extraction", {}) or {}
        raw = extraction.get("exclude_names") or []
        if isinstance(raw, str):
            raw = [raw]
        return {str(n).strip().lower() for n in raw if str(n).strip()}

    @staticmethod
    def _norm_name(name: str) -> str:
        name = (name or "").strip()
        return re.sub(r"[（(]\s*\d{4,}\s*[)）]\s*$", "", name).strip()

    def _is_bad_speaker(self, name: str, source: str) -> bool:
        key = self._norm_name(name).lower()
        if not key:
            return True
        if source and key == self._norm_name(source).lower():
            return True
        return key in self._excluded_names()

    def _learnable_messages(self, messages: List[Dict[str, str]]) -> List[Dict[str, str]]:
        out: List[Dict[str, str]] = []
        for msg in messages:
            content = str(msg.get("content") or "").strip()
            if not content:
                continue
            is_bot = msg.get("role") != "user"
            if is_learnable(content, self.config, is_bot=is_bot):
                out.append(msg)
        return out

    def consolidate(self, scope: str, messages: List[Dict[str, str]], person: str = "",
                    source: str = "") -> Dict[str, int]:
        counts = {"profile": 0, "expressions": 0, "jargon": 0, "dialogues": 0}
        raw_messages = messages
        if not raw_messages:
            return counts
        # 对话对保留短句（「上号」这种也是好样本），因此用原始消息构造。
        review = (self.config.get("review", {}) or {}).get("enabled", False)
        status = "pending" if review else "approved"

        try:
            counts["dialogues"] = self._learn_dialogues(scope, raw_messages, source, status)
        except Exception as exc:
            if self.debug:
                log.error(_i18n_t("self_learning_d4b64ef726", "对话对学习失败: {0}", (exc)))

        # 用于 LLM 提取的样本走质量过滤（命令/日志/灌水不进 transcript）。
        messages = self._learnable_messages(raw_messages)

        # 2) 黑话：统计候选 + 模型推断含义（统计始终进行，推断需要模型）。
        try:
            counts["jargon"] = self._mine_jargon(scope, status)
        except Exception as exc:
            if self.debug:
                log.error(_i18n_t("self_learning_0fe0c5b214", "黑话挖掘失败: {0}", (exc)))

        extraction = self.config.get("extraction", {}) or {}
        if not extraction.get("enabled", True) or self.summary is None:
            return counts

        transcript = self._transcript(messages)
        if not transcript.strip():
            return counts

        from .config import render_extraction_prompt
        system_prompt = render_extraction_prompt(extraction.get("system_prompt", ""))
        scope_hint = _i18n_t("self_learning_9168fcc731", "\n\n[会话标识 scope={0}，主要说话人={1}]", (scope), (person or _i18n_t("self_learning_d9c32a4c3d", '未知')))
        if source:
            scope_hint += _i18n_t("self_learning_82c96224e2", "\n[本会话来源名（群名，禁止当作说话人）={0}]", (source))
        scope_hint += "\n"
        try:
            output = self.summary.summarize(
                system_prompt,
                scope_hint + transcript,
                temperature=float(extraction.get("temperature", 0.3) or 0.3),
                max_tokens=int(extraction.get("max_tokens", 3000) or 3000),
            )
        except Exception as exc:
            if self.debug:
                log.error(_i18n_t("self_learning_cc77a2e1f4", "提取调用失败: {0}", (exc)))
            return counts

        data = _extract_json(output)
        if not data:
            if self.debug:
                log.error(_i18n_t("self_learning_eda66e6b5f", "无法解析提取结果: {0}", (output[:200])))
            return counts

        if extraction.get("learn_profile", True):
            for item in data.get("profile") or []:
                if not isinstance(item, dict):
                    continue
                raw_subject = self._norm_name(str(item.get("subject") or ""))
                if scope.startswith("group:"):
                    if self._is_bad_speaker(raw_subject, source):
                        continue
                    subject = raw_subject
                    subject_name = raw_subject
                else:
                    subject = raw_subject or person or "unknown"
                    subject_name = raw_subject or person or ""
                if self.store.upsert_profile(
                    scope=scope, subject=subject, subject_name=subject_name,
                    field=str(item.get("field") or _i18n_t("self_learning_b27b76aa15", "事实")),
                    value=str(item.get("value") or ""),
                    confidence=float(item.get("confidence", 0.5) or 0.5),
                    status=status, source="learn"):
                    counts["profile"] += 1

        if extraction.get("learn_expressions", True):
            for item in data.get("expressions") or []:
                if not isinstance(item, dict):
                    continue
                speaker = self._norm_name(str(item.get("speaker") or ""))
                if scope.startswith("group:"):
                    if self._is_bad_speaker(speaker, source):
                        continue
                else:
                    speaker = speaker or self._norm_name(person)
                if self.store.upsert_expression(
                    scope=scope, text=str(item.get("text") or ""),
                    style=str(item.get("style") or ""), speaker=speaker,
                    tags=item.get("tags") if isinstance(item.get("tags"), list) else [],
                    example=str(item.get("example") or ""),
                    confidence=float(item.get("confidence", 0.5) or 0.5),
                    status=status, source="learn"):
                    counts["expressions"] += 1

        # 回退：仅当显式开启时才从主提取结果里收黑话（默认交给统计模块）。
        if extraction.get("learn_jargon", False):
            for item in data.get("jargon") or []:
                if not isinstance(item, dict):
                    continue
                if self.store.upsert_jargon(
                    scope=scope, term=str(item.get("term") or ""),
                    meaning=str(item.get("meaning") or ""),
                    examples=item.get("examples") if isinstance(item.get("examples"), list) else [],
                    confidence=float(item.get("confidence", 0.5) or 0.5),
                    status=status, source="learn"):
                    counts["jargon"] += 1

        if self.debug:
            log.info(_i18n_t("self_learning_c4800637e2", "{0} 学习结果: {1}", (scope), (counts)))
        return counts

    # ------------------------------------------------------------- dialogues

    def _learn_dialogues(self, scope: str, messages: List[Dict[str, str]],
                         source: str, status: str) -> int:
        cfg = self.config.get("dialogue", {}) or {}
        if not cfg.get("enabled", True):
            return 0
        if not (self.config.get("consolidation", {}) or {}).get("learn_dialogues", True):
            return 0
        max_pairs = int(cfg.get("max_pairs", 40) or 40)
        min_user = int(cfg.get("min_user_chars", 3) or 0)
        min_reply = int(cfg.get("min_reply_chars", 2) or 0)
        confidence = float(cfg.get("confidence", 0.6) or 0.6)

        def _ok(text: str) -> bool:
            text = text.strip()
            return bool(text) and not text.startswith(("/", "!", "#", "."))

        pairs: List[Tuple[str, str, str]] = []
        last_user: Optional[Tuple[str, str]] = None
        for msg in messages:
            content = str(msg.get("content") or "").strip()
            if msg.get("role") == "user":
                if len(content) >= min_user and _ok(content):
                    last_user = (self._norm_name(str(msg.get("speaker") or "")), content)
            elif msg.get("role") == "assistant":
                if last_user and len(content) >= min_reply and _ok(content):
                    pairs.append((last_user[0], last_user[1], content))
                last_user = None

        stored = 0
        for speaker, user_text, reply_text in pairs[-max_pairs:]:
            if self.store.upsert_dialogue(
                scope=scope, user_text=user_text, reply_text=reply_text,
                speaker=speaker, confidence=confidence,
                status=status, source="learn"):
                stored += 1
        return stored

    # --------------------------------------------------------------- jargon

    def _mine_jargon(self, scope: str, status: str) -> int:
        cfg = self.config.get("jargon", {}) or {}
        if not cfg.get("enabled", True) or self.jargon is None:
            return 0

        tick = self._jargon_tick.get(scope, 0) + 1
        self._jargon_tick[scope] = tick
        throttle = max(1, int(cfg.get("throttle_turns", 2) or 1))
        if tick % throttle != 0:
            return 0

        existing = {
            str(j.get("term") or "").strip().lower()
            for j in self.store.list_items("jargon", scope=scope, limit=1000)
        }
        candidates = self.jargon.candidates(
            scope, top_k=int(cfg.get("max_candidates_per_call", 12) or 12),
            exclude_terms=existing)
        try:
            self.jargon.flush()
        except Exception:
            pass
        if not candidates:
            return 0
        # 没有模型时无法推断含义：统计仍然保留，等配置模型后再推。
        if self.summary is None:
            return 0

        cand_terms = {str(c.get("term") or "").lower(): c for c in candidates}
        lines = []
        for cand in candidates:
            examples = " | ".join(str(x) for x in (cand.get("contexts") or [])[:3])
            lines.append(_i18n_t("self_learning_0b0ca1b98c", "- {0}（出现 {1} 次）例句：{2}", (cand['term']), (cand['frequency']), (examples)))
        from .config import render_jargon_prompt
        system_prompt = render_jargon_prompt(cfg.get("system_prompt", ""))
        user_prompt = _i18n_t("self_learning_e39f9f01a9", "候选词列表：\n") + "\n".join(lines) + "\n"

        try:
            output = self.summary.summarize(
                system_prompt, user_prompt,
                temperature=float(cfg.get("temperature", 0.2) or 0.2),
                max_tokens=int(cfg.get("max_tokens", 2000) or 2000),
            )
        except Exception as exc:
            if self.debug:
                log.error(_i18n_t("self_learning_5cfdfbd66b", "黑话推断失败: {0}", (exc)))
            return 0

        data = _extract_json(output)
        if not data:
            return 0
        stored = 0
        for item in data.get("jargon") or []:
            if not isinstance(item, dict):
                continue
            term = str(item.get("term") or "").strip()
            if not term or term.lower() not in cand_terms:
                # 只接受统计预筛里真实出现过的候选词，杜绝模型臆造
                continue
            examples = item.get("examples") if isinstance(item.get("examples"), list) else []
            if not examples:
                examples = list(cand_terms[term.lower()].get("contexts") or [])[:3]
            if self.store.upsert_jargon(
                scope=scope, term=term, meaning=str(item.get("meaning") or ""),
                examples=examples, confidence=float(item.get("confidence", 0.5) or 0.5),
                status=status, source="learn"):
                stored += 1
        return stored

    def jargon_candidates(self, scope: str, top_k: int = 20, query: str = "") -> List[Dict[str, Any]]:
        if self.jargon is None:
            return []
        try:
            cands = self.jargon.candidates(scope, top_k=top_k)
        except Exception:
            return []
        q = (query or "").strip().lower()
        if q:
            cands = [c for c in cands if q in str(c.get("term") or "").lower()]
        return cands

    # ------------------------------------------------------------- retrieval

    def retrieve(self, scope: str, query: str) -> Optional[str]:
        cfg = self.config.get("retrieval", {}) or {}
        if not cfg.get("enabled", True):
            return None
        status = "approved"
        scopes = [scope]
        if scope != "global":
            scopes.append("global")

        min_conf = float(cfg.get("min_confidence", 0.3) or 0)
        min_weight = float(cfg.get("min_weight", 0.05) or 0)
        rel_weight = float(cfg.get("relevance_weight", 1.5) or 0)
        query_tokens = _tokens(query)
        touched: List[tuple] = []

        def collect(kind: str, text_fn, boost=None):
            items: List[Dict[str, Any]] = []
            for sc in scopes:
                items.extend(self.store.list_items(kind, scope=sc, status=status, limit=500))
            scored: List[Tuple[float, Dict[str, Any]]] = []
            for item in items:
                conf = float(item.get("confidence") or 0)
                weight = float(item.get("weight") if item.get("weight") is not None else 1.0)
                if conf < min_conf or weight < min_weight:
                    continue
                rel = _relevance(query_tokens, *text_fn(item))
                bonus = boost(item, query) if callable(boost) else 0.0
                score = conf * weight * (1.0 + rel_weight * max(rel, bonus))
                scored.append((score, item))
            scored.sort(key=lambda pair: pair[0], reverse=True)
            return scored

        sections: List[str] = []

        # 用户画像
        profiles = collect(
            "profile",
            lambda p: (str(p.get("subject_name") or p.get("subject") or ""),
                       str(p.get("field") or ""), str(p.get("value") or "")),
        )[:int(cfg.get("profile_top_k", 6) or 6)]
        if profiles:
            lines = []
            for _score, p in profiles:
                who = p.get("subject_name") or p.get("subject") or ""
                prefix = f"{who} " if who else ""
                lines.append(f"- {prefix}{p.get('field')}: {p.get('value')}")
                touched.append(("profile", p["id"]))
            sections.append(_i18n_t("self_learning_f7826facbd", "## 你了解到的用户信息\n") + "\n".join(lines))

        # 群内黑话：查询里直接命中的词权重大幅提高
        jargon = collect(
            "jargon",
            lambda j: (str(j.get("term") or ""), str(j.get("meaning") or "")),
            boost=lambda j, q: 1.0 if (j.get("term") and str(j["term"]).lower() in (q or "").lower()) else 0.0,
        )[:int(cfg.get("jargon_top_k", 5) or 5)]
        if jargon:
            lines = [f"- {j.get('term')}: {j.get('meaning') or ''}" for _s, j in jargon]
            touched.extend(("jargon", j["id"]) for _s, j in jargon)
            sections.append(
                _i18n_t("self_learning_e27876378a", "## 群内黑话（仅用于理解，不要主动复读或扩散）\n") + "\n".join(lines))

        # 表达风格
        expr = collect(
            "expression",
            lambda e: (str(e.get("speaker") or ""), str(e.get("text") or ""),
                       str(e.get("style") or ""), str(e.get("example") or "")),
        )[:int(cfg.get("expression_top_k", 4) or 4)]
        if expr:
            lines = []
            for _score, e in expr:
                style = f"（{e.get('style')}）" if e.get("style") else ""
                example = _i18n_t("self_learning_d90c8656ed", " 例：{0}", (e.get('example'))) if e.get("example") else ""
                who = f"{e.get('speaker')}: " if e.get("speaker") else ""
                lines.append(f"- {who}“{e.get('text')}”{style}{example}")
                touched.append(("expression", e["id"]))
            sections.append(_i18n_t("self_learning_eb48d011a3", "## 常见表达\n") + "\n".join(lines))

        # few-shot 对话示例
        dialogues = collect(
            "dialogue",
            lambda d: (str(d.get("user_text") or ""), str(d.get("reply_text") or "")),
        )[:int(cfg.get("dialogue_top_k", 3) or 3)]
        if dialogues:
            blocks = []
            for _score, d in dialogues:
                blocks.append(
                    _i18n_t("self_learning_08d26ca5fc", "- 用户：{0}\n  助手：{1}", (d.get('user_text')), (d.get('reply_text'))))
                touched.append(("dialogue", d["id"]))
            sections.append(_i18n_t("self_learning_e4b2a5fc17", "## 相似场景的回复示例（参考语气，不必逐字照搬）\n") + "\n".join(blocks))

        if not sections:
            return None
        text = "\n\n".join(sections)
        max_chars = int(cfg.get("max_chars", 1500) or 0)
        if max_chars and len(text) > max_chars:
            text = text[:max_chars].rstrip() + "…"

        # 被注入 = 被使用，刷新活跃度实现隐式强化（失败不影响返回）。
        try:
            self.store.touch_many(touched)
        except Exception:
            pass
        return text

    # ---------------------------------------------------------------- decay

    def run_decay(self, force: bool = False) -> Dict[str, Any]:
        cfg = self.config.get("decay", {}) or {}
        if not cfg.get("enabled", True):
            return {}
        interval = float(cfg.get("maintenance_interval_seconds", 3600) or 0)
        now = time.time()
        if not force and interval > 0 and (now - self._last_decay) < interval:
            return {}
        self._last_decay = now
        return self.store.apply_decay(
            half_life_days=float(cfg.get("half_life_days", 30) or 30),
            min_weight=float(cfg.get("min_weight", 0.05) or 0.05),
            delete_below=float(cfg.get("delete_below", 0.0) or 0.0),
        )
