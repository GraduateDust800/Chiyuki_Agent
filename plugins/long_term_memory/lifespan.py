"""记忆生命周期管理：衰减、过期清理、被访问记忆强化。

移植自另一个桌宠的 ``memory/lifespan.py``，把 asyncio 循环改为后台线程，
以契合 Chiyuki 的同步插件运行时。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("long_term_memory")

import threading
import time
from typing import Optional

from .atom_store import AtomStore
from .hybrid_retriever import HybridRetriever
from .models import AtomStatus

from src.logger import get_logger

log = get_logger("long_term_memory")


class LifespanManager:
    def __init__(
        self,
        store: AtomStore,
        retriever: Optional[HybridRetriever] = None,
        decay_interval: int = 3600,
        cleanup_threshold_importance: float = 0.3,
        cleanup_days: int = 30,
        debug: bool = False,
    ):
        self._store = store
        self._retriever = retriever
        self._decay_interval = max(1, int(decay_interval))
        self._cleanup_threshold = cleanup_threshold_importance
        self._cleanup_days = cleanup_days
        self.debug = debug
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._running = False

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="ltm-lifespan", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        self._stop.set()
        if self._thread is not None:
            try:
                self._thread.join(timeout=2.0)
            except Exception:
                pass
            self._thread = None

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as exc:  # pragma: no cover - background best effort
                if self.debug:
                    log.error(_i18n_t("long_term_memory_da88c24e8e", "生命周期维护异常: {0}", (exc)))
            # 可中断的等待
            self._stop.wait(self._decay_interval)

    def run_once(self) -> None:
        self._apply_decay()
        self._cleanup_expired()
        self._reinforce_active()

    def _apply_decay(self) -> int:
        atoms = self._store.get_all()
        updated = 0
        for atom in atoms:
            if atom.status == AtomStatus.FORGOTTEN:
                continue
            eff = atom.effective_importance
            if eff <= 0:
                self._store.update_status(atom.atom_id, AtomStatus.FORGOTTEN)
                updated += 1
            elif eff <= self._cleanup_threshold:
                self._store.update_status(atom.atom_id, AtomStatus.WEAK)
                updated += 1
        return updated

    def _cleanup_expired(self) -> int:
        expired = self._store.get_expired_atoms()
        for atom in expired:
            self._store.update_status(atom.atom_id, AtomStatus.FORGOTTEN)
        return len(expired)

    def _reinforce_active(self) -> int:
        cutoff = time.time() - self._cleanup_days * 86400
        atoms = self._store.get_all()
        reinforced = 0
        for atom in atoms:
            if atom.accessed_at > cutoff and atom.status == AtomStatus.WEAK:
                self._store.update_status(atom.atom_id, AtomStatus.ACTIVE)
                reinforced += 1
        return reinforced
