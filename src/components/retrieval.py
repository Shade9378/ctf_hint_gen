import math
import os
import re
from collections import Counter
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


PRIMER_URL = "https://primer.picoctf.org/"
STOP_WORDS = set("the and for with from this that into your have which what when then file files challenge supplied inspect recover using use find can are its how documentation reference manual guide".split())


def terms(text):
    return set(re.findall(r"[a-z0-9_]{3,}", text.lower())) - STOP_WORDS


class PrimerParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.active = False
        self.ignored = 0
        self.heading_level = None
        self.heading_parts = []
        self.headings = {}
        self.anchor = ""
        self.parts = []
        self.sections = []
        self.pre_depth = 0

    def finish_section(self):
        text = "\n".join(line.rstrip() for line in "".join(self.parts).splitlines())
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if text:
            self.sections.append({"source": PRIMER_URL + ("#" + self.anchor if self.anchor else ""),
                "title": " / ".join(self.headings.values()), "text": text,
                "source_type": "picoctf_primer", "license": "CC BY-SA 4.0",
                "attribution": "pico Primer for Competitors by picoCTF"})
        self.parts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id") == "content":
            self.active = True
        if attrs.get("id") == "footer":
            self.finish_section()
            self.active = False
        if tag in {"script", "style"}:
            self.ignored += 1
        if not self.active or self.ignored:
            return
        if tag in {"h2", "h3", "h4", "h5"}:
            self.finish_section()
            self.heading_level = int(tag[1])
            self.heading_parts = []
            self.anchor = attrs.get("id", "")
        elif tag in {"p", "pre", "li", "tr", "br"}:
            self.parts.append("\n")
            if tag == "pre":
                self.pre_depth += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.ignored = max(0, self.ignored - 1)
        if not self.active or self.ignored:
            return
        if self.heading_level is not None and tag == f"h{self.heading_level}":
            level = self.heading_level
            self.headings = {key: value for key, value in self.headings.items() if key < level}
            self.headings[level] = " ".join("".join(self.heading_parts).split())
            self.heading_level = None
        elif tag in {"p", "pre", "li", "tr", "div"}:
            self.parts.append("\n")
            if tag == "pre":
                self.pre_depth = max(0, self.pre_depth - 1)

    def handle_data(self, data):
        if self.active and not self.ignored:
            if self.heading_level is not None:
                self.heading_parts.append(data)
            else:
                self.parts.append(data if self.pre_depth else re.sub(r"\s+", " ", data))


@lru_cache(maxsize=1)
def load_primer():
    request = Request(PRIMER_URL, headers={"User-Agent": "CTFHintResearch/0.1"})
    with urlopen(request, timeout=10) as response:
        html = response.read(2_000_001)
    if len(html) > 2_000_000:
        raise ValueError("The Primer exceeds the retrieval download limit.")
    parser = PrimerParser()
    parser.feed(html.decode("utf-8"))
    parser.finish_section()
    if not parser.sections:
        raise ValueError("No Primer chapter text was found.")
    return tuple({**section, "text": section["text"][start:start + 2000]}
                 for section in parser.sections for start in range(0, len(section["text"]), 1600))


class KnowledgeRetriever:
    """retrieve Primer chapters first and supplement with general web search"""

    def __init__(self, knowledge_dir=None, *, allow_web=False, web_search=None, limit=4,
                 primer_loader=None):
        self.knowledge_dir = Path(knowledge_dir) if knowledge_dir is not None else None
        self.allow_web = allow_web
        self.web_search = web_search or self._search_web
        self.limit = limit
        self.primer_loader = primer_loader or load_primer

    def retrieve(self, query):
        documents = []
        errors = []
        if self.knowledge_dir is None:
            try:
                documents.extend(self.primer_loader())
            except (OSError, ValueError) as exc:
                errors.append({"source": PRIMER_URL, "text": "", "error": f"Primer unavailable: {exc}"})
        elif self.knowledge_dir.exists():
            for path in sorted(self.knowledge_dir.rglob("*")):
                if not path.is_file() or path.suffix.lower() not in {".txt", ".md", ".json"}:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")[:100_000]
                documents.extend({"source": str(path), "title": path.stem, "text": text[start:start + 2000]}
                                 for start in range(0, len(text), 1600))
        query_terms = terms(query)
        frequencies = Counter(term for doc in documents for term in terms(doc["text"]))
        ranked = []
        for doc in documents:
            matches = query_terms & terms(doc["text"])
            coverage = len(matches) / len(query_terms) if query_terms else 0
            if coverage < .5:
                continue
            score = sum(math.log(1 + len(documents) / frequencies[term]) for term in matches)
            score += 2 * len(query_terms & terms(doc.get("title", "")))
            if score:
                ranked.append((score, doc))
        best = max((score for score, _ in ranked), default=0)
        results = [dict(doc) for score, doc in sorted(ranked, key=lambda item: -item[0])
                   if score >= best * .6][:self.limit]
        if self.allow_web:
            try:
                results.extend(self.web_search(query)[:self.limit])
            except (OSError, ValueError, KeyError, RuntimeError, ImportError) as exc:
                errors.append({"source": "web_retrieval", "text": "", "error": str(exc)})
        return results + errors

    def _search_web(self, query):
        from ddgs import DDGS
        from ddgs.exceptions import DDGSException

        query = re.sub(r"(?:picoCTF|academy|CTF)\{[^}\r\n]+\}", "CTF", query)[:500]
        try:
            hits = DDGS(timeout=10).text(query, max_results=self.limit,
                backend=os.getenv("WEB_SEARCH_BACKEND", "google"))
        except DDGSException as exc:
            raise RuntimeError(f"General web search unavailable: {exc}") from exc
        results = []
        for hit in hits:
            source = hit.get("href", "")
            if urlsplit(source).scheme not in {"http", "https"} or not hit.get("body"):
                continue
            results.append({"source": source, "title": hit.get("title", ""),
                "text": hit["body"][:2000], "source_type": "web_search_snippet"})
        return results
