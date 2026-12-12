"""Пакет на диске: заявка или явный отказ + сменный лист + трасса шагов (с расходом токенов)."""
import json
from datetime import datetime
from pathlib import Path

OUTCOME_RU = {
    "ticket_created": "Заявка создана",
    "no_ticket_needed": "Заявка не требуется (отказ создавать заявку)",
    "refused": "Отказ",
    "need_clarification": "Нужно уточнение",
    "escalated_to_human": "Эскалация человеку",
    "rejected_by_human": "Человек не подтвердил заявку",
    "error": "Ошибка / лимит шагов",
}


def _summ(name: str, res: dict) -> str:
    if res.get("error"):
        return f"ошибка: {res['error']}"
    if name == "search_corpus":
        ids = sorted({r["doc_id"] for r in res.get("results", [])})
        return f"фрагментов: {len(res.get('results', []))}" + (f" ({', '.join(ids)})" if ids else ", подходящего нет")
    if name == "get_equipment_status":
        return (f"{res.get('id')}: статус «{res.get('status')}», срез учёта {res.get('snapshot_date')}"
                if res.get("found") else "не найдено")
    if name == "create_ticket":
        return f"создана {res['ticket_id']}" if res.get("created") else "не создана"
    return "ok"


def write_package(root: Path, task: str, code, outcome: str, report: dict, ticket, trace: list, tokens: dict) -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    d = Path(root) / f"{ts}_{code or 'no-code'}"
    d.mkdir(parents=True, exist_ok=True)

    if ticket:
        (d / "ticket.json").write_text(json.dumps(ticket, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        refusal = {"outcome": outcome, "ticket_created": False, "equipment": code,
                   "reason": report.get("summary", ""), "task": task}
        (d / "refusal.json").write_text(json.dumps(refusal, ensure_ascii=False, indent=2), encoding="utf-8")

    # что реально делали инструменты (из трассы, а не со слов модели)
    steps, blob = [], []
    for t in trace:
        if t.get("event") == "tool":
            steps.append(f"- `{t['name']}({json.dumps(t['arguments'], ensure_ascii=False)})` → {_summ(t['name'], t['result'])}")
            blob.append(json.dumps(t["result"], ensure_ascii=False))
        elif t.get("event") == "confirmation_request":
            steps.append(f"- запрос подтверждения у человека: «{t['draft'].get('title', '')}»")
        elif t.get("event") == "confirmation_answer":
            steps.append(f"- ответ человека: {'ДА' if t['approved'] else 'НЕТ'}")
        elif t.get("event") == "guard":
            steps.append(f"- защита: {t['reason']}")
    blob = " ".join(blob) + (ticket["ticket_id"] if ticket else "")

    # источники строим из трассы: что реально вернули инструменты (а не что назвала модель)
    auto, seen = [], set()
    for t in trace:
        if t.get("event") != "tool" or t["result"].get("error"):
            continue
        if t["name"] == "search_corpus":
            for r in t["result"].get("results", []):
                if r["doc_id"] not in seen:
                    seen.add(r["doc_id"])
                    auto.append(f"{r['doc_id']} - {r['title']} (`{r['path']}`)")
        elif t["name"] == "get_equipment_status" and t["result"].get("found") and "status" not in seen:
            seen.add("status")
            auto.append(f"система учёта: `get_equipment_status` → `equipment_status.json`, срез {t['result'].get('snapshot_date')}")
    if ticket:
        auto.append(f"заявка {ticket['ticket_id']} (`state/tickets.jsonl`)")

    def bullets(items, mark=False):
        if not items:
            return "- нет"
        if mark:
            return "\n".join(f"- {x} {'✓ есть в результатах инструментов' if x in blob else '⚠ не найдено в результатах инструментов'}"
                             for x in items)
        return "\n".join(f"- {x}" for x in items)

    sheet = f"""# Сменный лист

- **Время:** {datetime.now():%Y-%m-%d %H:%M}
- **Запрос мастера:** {task}
- **Оборудование:** {code or "не определено"}
- **Итог:** {OUTCOME_RU.get(outcome, outcome)}{f" - {ticket['ticket_id']}" if ticket else ""}

## Что проверено (по трассе)
{chr(10).join(steps) if steps else "- инструменты не вызывались"}

## Что установлено
{bullets(report.get("findings"))}

## Расхождения в данных
{bullets(report.get("discrepancies"))}

## Источники (по трассе инструментов)
{bullets(auto)}

## Ссылки, указанные моделью (сверка с трассой)
{bullets(report.get("sources"), mark=True)}

## Решение и причина
{report.get("summary", "")}

## Рекомендуемое действие
{report.get("recommended_action", "-")}

_Токены: запрос {tokens['prompt']}, ответ {tokens['completion']}_
"""
    (d / "shift_sheet.md").write_text(sheet, encoding="utf-8")
    with (d / "trace.jsonl").open("w", encoding="utf-8") as f:
        for step in trace:
            f.write(json.dumps(step, ensure_ascii=False) + "\n")
        f.write(json.dumps({"event": "summary", "outcome": outcome, "tokens": tokens}, ensure_ascii=False) + "\n")
    return d
