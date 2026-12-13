"""长期记忆调度：抽取、检索、混合召回、生命周期与整理。

移植自另一个桌宠的 ``memory/long_term.py``，改为同步实现：
- 检索在回合内同步执行（须快）；
- 记忆整理（consolidate）通过后台工作线程执行，不阻塞聊天；
- 关键词抽取优先使用 summary 模型，失败回退到 jieba 分词。

保留了 Chiyuki 的 ``scope`` / ``person`` 多会话隔离。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("long_term_memory")

import json
import queue
import re
import threading
from contextvars import ContextVar
from typing import Any, Callable, Dict, List, Optional, Sequence

from .archive import LayeredArchive
from .atom_store import AtomStore
from .embedder import BaseEmbedder, EmbeddingError
from .hybrid_retriever import HybridRetriever
from .lifespan import LifespanManager
from .memory_processor import MemoryProcessor, _normalise_messages
from .models import MemoryAtom, AtomType, AtomStatus
from .scopes import compose_scope, normalize_platform, parse_scope, workspace_tag

from src.logger import get_logger

log = get_logger("long_term_memory")


_GROUP_RE = re.compile(r"QQ 群「(.+?)」\((\d+)\)")
_PRIVATE_RE = re.compile(r"QQ 用户「(.+?)」\((\d+)\)")
_WEB_USER_RE = re.compile(r"<web_user>(.*?)</web_user>", re.IGNORECASE | re.DOTALL)
_TRIGGER_RE = re.compile(r"^(.+?)\((\d+)\):[ \t]*(.*)$", re.MULTILINE)

# 用户在问“刚才那件事”时，才自动把最近的原文带进上下文。
_TIME_HINT_RE = re.compile(
    r"(刚才|刚刚|刚刚说|上一条|上次|上回|那天|那天说|还记得|记不记得|"
    r"我说过|我说的话|原话|昨天|昨晚|前天|今早|早上说|之前说)"
)

_KEYWORD_PROMPT = (
    _i18n_t("long_term_memory_31a1fe7a65", "你是一个专业的关键词提取助手，专门服务于记忆检索系统。"
    "请从用户消息中提取 3-5 个最能代表核心意图的关键词或短语。"
    '只输出一个 JSON 对象，格式为 {"keywords": ["关键词1", "关键词2"]}，'
    "不要输出任何其他文字。")
)

# 当前回合解析出的 scope。用 ContextVar 而不是实例属性，多个 WebUI 会话 / QQ
# 群并发跑时各自只看到自己的值（同一人格共用一个 LongTermMemory 实例）。
_TURN_SCOPE: ContextVar[Optional[str]] = ContextVar("ltm_turn_scope", default=None)
_TURN_ALLOWED: ContextVar[Optional[frozenset]] = ContextVar(
    "ltm_turn_allowed", default=None)


class LongTermMemory:
    def __init__(
        self,
        store: AtomStore,
        embedder: BaseEmbedder,
        summary_client: Any = None,
        consolidation_interval: int = 5,
        recent_message_count: int = 40,
        retrieval_top_k: int = 5,
        retrieval_enabled: bool = True,
        use_keyword_extractor: bool = True,
        include_global: bool = True,
        isolation_platform: bool = False,
        isolation_workspace: bool = False,
        legacy_scopes: bool = True,
        share_global: bool = True,
        decay_interval: int = 3600,
        cleanup_threshold: float = 0.3,
        cleanup_days: int = 30,
        max_chars: int = 1200,
        summarizer_system_prompt: Optional[str] = None,
        summarizer_prompt_provider: Optional[Callable[[], str]] = None,
        summarizer_temperature: float = 0.5,
        summarizer_max_tokens: int = 4096,
        debug: bool = False,
    ):
        self._store = store
        self._embedder = embedder
        self._summary = summary_client
        self._consolidation_interval = max(1, int(consolidation_interval))
        self._recent_message_count = max(1, int(recent_message_count))
        self._retrieval_top_k = max(1, int(retrieval_top_k))
        self._retrieval_enabled = retrieval_enabled
        self._use_keyword_extractor = use_keyword_extractor
        self._include_global = include_global
        # 记忆隔离：把「平台」和「工作区」编进 scope，见 scopes.py。
        self._isolation_platform = bool(isolation_platform)
        self._isolation_workspace = bool(isolation_workspace)
        self._legacy_scopes = bool(legacy_scopes)
        self._share_global = bool(share_global)
        self._max_chars = max_chars
        self._summarizer_prompt_provider = summarizer_prompt_provider
        self.debug = debug

        self._retriever = HybridRetriever(store)
        self._processor = MemoryProcessor(
            summary_client=summary_client,
            system_prompt=summarizer_system_prompt,
            temperature=summarizer_temperature,
            max_tokens=summarizer_max_tokens,
            debug=debug,
        )
        self._lifespan = LifespanManager(
            store=store,
            retriever=self._retriever,
            decay_interval=decay_interval,
            cleanup_threshold_importance=cleanup_threshold,
            cleanup_days=cleanup_days,
            debug=debug,
        )

        self._queue: "queue.Queue" = queue.Queue(maxsize=64)
        self._worker: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._rounds = 0

        # 分层原话档案（由 registry 注入；没有档案时所有相关功能自动跳过）
        self._archive: Optional[LayeredArchive] = None
        self._archive_auto_inject = True
        self._archive_inject_max_chars = 600
        self._archive_inject_max_hours = 2
        self._recent_turn_hashes: List[str] = []
        self._last_scope = "global"
        self._last_base_scope = "global"
        self._last_allowed_scopes: frozenset = frozenset()

    # -------------------------------------------------------------- lifecycle

    def start(self) -> None:
        self._lifespan.start()
        if self._worker is None or not self._worker.is_alive():
            self._stop.clear()
            self._worker = threading.Thread(
                target=self._worker_loop, name="ltm-consolidate", daemon=True
            )
            self._worker.start()

    def stop(self) -> None:
        self._lifespan.stop()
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

    # ---------------------------------------------------------------- scoping

    @staticmethod
    def extract_scope(message: str) -> "tuple[str, str]":
        """从注入的 QQ 上下文块推导 (scope, person)。"""
        text = message or ""
        group = _GROUP_RE.search(text)
        if group:
            return f"group:{group.group(2)}", group.group(2)
        private = _PRIVATE_RE.search(text)
        if private:
            return f"person:{private.group(2)}", private.group(2)
        web = _WEB_USER_RE.search(text)
        if web:
            name = web.group(1).strip()
            if name:
                return f"person:web:{name}", name
        triggers = _TRIGGER_RE.findall(text)
        if triggers:
            return "global", triggers[-1][1]
        return "global", ""

    def allowed_scopes(self, message: str, platform: Optional[str] = None,
                       workspace: Optional[str] = None) -> set:
        """检索时允许的 scope 集合：本会话 scope + （可选）旧 scope + 全局。

        ``platform`` / ``workspace`` 不给时按消息标注和当前绑定环境推断，因此
        调用方（pytest、CLI 之外的脚本）不需要额外准备上下文。
        """
        scope, _person = self.resolve_scope(
            message, platform=platform, workspace=workspace)
        base = self.base_scope(message)
        self._last_scope = scope
        self._last_base_scope = base
        allowed = {scope}
        # 升级前写入的记录只有 base scope：默认（legacy=True）继续可读，否则
        # 旧记忆会在开启隔离的瞬间“消失”。新写入一律是新格式。
        # base == "global" 是公共桶本身，单独由 share_global 控制，不在此列。
        if self._legacy_scopes and base != scope and base != "global":
            allowed.add(base)
        if self._include_global and self._share_global:
            allowed.add("global")
        self._last_allowed_scopes = frozenset(allowed)
        # 绑定到当前上下文，工具 / 命令随后读到的是本回合的值，而不是可能被
        # 另一个并发会话覆盖的实例属性。
        _TURN_SCOPE.set(scope)
        _TURN_ALLOWED.set(frozenset(allowed))
        return allowed

    # ------------------------------------------------------- scope resolution

    @staticmethod
    def base_scope(message: str) -> str:
        """会话身份（不含平台/工作区），也是旧版 scope 的写法。"""
        base, _person = LongTermMemory.extract_scope(message or "")
        return base or "global"

    @staticmethod
    def _current_workspace() -> str:
        try:
            from src.workspace import current_workspace
            return current_workspace()
        except Exception:
            return ""

    @staticmethod
    def _detect_platform(message: str) -> str:
        try:
            from src.plugin import detect_platform
            platform = normalize_platform(detect_platform(message or ""))
        except Exception:
            platform = "cli"
        if platform != "cli":
            return platform
        # ``detect_platform`` keys off the annotated wrappers. A raw QQ line
        # ("QQ 群「…」(123)") or a bare ``<web_user>`` body may reach a plugin
        # without them, so fall back to the conversation identity.
        base = LongTermMemory.base_scope(message)
        if base.startswith("person:web:"):
            return "web"
        if base.startswith("group:") or base.startswith("person:"):
            return "qq"
        return platform

    def decorate_scope(self, base: str, message: str = "", *,
                       platform: Optional[str] = None,
                       workspace: Optional[str] = None) -> str:
        """把 ``base`` 和已启用的维度拼成一个 scope 字符串。"""
        clean_base = str(base or "").strip() or "global"
        plat = ""
        if self._isolation_platform:
            plat = (normalize_platform(platform) if platform
                    else self._detect_platform(message))
        tag = ""
        if self._isolation_workspace:
            tag = workspace_tag(
                workspace if workspace is not None else self._current_workspace())
        return compose_scope(clean_base, plat, tag)

    def resolve_scope(self, message: str, *, platform: Optional[str] = None,
                      workspace: Optional[str] = None) -> "tuple[str, str]":
        """返回 ``(scope, person)``，scope 已带上启用的隔离维度。"""
        base, person = self.extract_scope(message or "")
        return self.decorate_scope(
            base, message or "", platform=platform, workspace=workspace), person

    def archive_scopes(self, message: str = "", *, platform: Optional[str] = None,
                       workspace: Optional[str] = None) -> List[str]:
        """原话档案要看的目录，按优先级排列（新 scope → 旧 base）。"""
        scope, _person = self.resolve_scope(
            message, platform=platform, workspace=workspace)
        scopes = [scope]
        base = self.base_scope(message)
        if self._legacy_scopes and base not in scopes:
            scopes.append(base)
        return scopes

    # -- 当前会话（工具、/memory 命令在同一回合里读这些值）--------------------

    def current_scope(self) -> str:
        return _TURN_SCOPE.get() or self._last_scope or "global"

    def current_base_scope(self) -> str:
        scope = _TURN_SCOPE.get()
        if scope:
            return parse_scope(scope)[0]
        return self._last_base_scope or "global"

    def current_allowed_scopes(self) -> set:
        cached = _TURN_ALLOWED.get() or self._last_allowed_scopes
        if cached:
            return set(cached)
        allowed = {self.current_scope()}
        base = self.current_base_scope()
        if self._legacy_scopes and base != self.current_scope() and base != "global":
            allowed.add(base)
        if self._include_global and self._share_global:
            allowed.add("global")
        return allowed

    @staticmethod
    def _clean_for_query(message: str) -> str:
        """把（可能带 QQ 上下文的）用户消息还原成核心文本。"""
        text = message or ""
        marker = _i18n_t("long_term_memory_8ef0b9267e", "当前需要你回应的消息:")
        if marker in text:
            text = text.split(marker, 1)[1].split("---", 1)[0]
        text = re.sub(r"</?qq_context>", " ", text)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"^\s*---\s*$", " ", text, flags=re.MULTILINE)
        text = re.sub(
            r"^(?:你正在|当前时间:|最近聊天记录:|请以你的角色|（无）)",
            " ", text, flags=re.MULTILINE,
        )
        return " ".join(text.split())[:500]

    # ---------------------------------------------------------------- archive

    def attach_archive(
        self,
        archive: Optional[LayeredArchive],
        *,
        auto_inject: bool = True,
        inject_max_chars: int = 600,
        inject_max_hours: int = 2,
    ) -> None:
        self._archive = archive
        self._archive_auto_inject = bool(auto_inject)
        self._archive_inject_max_chars = max(80, int(inject_max_chars or 600))
        self._archive_inject_max_hours = max(1, int(inject_max_hours or 2))

    @property
    def archive(self) -> Optional[LayeredArchive]:
        return self._archive

    @staticmethod
    def extract_new_turns(message: str) -> List[Dict[str, str]]:
        """从 QQ 上下文块里取出「当前需要你回应的消息」那几行。"""
        text = message or ""
        marker = _i18n_t("long_term_memory_8ef0b9267e", "当前需要你回应的消息:")
        if marker in text:
            block = text.split(marker, 1)[1]
        elif "你正在 QQ" in text or "<qq_context>" in text:
            block = ""
        else:
            block = text
        if "---" in block:
            block = block.split("---", 1)[0]
        # 去掉可能残留的标签行
        block = re.sub(r"^\s*<[^>]+>\s*$", "", block, flags=re.MULTILINE)

        matches = list(_TRIGGER_RE.finditer(block))
        if not matches:
            cleaned = LongTermMemory._clean_for_query(text)
            return [{"name": "", "user_id": "", "content": cleaned}] if cleaned else []

        turns: List[Dict[str, str]] = []
        for idx, match in enumerate(matches):
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(block)
            content = (match.group(3) or "").strip()
            # 后续行（多行消息）接到同一句里
            tail = block[match.end():end].strip()
            if tail:
                content = f"{content} {tail}".strip()
            if not content:
                continue
            turns.append({
                "name": match.group(1).strip(),
                "user_id": match.group(2).strip(),
                "content": content,
            })
        return turns

    def record_turn(
        self,
        message: str,
        answer: str = "",
        *,
        scope: Optional[str] = None,
        person: str = "",
        assistant_name: str = "",
        ts: Optional[float] = None,
    ) -> int:
        """把这一轮的原话写进分层档案。返回写入条数。"""
        archive = self._archive
        if archive is None:
            return 0
        if scope is None:
            scope, person = self.resolve_scope(message)
        if scope:
            self._last_scope = scope
        turns = self.extract_new_turns(message)
        if not turns and not answer:
            return 0

        written = 0
        now = ts
        for turn in turns:
            fingerprint = (
                f"{scope}|{turn.get('name','')}|{turn.get('content','')[:200]}"
            )
            if fingerprint in self._recent_turn_hashes:
                continue
            self._recent_turn_hashes.append(fingerprint)
            if len(self._recent_turn_hashes) > 200:
                self._recent_turn_hashes = self._recent_turn_hashes[-100:]
            if archive.append(
                scope,
                role="user",
                name=turn.get("name", ""),
                content=turn.get("content", ""),
                ts=now,
                user_id=turn.get("user_id", ""),
            ):
                written += 1
        if answer:
            if archive.append(
                scope,
                role="assistant",
                name=assistant_name,
                content=answer,
                ts=now,
            ):
                written += 1
        return written

    def archive_context(self, message: str) -> str:
        """用户提到「刚才 / 上次 / 还记得」时，带出最近一小段原文。"""
        archive = self._archive
        if archive is None or not self._archive_auto_inject:
            return ""
        turns = self.extract_new_turns(message)
        probe = " ".join(t.get("content", "") for t in turns) or \
            self._clean_for_query(message)
        if not probe or not _TIME_HINT_RE.search(probe):
            return ""
        for candidate in self.archive_scopes(message):
            try:
                text = archive.recent(
                    candidate,
                    max_hours=self._archive_inject_max_hours,
                    max_chars=self._archive_inject_max_chars,
                )
            except Exception as exc:
                if self.debug:
                    log.error(_i18n_t("long_term_memory_334f7f1841", "读取原话档案失败 ({0}): {1}", (candidate), (exc)))
                continue
            if text:
                return _i18n_t("long_term_memory_f8af1a749f", "[最近的原始对话]\n") + text
        return ""

    def recall_archive(
        self,
        date: str = "",
        time: str = "",
        scope: str = "",
        max_chars: int = 6000,
    ) -> str:
        archive = self._archive
        if archive is None:
            return _i18n_t("long_term_memory_725009a23e", "原话档案未启用。")
        candidates: List[str]
        if scope:
            candidates = [scope]
        else:
            candidates = [self.current_scope()]
            base = self.current_base_scope()
            if self._legacy_scopes and base and base not in candidates:
                candidates.append(base)
        start = end = ""
        token = (time or "").strip()
        if token:
            if "-" in token:
                parts = token.split("-", 1)
                start, end = parts[0], parts[1]
            elif token.endswith("点"):
                start = token[:-1]
            else:
                start = end = token
        for candidate in candidates:
            text = archive.recall(
                candidate, date=date, start=start, end=end, max_chars=max_chars)
            if text:
                return text
        return _i18n_t("long_term_memory_9faf7ea54c", "没有找到那个时间段的原话。")

    def search_archive(
        self,
        keyword: str,
        days: int = 0,
        limit: int = 10,
        scope: str = "",
        max_chars: int = 4000,
    ) -> str:
        archive = self._archive
        if archive is None:
            return _i18n_t("long_term_memory_725009a23e", "原话档案未启用。")
        if not str(keyword or "").strip():
            return _i18n_t("long_term_memory_30ea24dfad", "请给出要检索的关键词。")
        target_scope = str(scope or "").strip()
        all_scopes = False
        if target_scope.lower() in ("all", "全部", "*"):
            target_scope = ""
            all_scopes = True
        if not target_scope and not all_scopes:
            target_scope = self.current_scope()
        text = archive.search(
            keyword, scope=target_scope, limit=limit, days=days, max_chars=max_chars)
        if not text and not all_scopes and self._legacy_scopes:
            base = self.current_base_scope()
            if base and base != target_scope:
                text = archive.search(
                    keyword, scope=base, limit=limit, days=days,
                    max_chars=max_chars)
        return text or _i18n_t("long_term_memory_ab378d6528", "档案里没有找到「{0}」。", (keyword))

    # -------------------------------------------------------------- retrieval

    def retrieve(
        self,
        query: str,
        top_k: Optional[int] = None,
        allowed_scopes: Optional[Sequence[str]] = None,
    ) -> List[MemoryAtom]:
        k = top_k or self._retrieval_top_k
        return self._retriever.retrieve(
            query=query,
            embedder=self._embedder,
            top_k=k,
            allowed_scopes=allowed_scopes,
        )

    def retrieve_keyword(self, query: str, top_k: Optional[int] = None,
                         allowed_scopes: Optional[Sequence[str]] = None
                         ) -> List[MemoryAtom]:
        k = top_k or self._retrieval_top_k
        return self._retriever.retrieve_keyword_only(
            query, top_k=k, allowed_scopes=allowed_scopes
        )

    def retrieve_vector(self, query: str, top_k: Optional[int] = None,
                        allowed_scopes: Optional[Sequence[str]] = None
                        ) -> List[MemoryAtom]:
        k = top_k or self._retrieval_top_k
        return self._retriever.retrieve_vector_only(
            query, self._embedder, top_k=k, allowed_scopes=allowed_scopes
        )

    def extract_keywords(self, text: str) -> List[str]:
        """LLM 关键词提取，失败回退到 jieba 分词。"""
        if not text or not text.strip():
            return []
        if self._use_keyword_extractor and self._summary is not None:
            try:
                resp = self._summary.summarize(
                    _KEYWORD_PROMPT,
                    text[:500],
                    temperature=0.6,
                    max_tokens=256,
                )
                kws = self._parse_keywords_json(resp or "")
                if kws:
                    return kws[:8]
            except Exception as exc:
                if self.debug:
                    log.error(_i18n_t("long_term_memory_43ffa5ece2", "关键词提取失败，回退分词: {0}", (exc)))
        return self._processor.extract_keywords(text)

    @staticmethod
    def _parse_keywords_json(content: str) -> List[str]:
        if not content:
            return []
        cleaned = content.strip()
        if cleaned.startswith("```json"):
            cleaned = cleaned[7:]
        elif cleaned.startswith("```"):
            cleaned = cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        cleaned = cleaned.strip()

        data = None
        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError:
            m = re.search(r"\{[\s\S]*\}", cleaned)
            if m:
                try:
                    data = json.loads(m.group(0))
                except json.JSONDecodeError:
                    data = None

        if isinstance(data, dict):
            for key in ("keywords", "words", "query", "queries", "topics", "tags"):
                val = data.get(key)
                if val is not None:
                    return LongTermMemory._coerce_keyword_list(val)
            return []
        if isinstance(data, list):
            return LongTermMemory._coerce_keyword_list(data)
        return []

    @staticmethod
    def _coerce_keyword_list(val: Any) -> List[str]:
        out: List[str] = []
        if isinstance(val, str):
            for part in re.split(r"[\n,，;；]", val):
                k = part.strip()
                if 2 <= len(k) <= 30:
                    out.append(k)
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, str):
                    k = item.strip()
                    if 2 <= len(k) <= 30:
                        out.append(k)
        return out

    def recall_and_format(
        self,
        user_message: str,
        top_k: Optional[int] = None,
        allowed_scopes: Optional[Sequence[str]] = None,
    ) -> str:
        """基于当前用户消息召回相关记忆并格式化为注入文本。"""
        if not self._retrieval_enabled or not user_message or not user_message.strip():
            return ""
        k = top_k or self._retrieval_top_k

        # 把（可能带 QQ 上下文的）消息还原为核心文本再检索，避免把整段
        # 聊天记录丢给关键词模型或向量模型。
        query_text = self._clean_for_query(user_message) or user_message
        keywords = self.extract_keywords(query_text)

        queries: List[str] = []
        if keywords:
            queries.append(" ".join(keywords))
        queries.append(query_text)

        seen: set = set()
        fused: List[MemoryAtom] = []
        for q in queries:
            q = q.strip()
            if not q:
                continue
            try:
                results = self.retrieve(q, top_k=k + 2, allowed_scopes=allowed_scopes)
            except Exception as exc:
                if self.debug:
                    log.error(f"检索失败 query={q[:40]!r}: {exc}")
                continue
            for r in results:
                aid = r.atom_id or r.content
                if aid not in seen:
                    seen.add(aid)
                    fused.append(r)

        if not fused:
            return ""

        fused.sort(key=lambda a: a.effective_importance, reverse=True)
        fused = fused[:k]
        return self._format_atoms(fused)

    def _format_atoms(self, atoms: List[MemoryAtom]) -> str:
        lines = [_i18n_t("long_term_memory_0c46298c51", "[相关记忆]")]
        total = len(lines[0])
        for mem in atoms:
            eff = mem.effective_importance
            prefix = "📌" if eff > 7 else "•"
            tags = mem.tags
            tag_str = f" #{' #'.join(tags)}" if tags else ""
            sentiment_str = f" [{mem.sentiment}]" if mem.sentiment else ""
            entry = f"{prefix} {mem.content} (重要性:{eff:.1f}){sentiment_str}{tag_str}"
            if total + len(entry) > self._max_chars:
                break
            lines.append(entry)
            total += len(entry)
            key_facts = mem.key_facts
            if key_facts:
                facts = "；".join(f"·{f}" for f in key_facts[:3])
                lines.append(f"  {facts}")
                total += len(facts)
        return "\n".join(lines) if len(lines) > 1 else ""

    # ------------------------------------------------------------- extraction

    def _refresh_summarizer_prompt(self) -> None:
        """Re-render the persona-aware extraction prompt before a consolidation."""
        provider = self._summarizer_prompt_provider
        if provider is None:
            return
        try:
            prompt = provider()
        except Exception as exc:
            if self.debug:
                log.error(_i18n_t("long_term_memory_0c9929a1ec", "刷新记忆总结 prompt 失败: {0}", (exc)))
            return
        if prompt:
            self._processor.set_system_prompt(prompt)

    def should_consolidate(self, round_count: int) -> bool:
        return round_count > 0 and round_count % self._consolidation_interval == 0

    def consolidate(self, messages: Any, scope: Optional[str] = None,
                    person: Optional[str] = None) -> int:
        """从最近对话中抽取记忆原子并写入存储。返回新增条数。

        ``scope``/``person`` 可由调用方显式指定（混合触发时按会话缓冲传入），
        未指定时回退到从最近一条用户消息推断。
        """
        normalised = _normalise_messages(messages)
        recent = normalised[-self._recent_message_count:]
        if not recent:
            return 0

        self._refresh_summarizer_prompt()
        atoms = self._processor.extract_from_conversation(recent)
        if not atoms:
            return 0

        # 作用域：优先用调用方传入的会话 scope，否则取自最近一条用户消息
        if scope is None:
            scope, person = "global", ""
            for m in reversed(recent):
                if m.get("role") == "user":
                    scope, person = self.extract_scope(m.get("content", ""))
                    break
        person = person or ""

        stored = 0
        for atom in atoms:
            if self._embedder.configured:
                try:
                    atom.embedding = self._embedder.embed(atom.content)
                except EmbeddingError:
                    pass
                except Exception:
                    pass
            atom.scope = scope
            atom.person = person
            atom_id = self._store.add(atom)
            if atom.metadata.get("tags"):
                self._store.add_tags(atom_id, atom.metadata["tags"])
            stored += 1
        if self.debug:
            log.info(_i18n_t("long_term_memory_75de129b3c", "已存储 {0} 条新记忆", (stored)))
        return stored

    def schedule_consolidation(self, messages: Any, scope: Optional[str] = None,
                               person: Optional[str] = None) -> None:
        """把整理任务丢进后台队列（不阻塞）。"""
        try:
            self._queue.put_nowait((messages, scope, person))
        except queue.Full:
            pass

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            if item is None:
                break
            try:
                messages, scope, person = item
                self.consolidate(messages, scope=scope, person=person)
            except Exception as exc:
                if self.debug:
                    log.error(_i18n_t("long_term_memory_8ff919d137", "整理异常: {0}", (exc)))

    # --------------------------------------------------------------- writings

    def add_memory(
        self,
        content: str,
        atom_type: str = "unknown",
        importance: float = 5.0,
        tags: Optional[Sequence[str]] = None,
        scope: str = "global",
        person: str = "",
        source: str = "manual",
    ) -> str:
        try:
            at = AtomType(atom_type)
        except ValueError:
            at = AtomType.UNKNOWN
        atom = MemoryAtom(content=content, atom_type=at, importance=float(importance),
                          source=source, scope=scope, person=person)
        if self._embedder.configured:
            try:
                atom.embedding = self._embedder.embed(content)
            except Exception:
                pass
        atom_id = self._store.add(atom)
        if tags:
            self._store.add_tags(atom_id, list(tags))
        return atom_id

    def delete_memory(self, atom_id: str) -> bool:
        return self._store.delete(atom_id)

    def get_memory(self, atom_id: str) -> Optional[MemoryAtom]:
        return self._store.get(atom_id)

    def clear(self) -> int:
        count = self._store.count()
        self._store.clear()
        return count

    def get_statistics(self) -> Dict[str, Any]:
        return {
            "total": self._store.count(),
            "active": self._store.count(AtomStatus.ACTIVE),
            "weak": self._store.count(AtomStatus.WEAK),
            "forgotten": self._store.count(AtomStatus.FORGOTTEN),
        }

    def stats(self) -> str:
        stats = self.get_statistics()
        atoms = self._store.get_all()
        type_counts: Dict[str, int] = {}
        for a in atoms:
            type_counts[a.atom_type.value] = type_counts.get(a.atom_type.value, 0) + 1
        dist = ", ".join(f"{k}:{v}" for k, v in sorted(type_counts.items())) or _i18n_t("long_term_memory_c6db273746", "（空）")
        return (
            _i18n_t("long_term_memory_60fa8b81b7", "长期记忆共 {0} 条 (active:{1} weak:{2} forgotten:{3})。类型分布: {4}", (stats['total']), (stats['active']), (stats['weak']), (stats['forgotten']), (dist))
        )

    def list_memories(self, limit: int = 20, status: Optional[AtomStatus] = None) -> str:
        atoms = self._store.get_all()
        if status is not None:
            atoms = [a for a in atoms if a.status == status]
        atoms = atoms[: max(1, limit)]
        if not atoms:
            return _i18n_t("long_term_memory_b68019c075", "没有记忆。")
        out = []
        for a in atoms:
            out.append(
                f"[{a.atom_id[:8]}] ({a.atom_type.value}/{a.status.value}) "
                f"{a.content} (重要性:{a.importance:.0f})"
            )
        return "\n".join(out)

    def similar_to(self, query: str, top_k: int = 5) -> str:
        if not self._embedder.configured:
            return _i18n_t("long_term_memory_77790f6976", "embedding 未配置。")
        try:
            atoms = self.retrieve(query, top_k=top_k)
        except Exception as exc:
            return _i18n_t("long_term_memory_6689ac2a2c", "检索失败: {0}", (exc))
        if not atoms:
            return _i18n_t("long_term_memory_abd1233fda", "没有找到相关记忆。")
        return "\n".join(
            f"[{a.atom_id[:8]}] ({a.effective_importance:.2f}) {a.content}"
            for a in atoms
        )

    # ------------------------------------------------------------------ admin

    @property
    def store(self) -> AtomStore:
        return self._store

    @property
    def embedder(self) -> BaseEmbedder:
        return self._embedder
