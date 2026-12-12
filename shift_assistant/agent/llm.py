"""LLM-адаптеры. Единый интерфейс: chat(messages, tools) -> {"content", "tool_calls":[{id,name,arguments}]}.
OpenAICompatLLM - любой OpenAI-совместимый API. ScriptedLLM - детерминированная заглушка для тестов."""
import json
import os


def make_llm():
    """LLM_PROVIDER=gigachat (по умолчанию) | openai."""
    return OpenAICompatLLM() if os.getenv("LLM_PROVIDER", "gigachat").lower() == "openai" else GigaChatLLM()


def _strip_titles(schema):
    """GigaChat не нужны служебные 'title' из JSON Schema (их добавляет MCP/pydantic)."""
    if isinstance(schema, dict):
        # служебный "title" - это строка; свойство с именем title - это объект схемы, его оставляем
        return {k: _strip_titles(v) for k, v in schema.items() if not (k == "title" and isinstance(v, str))}
    if isinstance(schema, list):
        return [_strip_titles(x) for x in schema]
    return schema


class GigaChatLLM:
    """GigaChat через официальный SDK (pip install gigachat). Вызов функций: functions / function_call.
    GigaChat отдаёт не более одного вызова функции за ответ, поэтому цикл просто делает больше шагов."""

    def __init__(self):
        from gigachat import GigaChat
        key = os.getenv("GIGACHAT_CREDENTIALS") or os.getenv("LLM_API_KEY")
        if not key:
            raise RuntimeError("Не задан ключ: LLM_API_KEY (или GIGACHAT_CREDENTIALS) в .env")
        self.client = GigaChat(
            credentials=key,
            scope=os.getenv("GIGACHAT_SCOPE", "GIGACHAT_API_PERS"),
            model=os.getenv("GIGACHAT_MODEL", "GigaChat-2-Pro"),
            verify_ssl_certs=os.getenv("GIGACHAT_VERIFY_SSL", "false").lower() == "true",
            timeout=120)
        self._state = {}  # id вызова -> functions_state_id (GigaChat просит возвращать его в истории)
        self._n = 0

    @staticmethod
    def _functions(tools):
        return [{"name": t["function"]["name"], "description": t["function"].get("description", ""),
                 "parameters": _strip_titles(t["function"]["parameters"])} for t in tools]

    def _messages(self, messages):
        names, out = {}, []
        for m in messages:
            if m["role"] == "assistant" and m.get("tool_calls"):
                tc = m["tool_calls"][0]  # GigaChat: один вызов за ход
                names[tc["id"]] = tc["function"]["name"]
                msg = {"role": "assistant", "content": m.get("content") or "",
                       "function_call": {"name": tc["function"]["name"],
                                         "arguments": json.loads(tc["function"]["arguments"] or "{}")}}
                if self._state.get(tc["id"]):
                    msg["functions_state_id"] = self._state[tc["id"]]
                out.append(msg)
            elif m["role"] == "tool":
                out.append({"role": "function", "name": names.get(m["tool_call_id"], "tool"),
                            "content": m["content"]})
            else:
                out.append({"role": m["role"], "content": m.get("content") or ""})
        return out

    def chat(self, messages, tools):
        resp = self.client.chat({"messages": self._messages(messages), "functions": self._functions(tools),
                                 "function_call": "auto", "temperature": 0.1})
        msg = resp.choices[0].message
        calls = []
        if msg.function_call:
            self._n += 1
            args = msg.function_call.arguments
            args = json.loads(args) if isinstance(args, str) else (args or {})
            cid = f"gc_{self._n}"
            calls.append({"id": cid, "name": msg.function_call.name, "arguments": args})
            self._state[cid] = msg.functions_state_id
        u = resp.usage
        return {"usage": {"prompt": getattr(u, "prompt_tokens", 0) or 0,
                          "completion": getattr(u, "completion_tokens", 0) or 0},
                "content": msg.content or None, "tool_calls": calls}


class OpenAICompatLLM:
    def __init__(self):
        from openai import OpenAI
        key = os.getenv("LLM_API_KEY")
        if not key:
            raise RuntimeError("Не задан LLM_API_KEY (см. .env.example)")
        self.client = OpenAI(api_key=key, base_url=os.getenv("LLM_BASE_URL") or None)
        self.model = os.getenv("LLM_MODEL", "gpt-4o-mini")

    def chat(self, messages, tools):
        r = self.client.chat.completions.create(
            model=self.model, messages=messages, tools=tools, temperature=0)
        m = r.choices[0].message
        u = r.usage
        return {"usage": {"prompt": u.prompt_tokens if u else 0, "completion": u.completion_tokens if u else 0},
                "content": m.content,
                "tool_calls": [{"id": tc.id, "name": tc.function.name,
                                "arguments": json.loads(tc.function.arguments or "{}")}
                               for tc in (m.tool_calls or [])]}


class ScriptedLLM:
    """Отдаёт заранее заданные ответы по очереди. Только для тестов механики."""
    def __init__(self, script):
        self.script, self.i = script, 0

    def chat(self, messages, tools):
        step = self.script[min(self.i, len(self.script) - 1)]
        self.i += 1
        calls = [{"id": f"call_{self.i}_{j}", "name": n, "arguments": a}
                 for j, (n, a) in enumerate(step.get("calls", []))]
        return {"usage": {"prompt": 0, "completion": 0}, "content": step.get("content"), "tool_calls": calls}
