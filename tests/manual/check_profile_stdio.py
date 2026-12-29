"""Run only against an isolated console with a local qa-accept test form."""
import argparse
import asyncio
import json
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--console-url", default="http://127.0.0.1:8100")
    parser.add_argument("--key", default="STDIO-QA-1")
    args = parser.parse_args()
    params = StdioServerParameters(command=sys.executable, args=[
        "-m", "packages.openjiuwen_legacy_mcp.mcp_server", "--transport", "stdio",
        "--console-url", args.console_url,
    ])
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            names = {x.name for x in (await client.list_tools()).tools}
            name = "qa_accept.submit_entry"
            assert name in names and "erp.create_voucher" in names, names
            for _ in range(2):
                result = await client.call_tool(name, {"idempotency_key": args.key, "product": "温度计"})
                assert not result.isError, result.content
                data = json.loads(result.content[0].text)
                assert data["status"] == "POSTED", data["status"]
                print(data["run_id"], data["status"])


if __name__ == "__main__":
    asyncio.run(main())
