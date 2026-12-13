from src.plugin import Plugin, PluginContext
from src.i18n import get_i18n

from src.logger import get_logger

log = get_logger("sub_agents")


class SubAgentsPlugin(Plugin):
    name = "sub_agents"
    description = "Sub-agents system - create child agents with custom prompts and WebUI dashboard"

    def on_load(self, ctx: PluginContext):
        ctx.add_cli_argument(
            '--sub-agents-port', type=int, default=8081,
            help='Sub-agents WebUI port (default: 8081)',
        )
        ctx.add_cli_argument(
            '--sub-agents-host', type=str, default='0.0.0.0',
            help='Sub-agents WebUI host (default: 0.0.0.0)',
        )
        ctx.add_cli_argument(
            '--no-sub-agents-web', action='store_true',
            help='Disable sub-agents WebUI dashboard',
        )

        def on_startup(**kwargs):
            from dataclasses import replace
            from src.models import MainModelClient
            from src.tools import ToolDef
            from .manager import SubAgentManager
            from .server import start_server

            args = kwargs.get('args')
            tool_registry = kwargs['tool_registry']

            # Extra models a sub-agent may be created with. The vision model is
            # flagged as vision-capable so the sub-agent attaches images to its
            # own conversation instead of only transcribing them.
            model_configs = {"main": ctx.app_config.main_model}
            vision_cfg = getattr(ctx.app_config, 'vision_model', None)
            if vision_cfg is not None:
                vision_cfg = replace(vision_cfg, supports_vision=True)
                model_configs["vision"] = vision_cfg

            manager = SubAgentManager(
                main_client=MainModelClient(ctx.app_config.main_model),
                tool_registry=tool_registry,
                model_configs=model_configs,
            )

            ctx.plugin_manager._sub_agent_manager = manager

            tool_registry.register(ToolDef(
                name="create_sub_agent",
                description=(
                    "Create a child AI agent with its own system prompt, identity, and full tool access. "
                    "Use this to delegate complex, multi-step, or specialized tasks so you stay focused on the high-level goal. "
                    "The sub-agent can use ALL available tools (files, shell, web search, code execution, etc.) "
                    "and maintains its own conversation history across multiple calls. "
                    "Pick a `model`: 'main' (default) uses the primary model; 'vision' uses the configured "
                    "vision model, which can actually SEE local images — create a vision sub-agent when you need "
                    "to inspect images, photos, screenshots, or frames extracted from a video and your own model "
                    "cannot see them directly. "
                    "Suitable use cases: (1) research a topic in depth while you continue other work, "
                    "(2) let a sub-agent specialize in a specific role (e.g. 'you are a sysadmin'), "
                    "(3) decompose a large problem into parallel sub-tasks handled by different sub-agents, "
                    "(4) let a vision model analyze images on your behalf. "
                    "Returns JSON with agent_id (string), name (string) and model (string). Save the agent_id to call this agent later."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "A descriptive name for the sub-agent (e.g. 'research-assistant', 'sys-admin')",
                        },
                        "system": {
                            "type": "string",
                            "description": "System prompt defining the sub-agent's role, expertise, behavior, constraints, and output format",
                        },
                        "model": {
                            "type": "string",
                            "enum": manager.available_models(),
                            "description": (
                                "Model to run this sub-agent. 'main' (default) = primary model; "
                                "'vision' = configured vision model, which can directly view local "
                                "images (best for analyzing images / video frames)."
                            ),
                        },
                    },
                    "required": ["name", "system"],
                },
                handler=lambda name, system, model=None: manager.create_agent(name, system, model),
            ))

            tool_registry.register(ToolDef(
                name="call_sub_agent",
                description=(
                    "Send a task to a previously created sub-agent and receive its response. "
                    "The sub-agent will think independently, use all available tools as needed, "
                    "and return a comprehensive answer. The sub-agent remembers previous conversations, "
                    "so you can have multi-turn interactions (e.g. ask for a plan first, then ask for implementation). "
                    "If the sub-agent uses the 'vision' model, include the local image path(s) in the task — it can see them. "
                    "Returns JSON with a 'response' field containing the sub-agent's full answer (markdown string). "
                    "Note: the response may include tool execution results, code output, and reasoning already baked in."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "agent_id": {
                            "type": "string",
                            "description": "ID of the sub-agent (returned by create_sub_agent)",
                        },
                        "task": {
                            "type": "string",
                            "description": "The task, question, or instruction to send to the sub-agent",
                        },
                    },
                    "required": ["agent_id", "task"],
                },
                handler=lambda agent_id, task: manager.call_agent(agent_id, task),
            ))

            if not getattr(args, 'no_sub_agents_web', False):
                host = getattr(args, 'sub_agents_host', '0.0.0.0')
                port = getattr(args, 'sub_agents_port', 8081)

                # Get plugin-specific i18n
                i18n = kwargs.get('i18n', ctx.i18n)
                sub_i18n = get_i18n(
                    language=i18n.language if i18n else "en",
                    plugin_name="sub_agents",
                )

                import threading
                thread = threading.Thread(
                    target=start_server,
                    args=(manager,),
                    kwargs={'host': host, 'port': port, 'i18n': sub_i18n},
                    daemon=True,
                )
                thread.start()

        ctx.hook_manager.on('app:startup', on_startup)
        log.info(f"Sub-agents plugin loaded")
