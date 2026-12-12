"""RAG по корпусу ПромТеха (data/corpus/*.json): фрагменты (records) -> TF-IDF по символьным n-граммам -> косинус.
Символьные n-граммы терпимы к русской морфологии без лемматизатора. Интерфейс поиска можно оставить тем же
и заменить TF-IDF на эмбеддинги."""
import json
from dataclasses import dataclass
from pathlib import Path

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from common import norm


@dataclass
class Chunk:
    doc_id: str
    title: str
    doc_type: str
    equipment: list
    section: str
    text: str
    path: str


def load_chunks(corpus_dir: Path) -> list[Chunk]:
    chunks = []
    for p in sorted(corpus_dir.glob("*.json")):
        doc = json.loads(p.read_text(encoding="utf-8"))
        for rec in doc.get("records", []):
            chunks.append(Chunk(doc["doc_id"], doc.get("title", ""), doc.get("type", ""),
                                doc.get("equipment", []), rec.get("section", ""), rec.get("text", ""),
                                f"data/corpus/{p.name}"))
    return chunks


class CorpusIndex:
    def __init__(self, corpus_dir: Path):
        self.chunks = load_chunks(corpus_dir)
        self.vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True)
        self.matrix = self.vec.fit_transform(f"{c.title}. {c.section}. {c.text}" for c in self.chunks)

    def search(self, query: str, equipment: str = "", top_k: int = 4, min_score: float = 0.10) -> list[dict]:
        if equipment:
            min_score = 0.02  # внутри документов одной единицы оборудования порог мягче: набор и так узкий
        sims = cosine_similarity(self.vec.transform([query]), self.matrix)[0]
        out = []
        for i in sims.argsort()[::-1]:
            c = self.chunks[i]
            if equipment and norm(equipment) not in {norm(e) for e in c.equipment}:
                continue  # фильтр: только документы, привязанные к этой единице оборудования
            if sims[i] < min_score or len(out) >= top_k:
                break
            out.append({"doc_id": c.doc_id, "doc_type": c.doc_type, "title": c.title, "section": c.section,
                        "path": c.path, "score": round(float(sims[i]), 3), "text": c.text[:1500]})
        return out
