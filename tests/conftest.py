"""pytest 全局配置。

测试里有大量"故意失败"的用例：假 HTTP 400/503、`boom`、`nope`、`quota exceeded`、
`retcode=1200: path not found`、tmp_path 建出来的假工作区……它们会正常打出
WARNING / ERROR 日志。

问题在于 ``src.logger`` 是"被 import 就自动挂文件 handler"的（见 logger.py 顶部
注释），而 handler 指向项目根目录的 ``logs/latest.log`` —— 也就是主程序正在写的
那个文件。于是跑一次测试，这些人为制造的报错就会全部混进真实日志里，翻日志的
时候看起来像是线上崩了；如果主程序正在运行，还会往它的日志里追加。

所以在任何 ``src.*`` 被 import 之前先把文件日志关掉。确实需要看测试日志时：

    CHIYUKI_TEST_LOG=1 python -m pytest ...
"""

import os

_TRUTHY = ("1", "true", "yes", "on")

if str(os.environ.get("CHIYUKI_TEST_LOG", "")).strip().lower() not in _TRUTHY:
    # 只关闭文件输出，stderr / caplog 照旧，测试期间依然能看到日志。
    os.environ["CHIYUKI_LOG_FILE"] = "0"

# 陪伴模式的 store 默认写 ``data/plugin_data/waifu_mode/``；测试里直接
# ``WaifuModePlugin()`` 会往里塞假会话（private:123）和假的 next_trigger_at，
# 把线上那条倒计时顶掉。置上这个标记后它们改用临时目录（见 store.default_data_dir）。
os.environ.setdefault("CHIYUKI_TESTING", "1")
