# Upstream PR Draft for `openJiuwen-ai/agent-core#3358`

- **Target Repository**: `https://github.com/openJiuwen-ai/agent-core` (GitCode mirror: `https://gitcode.com/openJiuwen/agent-core`)
- **Linked Issue**: `https://github.com/openJiuwen-ai/agent-core/issues/3358`
- **Proposed PR Title**: `fix(logging): route default console logging stream to sys.stderr to keep MCP stdio JSON-RPC frames clean`
- **Patch File**: `docs/upstream_prs/agent-core-3358/fix_mcp_stdio_stdout_pollution.patch`
- **Test File**: `docs/upstream_prs/agent-core-3358/test_logging_mcp_stdio_safety.py`

---

## Root Cause

When any MCP Server (such as `mcp.server.fastmcp`) or CLI pipeline imports `openjiuwen`, the default logger configuration binds its console sink to `sys.stdout` in two places verified in `openjiuwen==0.1.21`:
1. `openjiuwen/core/common/logging/default/default_impl.py:L350`: `stream_handler = logging.StreamHandler(stream=sys.stdout)`
2. `openjiuwen/core/common/logging/loguru/constant.py:L15`: `"target": "stdout"`

Under the Model Context Protocol (`stdio` transport), `stdout` is strictly reserved for newline-delimited JSON-RPC 2.0 messages; diagnostic logs written to `stdout` immediately fail JSON decoding on clients (`Claude Desktop`, `Cursor`, `mcp.client.stdio`).

## Minimal Fix

Switch only the unsafe **default** console targets from `stdout` to `stderr`:
- `openjiuwen/core/common/logging/default/default_impl.py:L350`: `sys.stdout` -> `sys.stderr`
- `openjiuwen/core/common/logging/loguru/constant.py:L15`: `"stdout"` -> `"stderr"`

No other logging formats, rotation policies, filters, or public APIs are modified.

## Backward Compatibility

100% backward compatible for standard terminal runs (both streams appear in terminals) and callers that explicitly configure a custom `"target": "stdout"` sink. Callers running over `stdio` JSON-RPC now work out of the box without FD redirection workarounds.

## Test Output

```text
pytest docs/upstream_prs/agent-core-3358/test_logging_mcp_stdio_safety.py -v
2 passed
```
