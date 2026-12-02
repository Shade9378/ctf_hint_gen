import json
import re
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class KnowledgeRetriever:
    """retrieve local notes and web results with source kept"""

    def __init__(self, knowledge_dir=None, *, allow_web=False, web_search=None, limit=4):
        self.knowledge_dir = (Path(knowledge_dir) if knowledge_dir else
                              Path(__file__).resolve().parents[2] / "data" / "knowledge_base")
        self.allow_web = allow_web
        self.web_search = web_search or self._search_wikipedia
        self.limit = limit

    def retrieve(self, query):
        terms = set(re.findall(r"[a-z0-9_]{3,}", query.lower()))
        ranked = []
        if self.knowledge_dir and self.knowledge_dir.exists():
            for path in sorted(self.knowledge_dir.rglob("*")):
                if not path.is_file() or path.suffix.lower() not in {".txt", ".md", ".json"}:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")[:100_000]
                for start in range(0, len(text), 2000):
                    chunk = text[start:start + 2400]
                    score = len(terms & set(re.findall(r"[a-z0-9_]{3,}", chunk.lower())))
                    if score:
                        ranked.append((score, {"source": str(path), "text": chunk}))
        results = [item for _, item in sorted(ranked, key=lambda x: -x[0])[:self.limit]]
        if self.allow_web:
            try:
                results.extend(self.web_search(query)[:self.limit])
            except (OSError, ValueError, KeyError) as exc:
                results.append({"source": "web_retrieval", "text": "", "error": str(exc)})
        return results

    @staticmethod
    def _search_wikipedia(query):
        params = {"action": "query", "format": "json", "generator": "search",
                  "gsrsearch": query[:500], "gsrlimit": 3, "prop": "extracts|info",
                  "explaintext": 1, "exintro": 1, "inprop": "url"}
        request = Request("https://en.wikipedia.org/w/api.php?" + urlencode(params),
                          headers={"User-Agent": "CTFHintResearch/0.1"})
        with urlopen(request, timeout=10) as response:
            data = json.loads(response.read(1_000_000))
        return [{"source": page["fullurl"], "text": page.get("extract", "")[:3000]}
                for page in data.get("query", {}).get("pages", {}).values()]
