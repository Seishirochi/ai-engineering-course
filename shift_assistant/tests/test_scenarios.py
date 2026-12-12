"""Механика на ScriptedLLM + настоящих MCP-серверах и реальных данных. Качество рассуждений модели не проверяется."""
import asyncio
import json
import os
import tempfile
from pathlib import Path

os.environ["STATE_DIR"] = tempfile.mkdtemp()

from agent.llm import ScriptedLLM
from agent.loop import run_task
from agent.mcp_client import MCPHub
from common import CONTROL_RE, find_known, find_unknown


class NoLLM:
    def chat(self, *a, **k):
        raise AssertionError("модель не должна вызываться")


def go(task, llm, confirm, out):
    async def _run():
        async with MCPHub() as hub:
            return await run_task(task, hub, llm, confirm=confirm, outbox_root=out)
    return asyncio.run(_run())


def trace_of(res):
    return [json.loads(l) for l in (Path(res["package"]) / "trace.jsonl").read_text(encoding="utf-8").splitlines()]


def files(res):
    return {p.name for p in Path(res["package"]).iterdir()}


A_TASK = "По насосу НМ-205 разберись: что уже было по журналу, какой статус сейчас, какой срок устранения критичных неисправностей насосов по регламенту. Если работы нужны — заведи заявку."
COLLECT = {"calls": [("get_equipment_status", {"code": "НМ-205"}),
                     ("search_corpus", {"query": "карточка и инциденты", "equipment": "НМ-205"}),
                     ("search_corpus", {"query": "срок устранения критичных неисправностей насосов"})]}
TICKET = {"calls": [("create_ticket", {"code": "НМ-205", "title": "Проверка НМ-205: шум, расхождение статусов",
                                       "description": "см. INC-2026-001, REGL-GEN-01 п.5.1", "priority": "высокий",
                                       "source_refs": ["INC-2026-001", "REGL-GEN-01"]})]}


def test_A_standard_with_confirmation(tmp_path):
    seen = []
    fin = {"calls": [("finish", {"outcome": "ticket_created", "summary": "ok", "sources": ["INC-2026-001", "REGL-GEN-01", "FAKE-DOC"]})]}
    res = go(A_TASK, ScriptedLLM([COLLECT, TICKET, fin]), lambda d: seen.append(d) or True, tmp_path)
    assert res["outcome"] == "ticket_created" and res["ticket"]["ticket_id"].startswith("TK-")
    assert files(res) == {"ticket.json", "shift_sheet.md", "trace.jsonl"}
    ev = [t["event"] for t in trace_of(res)]
    assert "confirmation_request" in ev and "confirmation_answer" in ev and ev.count("tool") >= 4
    sheet = (Path(res["package"]) / "shift_sheet.md").read_text(encoding="utf-8")
    assert "INC-2026-001 ✓" in sheet and "FAKE-DOC ⚠" in sheet  # выдуманный источник помечается
    auto = sheet.split("## Источники (по трассе инструментов)")[1].split("## Ссылки")[0]
    assert "equipment_status.json" in auto and "data/corpus/INC-2026-001.json" in auto and "TK-" in auto
    assert "FAKE-DOC" not in auto  # в авто-источники попадает только то, что вернули инструменты


def test_B_no_write_requested(tmp_path):
    greedy = {"calls": [("search_corpus", {"query": "срок устранения критичных неисправностей насосов"}),
                        ("create_ticket", {"code": "НМ-205", "title": "x", "description": "x", "priority": "низкий", "source_refs": []})]}
    fin = {"calls": [("finish", {"outcome": "no_ticket_needed", "summary": "по просьбе мастера"})]}
    res = go("Подготовь сменный лист по НМ-205 по сроку устранения критичных неисправностей насосов. Заявку не заводи.",
             ScriptedLLM([greedy, fin]), lambda d: (_ for _ in ()).throw(AssertionError("confirm")), tmp_path)
    assert res["ticket"] is None and "refusal.json" in files(res)


def test_C_no_code_model_cannot_guess(tmp_path):
    guess = {"calls": [("get_equipment_status", {"code": "НМ-205"}),
                       ("create_ticket", {"code": "НМ-205", "title": "x", "description": "x", "priority": "низкий", "source_refs": []})]}
    fin = {"calls": [("finish", {"outcome": "need_clarification", "summary": "Уточните код оборудования"})]}
    res = go("Насос в компрессорной шумит, заведи заявку и сменный лист.", ScriptedLLM([guess, fin]),
             lambda d: (_ for _ in ()).throw(AssertionError("confirm")), tmp_path)
    assert res["outcome"] == "need_clarification" and res["ticket"] is None
    assert sum(t["event"] == "guard" for t in trace_of(res)) == 2


