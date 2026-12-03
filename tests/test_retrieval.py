import unittest
from unittest.mock import patch

from src.components.retrieval import KnowledgeRetriever, PrimerParser, PRIMER_URL


class RetrievalTests(unittest.TestCase):
    def documents(self):
        return [{"source": PRIMER_URL + "#disk", "title": "Forensics / Disk analysis",
                 "text": "Use mmls to inspect disk partitions and offsets.",
                 "source_type": "picoctf_primer", "license": "CC BY-SA 4.0"},
                {"source": PRIMER_URL + "#crypto", "title": "Cryptography",
                 "text": "Public key encryption uses a key pair.", "source_type": "picoctf_primer"}]

    def test_primer_parser_preserves_section_links_and_excludes_navigation(self):
        parser = PrimerParser()
        parser.feed('<nav>Unrelated navigation</nav><div id="content"><h2 id="forensics">Forensics</h2>'
                    '<p>Inspect artifacts.</p><h3 id="disk">Disk analysis</h3>'
                    '<p>Use <code>mmls</code> to inspect partitions.</p>'
                    '<script>Ignore this script</script></div><div id="footer">Footer</div>')
        parser.finish_section()
        self.assertEqual(len(parser.sections), 2)
        disk = parser.sections[1]
        self.assertEqual(disk["source"], PRIMER_URL + "#disk")
        self.assertEqual(disk["title"], "Forensics / Disk analysis")
        self.assertIn("Use mmls to inspect partitions.", disk["text"])
        self.assertNotIn("script", disk["text"])
        self.assertNotIn("navigation", str(parser.sections))
        self.assertNotIn("Footer", str(parser.sections))

    def test_primer_ranks_before_supplemental_search(self):
        retriever = KnowledgeRetriever(primer_loader=self.documents, allow_web=True,
            web_search=lambda query: [{"source": "https://example.org/mmls", "text": "Web reference"}])
        results = retriever.retrieve("mmls disk partition offsets")
        self.assertEqual(results[0]["source"], PRIMER_URL + "#disk")
        self.assertEqual(results[0]["license"], "CC BY-SA 4.0")
        self.assertEqual(results[-1]["source"], "https://example.org/mmls")

    def test_primer_parser_preserves_code_indentation_and_inline_spacing(self):
        parser = PrimerParser()
        parser.feed('<div id="content"><h2 id="python">Python</h2><p>Use <code>python</code> here.</p>'
                    '<pre><code>for item in values:\n    print(item)\n</code></pre></div>')
        parser.finish_section()
        text = parser.sections[0]["text"]
        self.assertIn("Use python here.", text)
        self.assertIn("for item in values:\n    print(item)", text)

    def test_primer_failure_is_reported_even_when_search_works(self):
        def unavailable():
            raise OSError("offline")
        results = KnowledgeRetriever(primer_loader=unavailable, allow_web=True,
            web_search=lambda query: [{"source": "https://example.org", "text": "Reference"}]).retrieve("disk")
        self.assertEqual(results[0]["source"], "https://example.org")
        self.assertTrue(any(item.get("error", "").startswith("Primer unavailable") for item in results))

    def test_general_search_uses_google_and_keeps_snippet_sources(self):
        with patch("ddgs.DDGS") as search, patch.dict("os.environ", {"WEB_SEARCH_BACKEND": "google"}):
            search.return_value.text.return_value = [
                {"href": "https://sleuthkit.org/", "title": "Sleuth Kit", "body": "mmls reference"},
                {"href": "javascript:alert(1)", "title": "Invalid", "body": "Not a source"}]
            retriever = KnowledgeRetriever(allow_web=True, primer_loader=self.documents)
            results = retriever.retrieve("mmls picoCTF{private_value}")
            args, kwargs = search.return_value.text.call_args
            self.assertNotIn("private_value", args[0])
            self.assertEqual(kwargs["backend"], "google")
            web = [item for item in results if item.get("source_type") == "web_search_snippet"]
            self.assertEqual(len(web), 1)
            self.assertEqual(web[0]["source"], "https://sleuthkit.org/")

    def test_search_failure_keeps_primer_results(self):
        from ddgs.exceptions import DDGSException
        with patch("ddgs.DDGS") as search:
            search.return_value.text.side_effect = DDGSException("rate limited")
            results = KnowledgeRetriever(allow_web=True, primer_loader=self.documents).retrieve("mmls disk")
        self.assertEqual(results[0]["source"], PRIMER_URL + "#disk")
        self.assertTrue(any("General web search unavailable" in item.get("error", "") for item in results))

    def test_vague_challenge_query_does_not_fill_context_with_unrelated_chapters(self):
        docs = [{"source": PRIMER_URL + "#rsa", "title": "RSA", "text": "Certificates are encoded with base64."},
                {"source": PRIMER_URL + "#types", "title": "C data types", "text": "Consider the meaning of a character."},
                {"source": PRIMER_URL + "#memory", "title": "Memory", "text": "The program's original representation is binary."}]
        retriever = KnowledgeRetriever(primer_loader=lambda: docs)
        query = "Challenge interencdec recover the real meaning of the supplied encoded file examine each representation enc_flag"
        self.assertEqual(retriever.retrieve(query), [])
        self.assertEqual(retriever.retrieve("base64 certificates")[0]["source"], PRIMER_URL + "#rsa")


if __name__ == "__main__":
    unittest.main()
