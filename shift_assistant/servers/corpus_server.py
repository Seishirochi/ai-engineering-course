"""MCP-сервер «корпус»: retrieval по регламентам, карточкам и журналу инцидентов (RAG)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from mcp.server.fastmcp import FastMCP

from common import DATA_DIR, norm, registry
from servers.rag import CorpusIndex

mcp = FastMCP("corpus")
_index = CorpusIndex(DATA_DIR / "corpus")  # индекс строится при старте сервера


@mcp.tool()
def search_corpus(query: str, equipment: str = "", top_k: int = 4) -> dict:
    """Поиск по корпусу ПромТеха: регламенты, карточки оборудования, журнал инцидентов.
    equipment - ТОЛЬКО точный код из реестра (например, НМ-205), чтобы вернуть карточку и инциденты этой единицы.
    Для общего поиска по регламентам (насосы, сроки и т.п.) оставь equipment пустым - не пиши туда слова.
    Если found=false - подходящих данных нет, пункты и факты придумывать нельзя."""
    if equipment and norm(equipment) not in registry():
        return {"found": False, "error": "unknown_code_not_in_registry", "equipment": equipment}
    hits = _index.search(query, equipment=equipment, top_k=top_k)
    return {"found": bool(hits), "query": query, "equipment": equipment or None, "results": hits}


if __name__ == "__main__":
    mcp.run()
