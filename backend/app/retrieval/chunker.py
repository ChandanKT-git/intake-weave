"""Line sections with exact half-open Python character offsets into source_text."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Passage:
    quote: str
    start: int
    end: int
    page_number: int


def chunk_text(text: str, provenance: list[dict]) -> list[Passage]:
    passages = []
    offset = 0
    for line in text.splitlines(keepends=True):
        quote = line.rstrip("\r\n")
        if quote.strip():
            page = next(p for p in provenance if p["source_start"] <= offset < p["source_end"])
            passages.append(Passage(quote, offset, offset + len(quote), page["page_number"]))
        offset += len(line)
    return passages
