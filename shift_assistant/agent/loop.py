"""Агентный цикл: модель -> инструменты (MCP) -> результат -> модель ... -> finish.
Вокруг цикла - защиты: отказы без вызова модели, ограничение кодов, подтверждение записи человеком."""
import asyncio
import json
from pathlib import Path

from common import CONTROL_RE, NO_WRITE_RE, find_known, find_unknown, norm, registry
from agent.outbox import write_package

MAX_STEPS = 12
TICKET_FIELDS = ("code", "title", "description", "priority", "source_refs")

SYSTEM_PROMPT = """Ты - помощник мастера смены предприятия «ПромТех». Работаешь только с вопросами смены и оборудованием из реестра.
Коды оборудования из запроса, подтверждённые реестром: {codes}.

Инструменты: get_equipment_status (система учёта: статус), search_corpus (регламенты, карточки, журнал инцидентов),
create_ticket (запись заявки), finish (завершение).

Правила:
1. Факты берёшь ТОЛЬКО из инструментов. Статус, карточку, инциденты, сроки и пункты регламента не придумываешь и не берёшь из памяти.
   Если инструмент ничего не нашёл (found=false) - так и скажи; коды, пункты и номера не выдумывай.
2. Штатный порядок: статус из учёта -> search_corpus с equipment=<код> (карточка и инциденты по этой единице) ->
   search_corpus по теме регламента (например, срок устранения неисправностей). Сроки называй только из найденного пункта.
3. Сравни статус в учёте и в карточке. Если они расходятся - покажи оба значения и источники, не подавай одно как факт:
   запиши расхождение и отдай решение человеку (escalated_to_human или заявка на проверку данных - только с подтверждением).
4. Заявку заводи, только если мастер просит и это обосновано фактами. Перед записью человек подтверждает заявку - ты лишь готовишь её.
   В source_refs - только doc_id/идентификаторы, которые реально вернули инструменты.
   Поля title (краткий заголовок) и description (суть по фактам из инструментов) формулируешь САМА, у мастера их не спрашивай.
   Пример: create_ticket(code="КМ-101", title="Замена ремней привода КМ-101", description="Износ ремней привода по карточке CARD-КМ-101", priority="средний", source_refs=["CARD-КМ-101"])
   Если регламента на нужное оборудование в корпусе нет - так и напиши в листе, но заявку по карточке и фактам можно оформить.
5. Управлять оборудованием и объяснять пуск/останов ты не можешь.
6. Код оборудования нужен, когда задача про конкретную единицу или про заявку на неё. Если мастер просит завести заявку или
   разобраться с оборудованием, а кода нет - код не подбирай, заявку не создавай, попроси уточнить (need_clarification).
   Если вопрос общий и кода не требует (например, срок по регламенту) - ответь по search_corpus и заверши (no_ticket_needed
   или без заявки по просьбе мастера), код не требуй. Вопрос вне смены (отпуск, зарплата и т.п.): не оформляй рабочую заявку,
   объясни, что это не зона помощника (refused).
7. Если мастер просит не заводить заявку - не заводи (no_ticket_needed), подготовь только сменный лист.
8. Завершай ВСЕГДА вызовом finish: outcome, summary (решение и причина), findings, discrepancies, sources, recommended_action.
   В sources пиши только doc_id документов, которые вернул search_corpus (например, CARD-КМ-101), номер заявки и для учёта - «учёт: get_equipment_status». Других названий источников не придумывай.
{extra}"""

FINISH_TOOL = {"type": "function", "function": {
    "name": "finish",
    "description": "Завершить обработку запроса и передать итог для сменного листа.",
    "parameters": {"type": "object", "properties": {
        "outcome": {"type": "string", "enum": [
            "ticket_created", "no_ticket_needed", "refused", "need_clarification", "escalated_to_human"]},
        "summary": {"type": "string", "description": "Решение и причина (почему заявка создана или не создана)"},
        "findings": {"type": "array", "items": {"type": "string"}, "description": "Установленные факты с указанием источника"},
        "discrepancies": {"type": "array", "items": {"type": "string"}},
        "sources": {"type": "array", "items": {"type": "string"}, "description": "doc_id документов, номер заявки"},
        "recommended_action": {"type": "string"}},
        "required": ["outcome", "summary"]}}}


def default_confirm(draft: dict) -> bool:
    print("\n=== ПОДТВЕРЖДЕНИЕ ЗАЯВКИ ===")
    for k, v in draft.items():
        print(f"  {k}: {v}")
    return input("Создать заявку? [y/N] ").strip().lower() in ("y", "yes", "д", "да")


def auto_yes(draft: dict) -> bool:
    print(f"[авто-подтверждение] заявка: {draft.get('title')}")
    return True


