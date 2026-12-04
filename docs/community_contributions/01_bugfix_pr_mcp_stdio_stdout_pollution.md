# Bugfix PR Proposal: Default Logging Stream Targets `sys.stdout` Instead of `sys.stderr`, Breaking MCP `stdio` JSON-RPC Transport

- **Target Repository**: `https://github.com/openJiuwen-ai/agent-core`（GitCode 镜像：`https://gitcode.com/openJiuwen/agent-core`）
- **PR Title**: `fix(logging): route default console handlers to sys.stderr to keep stdout clean for MCP stdio JSON-RPC`
- **Severity**: High (breaks every `mcp.server.fastmcp` / JSON-RPC `stdio` server that imports `openjiuwen`)
- **Status**: Verified on `openjiuwen==0.1.21` (reproducible since `>=0.1.5` in `.venv/Lib/site-packages/openjiuwen`)

---

## 1. Root Cause Analysis

When any MCP server or CLI pipe tool imports `openjiuwen`, the logging subsystem configures its default console sink to write directly to **`sys.stdout`** instead of **`sys.stderr`**:

1. `openjiuwen/core/common/logging/default/default_impl.py:L350`:
   ```python
   stream_handler = logging.StreamHandler(stream=sys.stdout)
   ```
2. `openjiuwen/core/common/logging/loguru/constant.py:L15`:
   ```python
   "target": "stdout",
   ```

Per the Model Context Protocol (`stdio` transport) specification, **100% of `stdout` bytes MUST be valid newline-delimited JSON-RPC 2.0 frames**; diagnostic logs MUST go to `stderr`. Because `openjiuwen` emits banner/init/agent logs to `stdout`, MCP clients (`Claude Desktop`, `Cursor`, `Antigravity`, `mcp.client.stdio`) immediately fail with `JSONDecodeError` during `initialize`.

---

## 2. Minimal 10-Line Reproduction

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
    json.loads(line)  # Raises json.JSONDecodeError because openjiuwen polluted stdout!
```

---

## 3. Proposed Patch (Unified Diff)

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

*(Backward-compatibility note: callers explicitly passing `target="stdout"` in custom logging config retain full behavior; only the unsafe library default switches to `stderr`.)*

---

## 4. Regression Test Included in PR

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

## 5. Downstream Workaround Verified in BeeBridge 4.0

Until merged upstream, `packages/openjiuwen_legacy_mcp/mcp_server.py` enforces an OS-level `stdout -> stderr` FD shield in `--transport stdio` mode while preserving clean JSON-RPC frame output over FD 1. Submitting this upstream removes the need for every MCP plugin author to patch FD 1 manually.
