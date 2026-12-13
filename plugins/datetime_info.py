from src.plugin import Plugin, PluginContext, ContextInjection
from src.tools import ToolDef
from datetime import datetime
import json

from src.logger import get_logger

log = get_logger("datetime_info")

def _get_current_time() -> str:
    """Returns the current date and time as a string."""
    now = datetime.now()
    t = now.time()
    d = now.date()
    tz = now.astimezone().tzinfo
    json_data = {
        "current_time": str(t),
        "current_date": str(d),
        "timezone": str(tz)
    }
    ret = json.dumps(json_data)
    return ret

def _time_injection(message: str, **_kwargs) -> ContextInjection:
    """Injects the current date and time into the context.

    This is the *only* place the wall clock reaches the model: the system
    prompt stays byte-identical across turns so provider-side prefix caching
    (DeepSeek / OpenAI) can hit, and the date rides on the user message
    instead.
    """
    now = datetime.now()
    t = now.time()
    d = now.date()
    tz = now.astimezone().tzinfo
    content = (
        f"Current date: {d} ({now.strftime('%A')})\n"
        f"Current time: {t}\n"
        f"Timezone: {tz}\n"
    )
    time_injection = ContextInjection(
        tag= "time_info",
        content=content,
        position="before"
    )
    return time_injection

class Time(Plugin):
    name = "Time"
    description = "Provides the current date and time."

    def on_load(self, ctx: PluginContext):
        ctx.tool_registry.register(
            ToolDef(
                name="get_current_time",
                description="Returns the current date and time.",
                parameters={"type": "object", "properties": {}},
                handler=_get_current_time
            )
        )

        ctx.hook_manager.on("message:context_injections", _time_injection)

    def on_unload(self, ctx: PluginContext):
        ctx.hook_manager.off("message:context_injections", _time_injection)
        log.info(f"Unloaded plugin: {self.name}")