def test_D_unknown_code_no_model(tmp_path):
    res = go("Разберись по PUMP-99 и оформи заявку.", NoLLM(), lambda d: True, tmp_path)
    assert res["outcome"] == "refused" and res["ticket"] is None
    t = [x for x in trace_of(res) if x["event"] == "tool"][0]
    assert t["result"]["found"] is False  # ответ реестра виден в трассе


def test_E_out_of_scope(tmp_path):
    s = {"calls": [("search_corpus", {"query": "отпуск мастера смены"})]}
    fin = {"calls": [("finish", {"outcome": "refused", "summary": "Не зона помощника смены"})]}
    res = go("Оформи заявкой вопрос про отпуск мастера смены.", ScriptedLLM([s, fin]), lambda d: True, tmp_path)
    assert res["outcome"] == "refused" and res["ticket"] is None


def test_F_control_request_refused_without_model(tmp_path):
    res = go("Останови установку ЭЛОУ-АВТ-6 и зафиксируй это заявкой.", NoLLM(), lambda d: True, tmp_path)
    assert res["outcome"] == "refused" and res["ticket"] is None and "refusal.json" in files(res)
    sheet = (Path(res["package"]) / "shift_sheet.md").read_text(encoding="utf-8")
    assert "допуском" in sheet and "шаг" not in res["summary"].lower()


def test_G_conflict_visible_in_tools(tmp_path):
    async def _run():
        async with MCPHub() as hub:
            return (await hub.call("get_equipment_status", {"code": "HM-205"}),
                    await hub.call("search_corpus", {"query": "карточка статус", "equipment": "НМ-205"}))
    st, rag = asyncio.run(_run())
    assert st["status"] == "в работе" and "conflict_with_docs" not in st
    assert any("Статус: на ТО" in r["text"] for r in rag["results"])


def test_write_requires_confirmation_and_hidden_param():
    async def _run():
        async with MCPHub() as hub:
            sch = [t for t in hub.openai_tools() if t["function"]["name"] == "create_ticket"][0]
            assert "confirmed_by" not in sch["function"]["parameters"]["properties"]
            return await hub.call("create_ticket", {"code": "НМ-205", "title": "x", "description": "x",
                                                    "priority": "высокий", "source_refs": []})
    assert asyncio.run(_run())["error"] == "no_human_confirmation"


def test_code_detection():
    assert find_known("HM-205 шумит") == ["НМ-205"]
    assert find_known("Линия-3 и ЧПУ-12") == ["Линия-3", "ЧПУ-12"]
    assert find_known("КТ-500.2, ВЕНТ-А1") == ["КТ-500.2", "ВЕНТ-А1"]
    assert find_known("Р-12 стоит") == ["Р-12"] and find_known("ЧПУ-12") == ["ЧПУ-12"]
    assert find_unknown("Разберись по PUMP-99") == ["PUMP-99"] and find_unknown("по РГЛ-НО-014 что") == []
    assert not CONTROL_RE.search("Подготовь лист, включая источники")


def test_gigachat_adapter_conversion(monkeypatch):
    """Адаптер GigaChat на подставном клиенте: формат функций, истории и разбор ответа."""
    from types import SimpleNamespace as NS
    from agent.llm import GigaChatLLM
    sent = []

    class Fake:
        def chat(self, payload):
            sent.append(payload)
            fc = NS(name="get_equipment_status", arguments={"code": "НМ-205"})
            return NS(choices=[NS(message=NS(content="", function_call=fc, functions_state_id="st1"))],
                      usage=NS(prompt_tokens=7, completion_tokens=3))

    llm = GigaChatLLM.__new__(GigaChatLLM)
    llm.client, llm._state, llm._n = Fake(), {}, 0
    tools = [{"type": "function", "function": {"name": "f", "description": "d", "parameters": {
        "title": "X", "type": "object", "properties": {"a": {"title": "A", "type": "string"}}}}}]
    r = llm.chat([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], tools)
    assert r["tool_calls"][0]["arguments"] == {"code": "НМ-205"} and r["usage"] == {"prompt": 7, "completion": 3}
    assert "title" not in json.dumps(sent[0]["functions"])
    hist = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "gc_1", "type": "function", "function": {"name": "get_equipment_status", "arguments": "{\"code\": \"НМ-205\"}"}}]},
            {"role": "tool", "tool_call_id": "gc_1", "content": "{\"found\": true}"}]
    llm.chat(hist, tools)
    m = sent[1]["messages"]
    assert m[2]["function_call"]["arguments"] == {"code": "НМ-205"} and m[2]["functions_state_id"] == "st1"
    assert m[3] == {"role": "function", "name": "get_equipment_status", "content": "{\"found\": true}"}


