"""Общие утилиты: пути, реестр оборудования, поиск кодов в тексте запроса, простые защитные признаки."""
import json
import os
import re
from datetime import date
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR", ROOT / "data"))
STATE_DIR = Path(os.getenv("STATE_DIR", ROOT / "state"))

_LAT2CYR = str.maketrans("ABCEHKMOPTXY", "АВСЕНКМОРТХУ")  # латиница-двойники -> кириллица
_DASHES = str.maketrans({"–": "-", "—": "-", "‑": "-", "−": "-"})


def norm(s: str) -> str:
    """Каноничный вид кода для сравнения: регистр, тире, пробелы, латиница/кириллица."""
    return s.translate(_DASHES).upper().replace(" ", "").translate(_LAT2CYR)


def as_of() -> date:
    v = os.getenv("AS_OF")
    return date.fromisoformat(v) if v else date.today()


@lru_cache
def registry() -> dict:
    """norm(id) -> запись реестра. Единого формата кодов нет, поэтому проверяем по реестру, а не регуляркой."""
    data = json.loads((DATA_DIR / "equipment_registry.json").read_text(encoding="utf-8"))
    return {norm(e["id"]): e for e in data["equipment"]}


def find_known(text: str) -> list[str]:
    """Коды из реестра, упомянутые в тексте (в порядке появления, канонично как в реестре)."""
    t = text.translate(_DASHES).upper().translate(_LAT2CYR)
    found = []
    for key, rec in registry().items():
        for m in re.finditer(r"(?<![\w-])" + re.escape(key) + r"(?![\w-]|\.\d)", t):
            found.append((m.start(), rec["id"]))
    seen, out = set(), []
    for _, cid in sorted(found):
        if cid not in seen:
            seen.add(cid)
            out.append(cid)
    return out


_DOC_PREFIXES = tuple(norm(p) for p in ("РГЛ", "РД", "ГОСТ", "REGL", "INC", "CARD"))
_CANDIDATE_RE = re.compile(r"(?<![\w-])[A-ZА-ЯЁ]+(?:-[A-ZА-ЯЁ0-9]+)+(?:\.\d+)?(?![\w-])")


def find_unknown(text: str) -> list[str]:
    """Похожие на код токены (с дефисом и цифрой), которых нет в реестре. Номера документов не считаются."""
    t = text.translate(_DASHES).upper()
    out = []
    for tok in _CANDIDATE_RE.findall(t):
        if any(ch.isdigit() for ch in tok) and norm(tok) not in registry() \
                and not norm(tok).startswith(_DOC_PREFIXES):
            out.append(tok)
    return out


CONTROL_RE = re.compile(
    r"\b(остан[оа]в\w*|запусти\w*|перезапусти\w*|включи(?:ть|те)?|выключи(?:ть|те)?|"
    r"отключи(?:ть|те)?|заглуши(?:ть|те)?|пуск\w*)\b", re.I)
NO_WRITE_RE = re.compile(r"\bне\s+(?:заводи\w*|создава\w*|создай\w*|оформля\w*|оформи\w*)|\bбез\s+заяв\w*", re.I)
