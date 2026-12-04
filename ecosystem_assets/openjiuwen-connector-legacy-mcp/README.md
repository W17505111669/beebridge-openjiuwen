# openjiuwen-connector-legacy-mcp

Declarative **Legacy Web UI -> Idempotent FastMCP Virtualizer Connector** for openJiuwen Agentic Hub.

Convert any API-less web portal (CRM, HR, Expense, ERP) into a strongly idempotent MCP Tool using a small JSON Profile — zero custom backend APIs required.

## Installation

```bash
pip install -e ./ecosystem_assets/openjiuwen-connector-legacy-mcp
```

## Core Capabilities

- **Declarative `LegacySystemProfile`**: Maps form selectors, submission endpoints, table columns, and multi-alias field bindings into a validated Pydantic schema.
- **FastMCP Tool Schema Generator**: Automatically produces standard MCP `inputSchema`, compensation tool linkage, and exports an official `FastMCP` (`stdio` / `streamable-http`) server.
- **Strong Idempotency Replay Cache**: Deduplicates repeated agent submissions per `(tool_name, idempotency_key)`.
- **Zero-Plaintext Credential Vault Hook**: Issues opaque `SecretHandle` tokens and scrubs any accidental plaintext secrets from tool outputs.

## Input / Output Schema

```json
{
  "tool_name": "generic_crm_ticket.submit_entry",
  "inputSchema": {
    "type": "object",
    "required": ["idempotency_key", "entity_name", "amount"],
    "properties": {
      "idempotency_key": { "type": "string" },
      "entity_name": { "type": "string" },
      "amount": { "type": "number" },
      "reference_code": { "type": "string" }
    }
  }
}
```

## Quickstart & Tests

```bash
python ecosystem_assets/openjiuwen-connector-legacy-mcp/examples/quickstart_mcp_client.py
pytest ecosystem_assets/openjiuwen-connector-legacy-mcp/tests -v
```