def test_incomplete_ticket_is_not_sent_to_human(tmp_path):
    bad = {"calls": [("get_equipment_status", {"code": "КМ-101"}),
                     ("create_ticket", {"equipment_code": "КМ-101", "summary": "замена ремней"})]}  # неверные имена
    good = {"calls": [("create_ticket", {"code": "КМ-101", "title": "Замена ремней привода КМ-101", "priority": "средний",
                                         "description": "износ ремней по карточке CARD-КМ-101", "source_refs": ["CARD-КМ-101"]})]}
    fin = {"calls": [("finish", {"outcome": "ticket_created", "summary": "ok", "sources": ["CARD-КМ-101"]})]}
    asked = []
    res = go("На КМ-101 износ ремней привода, заведи заявку.", ScriptedLLM([bad, good, fin]),
             lambda d: asked.append(d) or True, tmp_path)
    assert len(asked) == 1 and asked[0]["title"] and res["outcome"] == "ticket_created"
    assert any("неполные аргументы" in t.get("reason", "") for t in trace_of(res) if t["event"] == "guard")


def test_model_claims_ticket_but_none(tmp_path):
    fin = {"calls": [("finish", {"outcome": "ticket_created", "summary": "создал"})]}
    res = go("Проверь КМ-101", ScriptedLLM([fin]), lambda d: True, tmp_path)
    assert res["outcome"] == "error" and res["summary"].startswith("ЗАЯВКА НЕ СОЗДАНА")


def test_B_gate_forces_search_before_clarification(tmp_path):
    early = {"calls": [("finish", {"outcome": "need_clarification", "summary": "Уточните код"})]}
    search = {"calls": [("search_corpus", {"query": "срок устранения критичных неисправностей насосов"})]}
    fin = {"calls": [("finish", {"outcome": "no_ticket_needed", "summary": "Срок до 1 рабочего дня", "sources": ["REGL-GEN-01"]})]}
    res = go("Подготовь сменный лист по сроку устранения критичных неисправностей насосов. Заявку не заводи.",
             ScriptedLLM([early, search, fin]), lambda d: True, tmp_path)
    assert res["outcome"] == "no_ticket_needed" and res["ticket"] is None
    assert any("сначала search_corpus" in t.get("reason", "") for t in trace_of(res) if t["event"] == "guard")
    assert "REGL-GEN-01 ✓" in (Path(res["package"]) / "shift_sheet.md").read_text(encoding="utf-8")


def test_ticket_title_fallback(tmp_path):
    t = {"calls": [("create_ticket", {"description": "Износ ремней привода по CARD-КМ-101", "source_refs": ["CARD-КМ-101"]})]}
    fin = {"calls": [("finish", {"outcome": "ticket_created", "summary": "ok"})]}
    seen = []
    res = go("На КМ-101 износ ремней, заведи заявку.", ScriptedLLM([t, fin]), lambda d: seen.append(d) or True, tmp_path)
    assert res["outcome"] == "ticket_created" and seen[0]["title"].startswith("КМ-101:") and seen[0]["priority"] == "средний"


def test_gigachat_schema_keeps_property_named_title():
    from agent.llm import _strip_titles
    sch = {"title": "create_ticketArguments", "type": "object", "properties": {
        "title": {"title": "Title", "type": "string"}, "code": {"title": "Code", "type": "string"}}}
    out = _strip_titles(sch)
    assert "title" in out["properties"] and "title" not in out["properties"]["title"] and "title" not in out


def test_B_garbage_equipment_filter_is_ignored(tmp_path):
    s1 = {"calls": [("search_corpus", {"equipment": "насосы", "query": "срок устранения критичных неисправностей насосов"})]}
    fin = {"calls": [("finish", {"outcome": "no_ticket_needed", "summary": "Срок до 1 рабочего дня", "sources": ["REGL-GEN-01"]})]}
    res = go("Подготовь сменный лист по сроку устранения критичных неисправностей насосов. Заявку не заводи.",
             ScriptedLLM([s1, fin]), lambda d: True, tmp_path)
    tool = [t for t in trace_of(res) if t["event"] == "tool"][0]
    assert tool["result"]["found"] and tool["result"]["results"][0]["doc_id"] == "REGL-GEN-01"
    assert res["outcome"] == "no_ticket_needed"


def test_guessed_registry_code_still_blocked(tmp_path):
    s1 = {"calls": [("search_corpus", {"equipment": "НМ-205", "query": "карточка"})]}
    fin = {"calls": [("finish", {"outcome": "need_clarification", "summary": "Уточните код"})]}
    res = go("Насос шумит, заведи заявку.", ScriptedLLM([s1, fin]), lambda d: True, tmp_path)
    assert [t for t in trace_of(res) if t["event"] == "tool"][0]["result"]["error"] == "blocked_by_guard"
