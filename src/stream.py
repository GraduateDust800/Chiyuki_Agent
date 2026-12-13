import json
import queue
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from .i18n import I18n

from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.rule import Rule
from rich.text import Text

from .renderer import LiveMarkdownRenderer
from .summarizer import ThinkingSummarizer
from .i18n import current_language, get_i18n


@dataclass
class ProcessResult:
    final_answer: str
    full_reasoning: str
    tool_calls: List[Dict[str, Any]]


@dataclass
class _ToolCallAcc:
    id: str = ""
    name: str = ""
    arguments: str = ""
    # Last name handed to the UI, so a tool name that arrives in fragments
    # ("read_" + "file") can be re-announced as it completes instead of being
    # displayed half-finished for the rest of the call.
    _announced_name: str = ""
    # How many characters of ``arguments`` the UI already received. The raw
    # JSON is streamed as deltas so the card can show a live, highlighted
    # preview; anything that arrived before the id/name were known is flushed
    # in one piece the first time the call is announced.
    _sent_args: int = 0


class _StreamPump:
    """Drain a model stream on a background thread.

    The consumer thread can block for seconds at a time while it summarizes a
    reasoning block or renders the UI. Reading the SSE socket directly on that
    thread leaves the upstream connection unread during every pause; DeepSeek
    (and gateways in front of it) can then reset the stalled stream. This pump
    keeps reading as fast as the server sends and hands chunks to the consumer
    through an unbounded queue, so consumer back-pressure never reaches the
    socket.
    """

    _DONE = object()

    def __init__(self, stream):
        self._stream = stream
        self._queue: "queue.Queue" = queue.Queue()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="model-stream-pump", daemon=True
        )
        self._started = False

    def _run(self) -> None:
        try:
            for item in self._stream:
                if self._stop.is_set():
                    break
                self._queue.put(item)
        except BaseException as exc:  # noqa: BLE001 - forwarded to the consumer
            self._queue.put(exc)
        finally:
            self._queue.put(self._DONE)

    def __iter__(self):
        if not self._started:
            self._started = True
            self._thread.start()
        while True:
            item = self._queue.get()
            if item is self._DONE:
                return
            if isinstance(item, BaseException):
                raise item
            yield item

    def stop(self) -> None:
        self._stop.set()


