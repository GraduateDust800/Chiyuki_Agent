from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("Basic_Rules")

# 往system role里注入一些基本规则（避免AI在未经用户同意的情况下执行高风险操作，比如删除文件、修改系统设置等）
from src.plugin import Plugin, PluginContext

class BasicRulesPlugin(Plugin):
    name = "basic_rules"
    description = _i18n_t("Basic_Rules_afb7e1c2d7", "注入基本规则到系统角色")

    def on_load(self, ctx: PluginContext):
        def inject_basic_rules():
            # 定义基本规则
            basic_rules = (
                "## Basic Rules\n"
                "- Prohibit performing high-risk operations, such as deleting files or modifying system settings, without the user's explicit consent.\n"
                "- All operations should follow the principle of least privilege, avoiding unnecessary permission elevation.\n"
                "- When handling sensitive information, ensure the security and privacy of the data.\n"
                "- Any automated operations should have a clear rollback mechanism to prevent unexpected situations.\n"
            )
            return basic_rules
        # 将基本规则注入到系统角色中
        ctx.hook_manager.on("message:system_injections", inject_basic_rules)