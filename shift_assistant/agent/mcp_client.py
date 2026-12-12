"""Подключение к MCP-серверам (отдельные процессы, stdio) и вызов их инструментов."""
import json
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent
SERVERS = {"records": ROOT / "servers" / "records_server.py",
           "corpus": ROOT / "servers" / "corpus_server.py"}
# параметры, которые заполняет ТОЛЬКО код агента, модель их не видит и не может подделать
HIDDEN_PARAMS = {"confirmed_by"}


class MCPHub:
    async def __aenter__(self):
        self.stack = AsyncExitStack()
        self.tool_session, self.tools = {}, []
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        for name, script in SERVERS.items():
            params = StdioServerParameters(command=sys.executable, args=[str(script)], env=env)
            r, w = await self.stack.enter_async_context(stdio_client(params))
            session = await self.stack.enter_async_context(ClientSession(r, w))
            await session.initialize()
            for t in (await session.list_tools()).tools:
                self.tool_session[t.name] = session
                self.tools.append(t)
        return self

    async def __aexit__(self, *exc):
        await self.stack.aclose()

    def openai_tools(self) -> list[dict]:
        out = []
        for t in self.tools:
            schema = json.loads(json.dumps(t.inputSchema))
            for p in HIDDEN_PARAMS:
                schema.get("properties", {}).pop(p, None)
            schema["required"] = [r for r in schema.get("required", []) if r not in HIDDEN_PARAMS]
            out.append({"type": "function", "function": {
                "name": t.name, "description": t.description or "", "parameters": schema}})
        return out

    async def call(self, name: str, args: dict) -> dict:
        if name not in self.tool_session:
            return {"error": f"unknown_tool:{name}"}
        res = await self.tool_session[name].call_tool(name, args)
        text = "".join(c.text for c in res.content if getattr(c, "text", None))
        if res.isError:
            return {"error": text}
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {"text": text}
