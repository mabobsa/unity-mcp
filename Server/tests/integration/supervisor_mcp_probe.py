"""Real MCP client probe, executed outside pytest's FastMCP stubs."""
import asyncio
import json
import sys

from fastmcp import Client


async def probe(url):
    async with Client(url + "/mcp", timeout=10) as client:
        tools = await client.list_tools()
        names = {tool.name for tool in tools}
        assert {"manage_gameobject", "set_active_instance"} <= names, names
        content = await client.read_resource("mcpforunity://instances")
        data = json.loads(content[0].text)
        assert data["success"] is True
        assert data["instance_count"] == 1
        assert data["instances"][0]["hash"] == "isolated-runtime-probe"
        selected = await client.call_tool("set_active_instance", {
            "instance": "IsolatedRuntimeProbe@isolated-runtime-probe"})
        assert json.loads(selected.content[0].text)["success"] is True


if __name__ == "__main__":
    asyncio.run(probe(sys.argv[1]))
