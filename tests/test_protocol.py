import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from deepseek_agents.doctor import TOOLS, handshake


async def test_stdio(root):
    result = await handshake(root)
    assert result["server"] == "deepseek_agents" and set(result["tools"]) == TOOLS
    params = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-m", "deepseek_agents.server"],
        env={"DS_AGENTS_HOME": str(root)},
        cwd="/",
    )
    async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
        await session.initialize()
        for args in [
            {"user_request": "任务是做个简单翻译"},
            {"user_request": "委派 DS", "allowed_paths": ["../oops"]},
            {"user_request": "委派 DS", "project_id": "not-registered"},
        ]:
            request = {"allowed_paths": ["alpha"], "task": "read", "project_id": "demo"} | args
            out = await session.call_tool("spawn_agent", request)
            assert out.isError
        assert (await session.call_tool("list_agents", {})).structuredContent == {"jobs": []}
