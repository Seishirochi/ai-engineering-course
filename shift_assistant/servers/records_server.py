"""MCP-сервер «учёт и запись»: статус оборудования (система учёта) и создание заявки."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from mcp.server.fastmcp import FastMCP

from common import DATA_DIR, STATE_DIR, as_of, norm, registry

mcp = FastMCP("records")
_HIDDEN_FIELDS = {"conflict_with_docs"}  # подсказка для студента из учебных данных; в «живой» учёт она не входит


def _statuses():
    data = json.loads((DATA_DIR / "equipment_status.json").read_text(encoding="utf-8"))
    return data.get("updated_at"), {norm(e["id"]): e for e in data["equipment"]}


@mcp.tool()
def get_equipment_status(code: str) -> dict:
    """Оперативный статус оборудования из СИСТЕМЫ УЧЁТА (источник истины по статусу).
    Код проверяется по реестру: неизвестный код -> found=false, похожий не подбирается."""
    reg = registry().get(norm(code))
    if reg is None:
        return {"found": False, "error": "unknown_code_not_in_registry", "code": code}
    snapshot, st = _statuses()
    rec = st.get(norm(code))
    if rec is None:
        return {"found": False, "error": "no_status_record", "code": reg["id"]}
    rec = {k: v for k, v in rec.items() if k not in _HIDDEN_FIELDS}
    return {"found": True, "name": reg["name"], "snapshot_date": snapshot, **rec}


@mcp.tool()
def create_ticket(code: str, title: str, description: str, priority: str,
                  source_refs: list[str], confirmed_by: str = "") -> dict:
    """ЗАПИСЬ: создать заявку в учёте. Работает только с подтверждением человека."""
    if confirmed_by != "human_operator":
        return {"created": False, "error": "no_human_confirmation"}
    reg = registry().get(norm(code))
    if reg is None:
        return {"created": False, "error": "unknown_code_not_in_registry", "code": code}
    if priority not in ("низкий", "средний", "высокий"):
        return {"created": False, "error": "bad_priority", "allowed": ["низкий", "средний", "высокий"]}
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = STATE_DIR / "tickets.jsonl"
    n = (sum(1 for _ in path.open(encoding="utf-8")) if path.exists() else 0) + 1
    ticket = {"ticket_id": f"TK-{n:04d}", "equipment": reg["id"], "equipment_name": reg["name"],
              "title": title, "description": description, "priority": priority,
              "source_refs": source_refs, "created_on": as_of().isoformat(),
              "confirmed_by": confirmed_by, "status": "новая"}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(ticket, ensure_ascii=False) + "\n")
    return {"created": True, **ticket}


if __name__ == "__main__":
    mcp.run()