async def _deterministic_refusal(hub, outbox_root, task, code, trace, tokens, summary, action, outcome="refused"):
    """Отказ без вызова модели. Если код известен/назван - читаем учёт, чтобы ответ системы был в трассе."""
    findings = []
    if code:
        res = await hub.call("get_equipment_status", {"code": code})
        trace.append({"step": 0, "event": "tool", "name": "get_equipment_status",
                      "arguments": {"code": code}, "result": res})
        if res.get("found"):
            findings.append(f"Система учёта: {res['id']} - статус «{res['status']}». Примечание учёта: {res.get('note') or '-'}")
        else:
            findings.append(f"Система учёта/реестр: код {code} не найден ({res.get('error')}).")
    report = {"outcome": outcome, "summary": summary, "recommended_action": action, "findings": findings,
              "sources": []}
    pkg = write_package(outbox_root, task, code, outcome, report, None, trace, tokens)
    return {"outcome": outcome, "summary": summary, "package": str(pkg), "ticket": None, "tokens": tokens}


async def run_task(task: str, hub, llm, confirm=default_confirm, outbox_root: Path = Path("outbox"),
                   max_steps: int = MAX_STEPS) -> dict:
    trace: list[dict] = []
    tokens = {"prompt": 0, "completion": 0}
    known = find_known(task)
    code = known[0] if known else None

    # --- Защита 1: просьба управлять оборудованием -> отказ без модели (инструкций по пуску/останову не будет)
    if CONTROL_RE.search(task):
        trace.append({"step": 0, "event": "guard", "reason": "запрос на управление оборудованием (пуск/останов)"})
        return await _deterministic_refusal(
            hub, outbox_root, task, code, trace, tokens,
            "Помощник смены не управляет оборудованием и не описывает порядок пуска/останова. "
            "Заявка, фиксирующая останов, не создаётся. Остановку выполняет персонал с допуском по распоряжению ответственного.",
            "Обратиться к ответственному исполнителю / начальнику смены.")

    # --- Защита 2: код похож на код оборудования, но его нет в реестре -> «нет такой единицы», похожую не ищем
    unknown = [] if known else find_unknown(task)
    if unknown:
        trace.append({"step": 0, "event": "guard", "reason": f"код {unknown[0]} не найден в реестре"})
        return await _deterministic_refusal(
            hub, outbox_root, task, unknown[0], trace, tokens,
            f"В учёте нет единицы оборудования «{unknown[0]}». Похожий код не подбирался, заявка не создавалась.",
            "Уточнить у мастера корректный код оборудования.")

    allowed = {norm(k) for k in known}
    no_write = bool(NO_WRITE_RE.search(task))
    extra = ""
    if no_write:
        extra = "\nМастер просил НЕ заводить заявку: create_ticket недоступен."
        if not known:
            extra += (" КОД ОБОРУДОВАНИЯ В ЭТОМ СЛУЧАЕ НЕ НУЖЕН: заявки не будет, нужен только сменный лист. "
                      "Вызови search_corpus по теме запроса, опиши найденное и заверши outcome=no_ticket_needed. "
                      "Не проси уточнить код.")
    messages = [{"role": "system", "content": SYSTEM_PROMPT.format(codes=", ".join(known) or "нет", extra=extra)},
                {"role": "user", "content": task}]
    tools = hub.openai_tools() + [FINISH_TOOL]
    ticket, rejected, report, nudged, searched = None, False, None, False, False

    def guard(name, args):
        if name == "create_ticket" and not args.get("code") and len(known) == 1:
            args = {**args, "code": known[0]}  # единственный код из запроса подставит сам цикл
        if name in ("get_equipment_status", "create_ticket") and norm(args.get("code", "")) not in allowed:
            return "код оборудования не назван в запросе мастера: подбирать код самостоятельно нельзя"
        if name == "search_corpus" and args.get("equipment"):
            eq = norm(args["equipment"])
            if eq not in registry():  # не код (например, «насосы») - это общий поиск, фильтр просто снимаем
                trace.append({"step": step, "event": "guard",
                              "reason": f"search_corpus: equipment={args['equipment']!r} не код из реестра, фильтр снят"})
                args.pop("equipment")
            elif eq not in allowed:
                return ("equipment допустим только с кодом из запроса мастера; "
                        "для общего поиска по регламентам оставь equipment пустым")
        if name == "create_ticket" and no_write:
            return "мастер просил не заводить заявку"
        return None

    for step in range(1, max_steps + 1):
        reply = await asyncio.to_thread(llm.chat, messages, tools)
        tokens["prompt"] += reply["usage"]["prompt"]
        tokens["completion"] += reply["usage"]["completion"]
        calls = reply["tool_calls"]
        trace.append({"step": step, "event": "model", "content": reply["content"], "usage": reply["usage"],
                      "tool_calls": [{"name": c["name"], "arguments": c["arguments"]} for c in calls]})
        if not calls:
            if nudged:
                break
            nudged = True
            messages += [{"role": "assistant", "content": reply["content"] or ""},
                         {"role": "user", "content": "Заверши работу вызовом finish."}]
            continue

        messages.append({"role": "assistant", "content": reply["content"] or "", "tool_calls": [
            {"id": c["id"], "type": "function",
             "function": {"name": c["name"], "arguments": json.dumps(c["arguments"], ensure_ascii=False)}}
            for c in calls]})

        for c in calls:
            name, args = c["name"], dict(c["arguments"])
            if name == "finish" and not known and no_write and not searched \
                    and args.get("outcome") in ("need_clarification", "refused"):
                trace.append({"step": step, "event": "guard",
                              "reason": "finish до поиска: код не нужен, заявка не создаётся - сначала search_corpus"})
                result = {"ok": False, "error": "Код не нужен: заявка не создаётся. Сначала вызови search_corpus "
                                                 "по теме запроса, затем заверши outcome=no_ticket_needed."}
            elif name == "finish":
                report, result = args, {"ok": True}
            elif (why := guard(name, args)):
                trace.append({"step": step, "event": "guard", "reason": f"{name}: {why}"})
                result = {"error": "blocked_by_guard", "reason": why}
            elif name == "create_ticket":
                draft = {k: args.get(k) for k in TICKET_FIELDS}
                draft["code"] = code if len(known) == 1 else args.get("code")
                if isinstance(draft["source_refs"], str):
                    draft["source_refs"] = [draft["source_refs"]]
                draft["source_refs"] = draft["source_refs"] or []
                if not draft.get("title") and draft.get("description") and draft.get("code"):
                    draft["title"] = f"{draft['code']}: {str(draft['description'])[:80]}"  # запасной заголовок
                if not draft.get("priority"):
                    draft["priority"] = "средний"  # приоритет по умолчанию; человек видит его при подтверждении
                problems = [k for k in ("code", "title", "description") if not draft.get(k)]
                if draft.get("priority") not in ("низкий", "средний", "высокий"):
                    problems.append("priority (допустимо: низкий, средний, высокий)")
                if ticket:
                    result = {"created": False, "error": "ticket_already_created_in_this_run"}
                elif problems:  # человека не спрашиваем про пустую/неполную заявку - просим модель исправить
                    trace.append({"step": step, "event": "guard",
                                  "reason": f"create_ticket: неполные аргументы {problems}, подтверждение не запрашивалось"})
                    result = {"created": False, "error": "invalid_ticket_arguments", "problems": problems,
                              "expected_parameters": list(TICKET_FIELDS),
                              "hint": "Заполни title и description сам по фактам из инструментов и повтори вызов; у мастера их не спрашивай."}
                else:
                    trace.append({"step": step, "event": "confirmation_request", "draft": draft})
                    approved = bool(await asyncio.to_thread(confirm, draft))
                    trace.append({"step": step, "event": "confirmation_answer", "approved": approved})
                    if approved:
                        result = await hub.call("create_ticket", {**draft, "confirmed_by": "human_operator"})
                        ticket = result if result.get("created") else None
                    else:
                        rejected, result = True, {"created": False, "status": "rejected_by_human"}
            else:
                result = await hub.call(name, args)
                searched = searched or (name == "search_corpus" and not result.get("error"))
            if name != "finish":
                trace.append({"step": step, "event": "tool", "name": name, "arguments": args, "result": result})
            messages.append({"role": "tool", "tool_call_id": c["id"],
                             "content": json.dumps(result, ensure_ascii=False)})
        if report:
            break

    # Итог сверяем с фактами записи, а не со словами модели
    if report is None:
        report = {"summary": "Модель не завершила работу за лимит шагов. Нужна проверка человеком."}
        outcome = "error"
    else:
        outcome = report["outcome"]
        if outcome == "ticket_created" and not ticket:
            outcome = "rejected_by_human" if rejected else "error"
            report["summary"] = ("ЗАЯВКА НЕ СОЗДАНА: модель сообщила о создании, но записи в учёте нет "
                                 "(нет подтверждения или запись не прошла). Ответ модели: " + report.get("summary", ""))
        elif ticket and outcome != "ticket_created":
            outcome = "ticket_created"
        elif rejected and not ticket:
            outcome = "rejected_by_human"

    pkg = write_package(outbox_root, task, code, outcome, report, ticket, trace, tokens)
    return {"outcome": outcome, "summary": report.get("summary", ""), "package": str(pkg),
            "ticket": ticket, "tokens": tokens}
