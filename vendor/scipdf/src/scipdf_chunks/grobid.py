from __future__ import annotations

from pathlib import Path
import requests


class GrobidError(RuntimeError):
    pass


class GrobidClient:
    """Минимальный клиент GROBID REST API.

    Source of truth — ответ processFulltextDocument в TEI XML.
    Sentence segmentation и PDF coordinates запрашиваются у GROBID,
    чтобы downstream chunking сохранял трассировку до страницы.
    """

    def __init__(self, base_url: str = "http://localhost:8070", timeout_s: int = 240):
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    def is_alive(self) -> bool:
        try:
            r = requests.get(f"{self.base_url}/api/isalive", timeout=5)
            return r.ok and "true" in r.text.lower()
        except requests.RequestException:
            return False

    def process_fulltext(self, pdf_path: Path) -> str:
        data = [
            ("segmentSentences", "1"),
            ("generateIDs", "1"),
            ("includeRawCitations", "1"),
            ("consolidateHeader", "0"),
            ("consolidateCitations", "0"),
            ("teiCoordinates", "title"),
            ("teiCoordinates", "head"),
            ("teiCoordinates", "p"),
            ("teiCoordinates", "s"),
            ("teiCoordinates", "figure"),
            ("teiCoordinates", "biblStruct"),
        ]
        with pdf_path.open("rb") as fh:
            files = {"input": (pdf_path.name, fh, "application/pdf")}
            try:
                r = requests.post(
                    f"{self.base_url}/api/processFulltextDocument",
                    files=files,
                    data=data,
                    timeout=self.timeout_s,
                )
            except requests.RequestException as e:
                raise GrobidError(f"GROBID request failed: {e}") from e
        if not r.ok:
            raise GrobidError(f"GROBID HTTP {r.status_code}: {r.text[:500]}")
        if "<TEI" not in r.text and "<tei" not in r.text.lower():
            raise GrobidError("GROBID response does not look like TEI XML")
        return r.text
