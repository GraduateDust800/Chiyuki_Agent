import json
import threading
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from src import interaction
from src.stream import _StreamPump


@dataclass
class _ToolCallAcc:
    id: str = ""
    name: str = ""
    arguments: str = ""


class SubAgent:
    def __init__(self, agent_id: str, name: str, system_prompt: str,
                 main_client, tool_registry, emit_cb, model_name: str = "main"):
        self.agent_id = agent_id
        self.name = name
        self.system_prompt = system_prompt
        self.main_client = main_client
        self.tool_registry = tool_registry
        self.emit = emit_cb
        self.model_name = model_name
        # When true the sub-agent attaches queued images to its own messages,
        # so a vision-capable model can actually see them.
        self.vision_capable = bool(getattr(main_client, "supports_vision", False))
        self.history: List[dict] = []
        self.status = "idle"
        self.current_thinking = ""
        self.current_answer = ""
        # Full tool-call activity for the current turn, accumulated across every
        # model round so the dashboard can show the whole chain instead of only
        # the latest tool call.
        self.current_tool_calls: List[dict] = []
        self._lock = threading.Lock()

    def process(self, task: str) -> str:
        with self._lock:
            self.status = "thinking"
            self.current_thinking = ""
            self.current_answer = ""
            self.current_tool_calls = []

        self.emit('agent:updated', {
            'agent_id': self.agent_id, 'status': 'thinking',
            'name': self.name,
        })

        history_copy = list(self.history)
        messages = [
            {"role": "system", "content": self.system_prompt}
        ] + history_copy + [
            {"role": "user", "content": task}
        ]

        try:
            with interaction.subagent_image_context(self.vision_capable) as image_bucket:
                final_answer = self._process_loop(messages, image_bucket)
        except Exception as e:
            self.status = "error"
            self.emit('agent:updated', {
                'agent_id': self.agent_id, 'status': 'error',
                'name': self.name, 'error': str(e),
            })
            return json.dumps({"error": str(e)}, ensure_ascii=False)

        with self._lock:
            self.history.append({"role": "user", "content": task})
            self.history.append({"role": "assistant", "content": final_answer})
            self.status = "idle"

        self.emit('agent:updated', {
            'agent_id': self.agent_id, 'status': 'idle',
            'name': self.name, 'history': list(self.history),
        })

        return final_answer

    def _process_loop(self, messages: List[dict], image_bucket: List[str]) -> str:
        pending_tool_results = []

        while True:
            messages.extend(pending_tool_results)
            pending_tool_results = []

            # Images a tool (e.g. view_image) queued during the previous tool
            # round: attach them to this sub-agent's own conversation when its
            # model can actually see them.
            if self.vision_capable and image_bucket:
                attachment: List[dict] = [
                    {"type": "text", "text": "[图片附件] 以下图片由工具提供，请查看："}
                ]
                for ref in image_bucket:
                    attachment.append(
                        {"type": "image_url", "image_url": {"url": ref}}
                    )
                messages.append({"role": "user", "content": attachment})
                image_bucket.clear()

            # Sub-agents have their own system prompt and no tool index, so
            # on-demand disclosure would hide tools they cannot discover.
            # Give them the complete available set (minus the meta search tool).
            tools = self.tool_registry.list_all_definitions(include_meta=False)
            stream = self.main_client.stream_chat(messages=messages, tools=tools)

            result = self._process_raw_stream(stream)

            if not result["tool_calls"]:
                return result["final_answer"]

            assistant_msg = {"role": "assistant", "content": result["final_answer"] or None}
            # DeepSeek's thinking mode rejects the next request with HTTP 400
            # unless the assistant message carrying tool_calls echoes the
            # reasoning that produced them.
            if result.get("full_thinking"):
                assistant_msg["reasoning_content"] = result["full_thinking"]
            assistant_msg["tool_calls"] = [
                {
                    "id": tc["id"],
                    "type": "function",
                    "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"], ensure_ascii=False)},
                }
                for tc in result["tool_calls"]
            ]
            messages.append(assistant_msg)

            for tc in result["tool_calls"]:
                # Track the call server-side too: the per-round frontend reset
                # used to wipe it, so keeping the full list here lets the panel
                # (and a mid-run refresh) show every call in the chain.
                entry = {
                    'name': tc['name'],
                    'arguments': tc['arguments'],
                    'status': 'running',
                    'output': None,
                }
                with self._lock:
                    self.current_tool_calls.append(entry)

                self.emit('agent:tool:exec', {
                    'agent_id': self.agent_id, 'name': tc['name'],
                    'arguments': tc['arguments'],
                })

                output = self.tool_registry.execute(
                    tc["name"], tc["arguments"], call_id=tc.get("id", ""))

                entry['status'] = 'done'
                entry['output'] = output

                pending_tool_results.append({
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": output,
                })

                self.emit('agent:tool:result', {
                    'agent_id': self.agent_id, 'name': tc['name'],
                    'arguments': tc['arguments'],
                    'output': output,
                })

    def _process_raw_stream(self, stream) -> dict:
        final_answer = ""
        full_thinking = ""
        done_reasoning = False
        tool_calls_acc: Dict[int, _ToolCallAcc] = {}
        thinking_emitted = False

        # Same rationale as StreamProcessor: keep reading the upstream socket
        # on a background thread so per-chunk UI emits never stall the stream.
        pump = _StreamPump(stream)
        try:
            for chunk in pump:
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
                        # SiliconFlow-hosted Qwen instruct models resend the
                        # tool_call with ``"id": null`` / ``"name": ""`` in later
                        # chunks; only overwrite when the value is non-empty, or
                        # the call is lost and ``compiled`` comes back empty.
                        if tc.get("id"):
                            acc.id = tc["id"]
                        func = tc.get("function")
                        if func:
                            if func.get("name"):
                                acc.name = func["name"]
                            if func.get("arguments"):
                                acc.arguments += func["arguments"]

                reasoning = delta.get("reasoning_content")
                if reasoning:
                    if not thinking_emitted:
                        self.emit('agent:thinking:start', {'agent_id': self.agent_id})
                        thinking_emitted = True
                    full_thinking += reasoning
                    self.current_thinking += reasoning
                    self.emit('agent:thinking:chunk', {
                        'agent_id': self.agent_id, 'text': reasoning,
                    })

                content = delta.get("content")
                if content:
                    if not done_reasoning:
                        done_reasoning = True
                        self.emit('agent:thinking:end', {'agent_id': self.agent_id})
                        self.emit('agent:answer:start', {'agent_id': self.agent_id})
                    final_answer += content
                    self.current_answer += content
                    self.emit('agent:answer:chunk', {
                        'agent_id': self.agent_id, 'text': content,
                    })
        finally:
            pump.stop()

        if not done_reasoning:
            self.emit('agent:thinking:end', {'agent_id': self.agent_id})

        self.emit('agent:answer:end', {
            'agent_id': self.agent_id, 'final_answer': final_answer,
        })

        compiled = []
        for idx in sorted(tool_calls_acc.keys()):
            acc = tool_calls_acc[idx]
            if acc.name:
                try:
                    args = json.loads(acc.arguments) if acc.arguments else {}
                except json.JSONDecodeError:
                    args = {}
                compiled.append({
                    "id": acc.id, "name": acc.name, "arguments": args,
                })

        return {
            "final_answer": final_answer,
            "full_thinking": full_thinking,
            "tool_calls": compiled,
        }

    def to_dict(self) -> dict:
        return {
            "agent_id": self.agent_id,
            "name": self.name,
            "model": self.model_name,
            "vision_capable": self.vision_capable,
            "system_prompt": self.system_prompt,
            "status": self.status,
            "history_len": len(self.history) // 2 if self.history else 0,
            "current_thinking": self.current_thinking,
            "current_answer": self.current_answer,
            "current_tool_calls": list(self.current_tool_calls),
        }

    def clear_history(self):
        with self._lock:
            self.history = []