class StreamProcessor:
    def __init__(self, summarizer: ThinkingSummarizer, char_delay: float = 0.01,
                 show_thinking: bool = True, terminal_output: bool = True,
                 callbacks: Optional[Dict[str, Callable]] = None,
                 i18n: Optional[Any] = None,
                 summarize_thinking: bool = True,
                 thinking_group_size: int = 4,
                 thinking_stream: bool = True):
        self.summarizer = summarizer
        self.char_delay = char_delay
        self.show_thinking = show_thinking
        self.summarize_thinking = summarize_thinking
        # ``True`` summarises reasoning as it arrives (paragraph groups).
        # ``False`` buffers the complete reasoning trace and sends it to the
        # summary model once when the model iteration ends. Non-streaming
        # frontends use the latter so the summary sees the whole thought
        # process instead of several unrelated fragments.
        self.thinking_stream = bool(thinking_stream)
        # Number of consecutive thinking paragraphs folded into a single
        # summary request. Batching keeps the summary model from being called
        # once per paragraph; a trailing short group is still summarized on its
        # own during the final flush.
        self.thinking_group_size = max(1, int(thinking_group_size or 1))
        self.terminal_output = terminal_output
        self.callbacks = callbacks or {}
        self.i18n = i18n
        # Recent conversation text handed to the summary model so folded
        # thinking stays anchored to what the user asked. Set by ChatSession
        # before each turn; intentionally not cleared by ``reset`` because a
        # turn spans several ``process`` (model iteration) calls.
        self.summary_context = ""
        # Optional event-like object (``threading.Event``, or the
        # ``src.cancellation.TurnCancel`` token that merges the frontend's stop
        # button with ``/stop``) used to abort a running turn. Checked between
        # stream chunks so a stop request stops feeding new content without
        # killing the producing HTTP connection abruptly.
        self.cancel_event = None

        # Monotonic across the whole agent turn. ``process`` is called once per
        # model iteration (i.e. once per tool round); a reasoning model emits a
        # fresh trace each time. Keeping this counter out of ``reset`` stops
        # every iteration from restarting at "Step 1" and colliding in the UI.
        self.step_counter = 0

        if terminal_output:
            self.console = Console()
            self.renderer = LiveMarkdownRenderer(char_delay=char_delay,
                                                 console=self.console,
                                                 i18n=i18n)
        self.reset()

    def _emit(self, event: str, **data):
        cb = self.callbacks.get(event)
        if cb:
            try:
                cb(data)
            except Exception:
                pass

    def reset(self):
        self.full_original = ""
        self.full_summary = ""
        self.summary_count = 0
        self.all_summaries = []

    def process(self, stream) -> ProcessResult:
        self.reset()

        buffer = ""
        pending: List[str] = []
        final_answer = ""
        done_reasoning = False
        tool_calls_acc: Dict[int, _ToolCallAcc] = {}
        thinking_printed = False

        # Read the upstream socket on a dedicated thread so the slow work done
        # below (summarizing reasoning blocks, rendering, progress callbacks)
        # never leaves the SSE connection unread and triggers a peer reset.
        pump = _StreamPump(stream)
        try:
            for chunk in pump:
                if self.cancel_event is not None and self.cancel_event.is_set():
                    break
                choices = chunk.get("choices", [])
                if not choices:
                    continue

                delta = choices[0].get("delta", {})

                tool_calls_delta = delta.get("tool_calls")
                if tool_calls_delta:
                    for tc in tool_calls_delta:
                        idx = tc.get("index", 0)
                        if idx not in tool_calls_acc:
                            tool_calls_acc[idx] = _ToolCallAcc()
                        acc = tool_calls_acc[idx]
                        # Some gateways (e.g. SiliconFlow-hosted Qwen instruct
                        # models) resend the tool_call with ``"id": null`` and
                        # ``"name": ""`` in every follow-up chunk. A blind
                        # assignment wipes the id/name captured from the first
                        # chunk, so the call becomes anonymous and is silently
                        # dropped by the ``if acc.name`` filter further down — the
                        # whole turn then ends with an empty answer. Only overwrite
                        # when the incoming value is actually non-empty.
                        if tc.get("id"):
                            acc.id = tc["id"]
                        func = tc.get("function")
                        if func:
                            incoming_name = func.get("name") or ""
                            if incoming_name:
                                # Two shapes exist in the wild: most gateways
                                # send the full name once (and sometimes repeat
                                # it on every chunk), while a few stream it in
                                # fragments. Replacing blindly would truncate
                                # the former case's repetitions but destroy the
                                # latter; appending blindly would duplicate the
                                # former. Cover both: a name that already starts
                                # with what we have is a full resend, anything
                                # else is a continuation fragment.
                                if not acc.name or incoming_name.startswith(acc.name):
                                    acc.name = incoming_name
                                elif not acc.name.endswith(incoming_name):
                                    acc.name += incoming_name
                            if func.get("arguments"):
                                acc.arguments += func["arguments"]
                        # Notify the frontend the instant a tool call is identified
                        # so it can show a card instead of leaving the cursor frozen
                        # in the answer bubble while arguments stream in. Re-emit
                        # whenever the name grows so the card never keeps showing a
                        # truncated tool name.
                        if acc.name and acc.id and acc.name != acc._announced_name:
                            acc._announced_name = acc.name
                            self._emit('tool:streaming', id=acc.id, name=acc.name, index=idx)
                        # Forward the raw argument JSON as it grows. Sent as a
                        # delta (not the whole accumulator) so a large payload
                        # -- e.g. a whole file body handed to ``write_file`` --
                        # is not retransmitted once per chunk. Deltas that
                        # arrived before the call was identified are flushed
                        # together here, which also keeps the ordering right:
                        # the card exists before its preview starts filling.
                        if acc.id and acc.name and len(acc.arguments) > acc._sent_args:
                            fragment = acc.arguments[acc._sent_args:]
                            acc._sent_args = len(acc.arguments)
                            self._emit('tool:args', id=acc.id, index=idx, text=fragment)

                reasoning = delta.get("reasoning_content")
                if reasoning:
                    if not thinking_printed:
                        if self.terminal_output and self.show_thinking:
                            thinking_label = "Thinking..."
                            if self.i18n:
                                thinking_label = self.i18n.t("thinking_label")
                            self.console.print(f"\n🧠 {thinking_label}", style="bold yellow")
                        self._emit('thinking:start')
                        thinking_printed = True
                    buffer += reasoning
                    if self.thinking_stream:
                        blocks = re.split(r'\n{2,}', buffer)
                        if len(blocks) > 1:
                            buffer = blocks[-1]
                            for block in blocks[:-1]:
                                self._enqueue_paragraph(pending, block)
                            self._drain_pending(pending)

                content = delta.get("content")
                if content:
                    if not done_reasoning:
                        if buffer.strip():
                            self._enqueue_paragraph(pending, buffer)
                            buffer = ""
                        self._drain_pending(pending, final=True)
                        # Only close the reasoning phase if one actually opened:
                        # a plain instruct model never emits reasoning_content, so
                        # announcing a (empty) thinking block here would make the
                        # UI show a bogus "Thought for 0.0s" on every reply.
                        if thinking_printed:
                            self._display_all_summaries()
                            self._emit('thinking:end', summaries=self.all_summaries)
                        if self.terminal_output:
                            self.console.print(Rule(style="blue"))
                            label = "💬 Final response:"
                            if self.i18n:
                                label = f"💬 {self.i18n.t('final_response_label')}"
                            self.console.print(label, style="bold green")
                            self.console.print(Rule(style="blue"))
                        self._emit('answer:start')
                        done_reasoning = True
                        if self.terminal_output:
                            self.renderer.start()
                    self._emit('answer:chunk', text=content)
                    if self.terminal_output:
                        self.renderer.extend(content)
                    final_answer += content
        finally:
            pump.stop()

        if buffer.strip():
            self._enqueue_paragraph(pending, buffer)
            buffer = ""
        self._drain_pending(pending, final=True)

        # A stop (or a newer message preempting the turn) can land while the
        # model is still thinking, before a single visible token exists.
        cancelled = self.cancel_event is not None and self.cancel_event.is_set()

        if not done_reasoning:
            self._display_all_summaries()
            if thinking_printed:
                self._emit('thinking:end', summaries=self.all_summaries)
            if self.terminal_output and not cancelled:
                self.console.print(Rule(style="blue"))
                self.console.print("💬 Final response:", style="bold green")
                self.console.print(Rule(style="blue"))
        else:
            if self.terminal_output:
                self.renderer.stop()

        # No visible answer was produced: the model ended right after its
        # chain of thought (some gateways only stream ``reasoning_content``,
        # or the whole token budget went into thinking), or the user stopped
        # it mid-thinking. The private reasoning must never be promoted to the
        # reply here -- that leaked it to the user as a half-finished
        # "answer" and also made the turn look complete, so it could not be
        # continued. The model client already retried with thinking off; if
        # that failed too, surface a short notice the user can act on. A stop
        # stays silent, exactly like an ordinary stopped turn.
        if (not done_reasoning and not final_answer and not tool_calls_acc
                and not cancelled):
            # ``self.i18n`` is None on the terminal-only paths; the shared
            # catalog then resolves the active language just the same.
            translator = self.i18n or get_i18n(current_language())
            final_answer = translator.t(
                "stream_17927ac656",
                "⚠️ 模型这次只产生了思考过程，没有给出正文喵…能再发一次吗？我重新回答。",
            )
            self._emit('answer:start')
            self._emit('answer:chunk', text=final_answer)

        if self.terminal_output:
            self.console.print()

        self._emit('answer:end', final_answer=final_answer)

        compiled = []
        for idx in sorted(tool_calls_acc.keys()):
            acc = tool_calls_acc[idx]
            if acc.name:
                try:
                    args = json.loads(acc.arguments) if acc.arguments else {}
                except json.JSONDecodeError:
                    args = {}
                compiled.append({
                    "id": acc.id,
                    "name": acc.name,
                    "arguments": args,
                })

        # The model is done: every call's arguments are complete. Announce it per
        # call so a card that is only waiting for its turn stops claiming it is
        # still "receiving parameters". Tools of one round run one after another,
        # so the ones behind the current call can sit here for many seconds --
        # without this event the UI showed the last call as "Receiving…" the whole
        # time even though its JSON was already complete and parsed.
        # ``tool:exec`` still upgrades each card to "running" when the executor
        # actually reaches it; a stopped turn emits nothing, since nothing runs.
        if not cancelled:
            for call in compiled:
                self._emit('tool:ready', id=call["id"], name=call["name"])

        return ProcessResult(
            final_answer=final_answer,
            full_reasoning=self.full_original,
            tool_calls=compiled,
        )

    def _enqueue_paragraph(self, pending: List[str], paragraph: str):
        paragraph = paragraph.strip()
        if not paragraph:
            return
        pending.append(paragraph)
        if self.full_original:
            self.full_original += "\n\n" + paragraph
        else:
            self.full_original = paragraph

    def _drain_pending(self, pending: List[str], final: bool = False):
        """Summarize pending paragraphs ``thinking_group_size`` at a time.

        While streaming we wait for a full group; during the final flush the
        remainder is processed as one (possibly short) group, so a leftover of
        two paragraphs is sent to the summary model as just those two.
        """
        while pending:
            if not final and len(pending) < self.thinking_group_size:
                return
            group = pending[:self.thinking_group_size]
            del pending[:self.thinking_group_size]
            self._process_block("\n\n".join(group))

    def _process_block(self, block: str):
        # Global, turn-wide step number (never reset between model iterations).
        self.step_counter += 1
        step = self.step_counter

        if not self.show_thinking:
            self.summary_count += 1
            collapsed_text = "(thinking collapsed)"
            if self.i18n:
                collapsed_text = self.i18n.t("thinking_collapsed")
            self.all_summaries.append(f"## Thinking Process {self.summary_count}\n\n{collapsed_text}")
            return

        if self.terminal_output:
            step_label = f"📌 Step {step}"
            if self.i18n:
                step_label = f"📌 {self.i18n.t('step_label', step=step)}"
            self.console.print(f"\n{step_label}", style="bold yellow")

        if self.summarize_thinking:
            context_parts = []
            if self.summary_context:
                context_parts.append(
                    f"## Conversation so far\n\n{self.summary_context}"
                )
            if self.all_summaries:
                previous = self.all_summaries[-1]
                if len(previous) > 800:
                    previous = previous[:800] + "…"
                context_parts.append(
                    f"## Previous thinking summary\n\n{previous}"
                )
            summary_context = "\n\n".join(context_parts)
            acc = [""]
            if self.terminal_output:
                with Live(Panel(""), console=self.console, refresh_per_second=30) as live:
                    def on_chunk(text: str):
                        acc[0] += text
                        try:
                            live.update(Panel(Markdown(acc[0])))
                        except Exception:
                            live.update(Panel(Text(acc[0])))
                    summary_md = self.summarizer.summarize_block(
                        block, step,
                        on_chunk=on_chunk,
                        context=summary_context,
                    )
            else:
                def on_chunk(text: str):
                    acc[0] += text
                    self._emit('thinking:summary_chunk', text=text, step=step)
                summary_md = self.summarizer.summarize_block(
                    block, step,
                    on_chunk=on_chunk,
                    context=summary_context,
                )
        else:
            # Raw mode: surface the model's own thinking verbatim and skip the
            # summary model entirely.
            summary_md = block
            if self.terminal_output:
                try:
                    self.console.print(Panel(Markdown(block)))
                except Exception:
                    self.console.print(Panel(Text(block)))
            else:
                self._emit('thinking:summary_chunk', text=block, step=step)

        self.summary_count += 1
        self.all_summaries.append(summary_md)

        if self.full_summary:
            self.full_summary += f"\n\n---\n\n{summary_md}"
        else:
            self.full_summary = summary_md

        self._emit('thinking:block', step=step, block=block, summary=summary_md)

    def _display_all_summaries(self):
        if not self.all_summaries or not self.terminal_output:
            return
        self.console.print(Rule(style="blue"))
