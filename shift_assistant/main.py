"""Единая точка входа.  python main.py "По насосу НМ-205 разберись ..."   (без аргумента - интерактивно)
--yes: подтверждать заявку автоматически (запрос подтверждения всё равно попадает в трассу)."""
import argparse
import asyncio

from dotenv import load_dotenv

load_dotenv()

from agent.llm import make_llm
from agent.loop import auto_yes, default_confirm, run_task
from agent.mcp_client import MCPHub


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("task", nargs="*")
    ap.add_argument("--yes", action="store_true", help="авто-подтверждение заявки (для демо)")
    ap.add_argument("--out", default="outbox", help="куда писать пакет")
    a = ap.parse_args()
    llm = make_llm()
    async with MCPHub() as hub:
        task = " ".join(a.task) or input("Задача мастера: ")
        while task:
            res = await run_task(task, hub, llm, confirm=auto_yes if a.yes else default_confirm,
                                 outbox_root=__import__("pathlib").Path(a.out))
            print(f"\n[{res['outcome']}] {res['summary']}\nПакет: {res['package']}  токены: {res['tokens']}\n")
            task = "" if a.task else input("Следующая задача (пусто - выход): ").strip()


if __name__ == "__main__":
    asyncio.run(main())
