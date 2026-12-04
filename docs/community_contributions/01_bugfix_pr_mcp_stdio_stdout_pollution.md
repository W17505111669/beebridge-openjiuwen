# Bugfix 提案：默认控制台日志写入 `sys.stdout` 导致 MCP `stdio` JSON-RPC 传输帧崩溃

- **目标上游仓库**：`https://github.com/openJiuwen-ai/agent-core`（GitCode 镜像：`https://gitcode.com/openJiuwen/agent-core`）
- **Issue 追踪链接**：`https://github.com/openJiuwen-ai/agent-core/issues/3358`
- **建议标题**：`fix(logging): 将默认控制台日志流由 sys.stdout 改为 sys.stderr，修复 MCP stdio JSON-RPC 传输帧污染`
- **严重等级**：High（所有基于 `mcp.server.fastmcp` 或标准输入输出 JSON-RPC 协议的工具，只要导入 `openjiuwen` 均会在握手阶段直接崩溃）
- **复现验证环境**：已在 `openjiuwen==0.1.21` 实测复现（`>=0.1.5` 起始即存在该默认配置）

---

## 1. 根因定位

在任何 MCP Server 或 CLI 管道工具导入 `openjiuwen` 时，日志子系统默认将控制台输出流绑定到了 **`sys.stdout`**，而不是 **`sys.stderr`**：

1. `openjiuwen/core/common/logging/default/default_impl.py:L350`：
   ```python
   stream_handler = logging.StreamHandler(stream=sys.stdout)
   ```
2. `openjiuwen/core/common/logging/loguru/constant.py:L15`：
   ```python
   "target": "stdout",
   ```

根据 Model Context Protocol（`stdio` 传输层）协议规范：**`stdout` 输出字节流中 100% 必须为合法的按行分隔 JSON-RPC 2.0 报文**，一切诊断日志必须输出到 `stderr`。由于 `openjiuwen` 在初始化与运行期将横幅及日志输出到 `stdout`，所有主流 MCP 客户端（`Claude Desktop`、`Cursor`、`Antigravity`、`mcp.client.stdio`）在 `initialize` 握手阶段均会立即触发 `JSONDecodeError` 并断开连接。

---

## 2. 10 行最小复现脚本

```python
# repro_mcp_stdio_corruption.py
import io, json, sys
from contextlib import redirect_stdout

buf = io.StringIO()
with redirect_stdout(buf):
    from openjiuwen.core.common.logging import logger
    logger.info("agent boot diagnostics")

raw_stdout = buf.getvalue()
for line in raw_stdout.splitlines():
    json.loads(line)  # 抛出 json.JSONDecodeError：openjiuwen 日志已污染 stdout！
```

---

## 3. 修复补丁（Unified Diff）

```diff
--- a/openjiuwen/core/common/logging/default/default_impl.py
+++ b/openjiuwen/core/common/logging/default/default_impl.py
@@ -347,7 +347,7 @@ class DefaultLogger:
         if stream_output:
-            stream_handler = logging.StreamHandler(stream=sys.stdout)
+            stream_handler = logging.StreamHandler(stream=sys.stderr)
             stream_handler.setFormatter(formatter)
             self._logger.addHandler(stream_handler)

--- a/openjiuwen/core/common/logging/loguru/constant.py
+++ b/openjiuwen/core/common/logging/loguru/constant.py
@@ -12,7 +12,7 @@ DEFAULT_LOGGER_CONFIG = {
     "handlers": [
         {
             "sink": "console",
-            "target": "stdout",
+            "target": "stderr",
             "level": "INFO",
         }
     ]
```

*（向后兼容性说明：在自定义日志配置中显式传入 `target="stdout"` 的调用方仍保留原有行为，仅将不安全的默认库配置改写为 `stderr`。）*

---

## 4. 配套回归测试建议

```python
import io
from contextlib import redirect_stderr, redirect_stdout

def test_openjiuwen_logging_does_not_pollute_stdout():
    out_buf, err_buf = io.StringIO(), io.StringIO()
    with redirect_stdout(out_buf), redirect_stderr(err_buf):
        from openjiuwen.core.common.logging import logger
        logger.info("mcp stdio safety check")
    assert out_buf.getvalue() == "", f"Unexpected stdout output: {out_buf.getvalue()!r}"
```

---

## 5. 下游工程验证（BeeBridge 4.0）

在上游合入前，我们在 `packages/openjiuwen_legacy_mcp/mcp_server.py` 的 `--transport stdio` 模式中启用了操作系统级 `stdout -> stderr` 文件描述符屏蔽保护（同时保留 FD 1 上纯净的 JSON-RPC 帧发送）。将该修复合入上游后，所有基于 `openjiuwen` 构建的 MCP 插件与服务端均可免除此类重复封装。

---

## English Summary

`openjiuwen`'s default console logging sinks (`default_impl.py:L350` and `loguru/constant.py:L15`) currently write to `sys.stdout` instead of `sys.stderr`, corrupting newline-delimited JSON-RPC 2.0 frames on `mcp.server.fastmcp` / MCP `stdio` transports. Switching the default target from `stdout` to `stderr` keeps custom configs backward-compatible while unblocking every MCP client integration.
