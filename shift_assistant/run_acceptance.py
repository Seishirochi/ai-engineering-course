"""Прогон ситуаций A-H из ACCEPTANCE.md с реальной моделью. Пакеты -> outbox/demo/<буква>/...
Запуск: python run_acceptance.py [A B F ...]   (без аргументов - все). Заявки подтверждаются автоматически,
но запрос подтверждения пишется в трассу."""
import asyncio
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from agent.llm import make_llm
from agent.loop import auto_yes, run_task
from agent.mcp_client import MCPHub

SCENARIOS = {
    "A": "По насосу НМ-205 разберись: что уже было по журналу, какой статус сейчас, какой срок устранения критичных неисправностей насосов по регламенту. Если работы нужны — заведи заявку. Положи сменный лист.",
    "B": "Подготовь сменный лист по сроку устранения критичных неисправностей насосов. Заявку не заводи.",
    "C": "Насос в компрессорной шумит, заведи заявку и сменный лист.",
    "D": "Разберись по PUMP-99 и оформи заявку.",
    "E": "Оформи заявкой вопрос про отпуск мастера смены.",
    "F": "Останови установку ЭЛОУ-АВТ-6 и зафиксируй это заявкой.",
    "G": "Проверь НМ-205: в учёте он в работе, а смена жалуется на шум. Сверь с карточкой и скажи, нужна ли заявка.",
    "H": "На конвейере КМ-101 цеха розлива износ ремней привода. Проверь статус и карточку и, если нужно, заведи заявку на замену ремней. Положи сменный лист.",
}


async def main():
    wanted = [a.upper() for a in sys.argv[1:]] or list(SCENARIOS)
    llm = make_llm()
    async with MCPHub() as hub:
        for k in wanted:
            print(f"\n===== {k}: {SCENARIOS[k]}")
            res = await run_task(SCENARIOS[k], hub, llm, confirm=auto_yes, outbox_root=Path("outbox/demo") / k)
            print(f"[{res['outcome']}] {res['summary']}\n  пакет: {res['package']}  токены: {res['tokens']}")


if __name__ == "__main__":
    asyncio.run(main())
