"""Step 9 示例：任意 openJiuwen 开发者 3 行代码接入 LegacyMCPSelfHealingRail 调用无接口老系统。"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from packages.openjiuwen_legacy_mcp.mcp_server import LegacyMCPServer, LegacyMCPSelfHealingRail
from packages.openjiuwen_legacy_mcp.schemas import VirtualMCPToolSpec


async def main() -> None:
    server = LegacyMCPServer()
    server.register_tool(
        VirtualMCPToolSpec(
            tool_name="erp.create_voucher",
            description="在无接口老 ERP 中创建记账凭证（0 Token 热路径 + 改版孪生自愈）",
            skill_id="erp-voucher-entry",
            input_schema={"type": "object", "required": ["idempotency_key", "amount"]},
            saga_compensate_tool="erp.void_voucher",
        ),
        lambda args: asyncio.sleep(0, result={"status": "POSTED", "idempotency_key": args["idempotency_key"], "token_used": 0}),
    )
    rail = LegacyMCPSelfHealingRail(server)
    res = await rail.invoke("erp.create_voucher", {"idempotency_key": "VCH-DEMO-001", "amount": 12000.0})
    print("MCP RAIL CALL RESULT:", res)


if __name__ == "__main__":
    asyncio.run(main())