class SubAgentManager:
    def __init__(self, main_client, tool_registry, model_configs: Optional[Dict[str, Any]] = None):
        self.main_client = main_client
        self.tool_registry = tool_registry
        # name -> ModelConfig for every non-default model a sub-agent may pick.
        self._model_configs: Dict[str, Any] = dict(model_configs or {})
        self._model_clients: Dict[str, Any] = {}
        self.agents: Dict[str, SubAgent] = {}
        self._event_callback = None
        self._lock = threading.Lock()

    def available_models(self) -> List[str]:
        """Default ``main`` plus every configured extra model name."""
        return ["main"] + [name for name in self._model_configs if name != "main"]

    def _client_for(self, model_name: Optional[str]):
        """Resolve a model name to ``(client, canonical_name)``.

        Unknown or empty names fall back to the primary client so a bad model
        choice never breaks sub-agent creation.
        """
        name = (model_name or "main").strip() or "main"
        if name == "main" or name not in self._model_configs:
            return self.main_client, "main"
        client = self._model_clients.get(name)
        if client is None:
            from src.models import MainModelClient
            client = MainModelClient(self._model_configs[name])
            self._model_clients[name] = client
        return client, name

    def set_event_callback(self, callback):
        self._event_callback = callback

    def _emit(self, event: str, data: dict):
        cb = self._event_callback
        if cb:
            try:
                cb(event, data)
            except Exception:
                pass

    def create_agent(self, name: str, system_prompt: str,
                     model: Optional[str] = None) -> str:
        agent_id = uuid.uuid4().hex[:8]
        client, resolved_model = self._client_for(model)
        agent = SubAgent(
            agent_id=agent_id,
            name=name,
            system_prompt=system_prompt,
            main_client=client,
            tool_registry=self.tool_registry,
            emit_cb=self._emit,
            model_name=resolved_model,
        )
        with self._lock:
            self.agents[agent_id] = agent

        self._emit('agent:created', agent.to_dict())

        return json.dumps({"agent_id": agent_id, "name": name,
                           "model": resolved_model}, ensure_ascii=False)

    def call_agent(self, agent_id: str, task: str) -> str:
        with self._lock:
            agent = self.agents.get(agent_id)

        if not agent:
            return json.dumps({"error": f"Agent '{agent_id}' not found"}, ensure_ascii=False)

        response = agent.process(task)
        return json.dumps({"response": response}, ensure_ascii=False)
