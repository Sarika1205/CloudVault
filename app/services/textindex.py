"""Text extraction, the encrypted passage index, ranking and extractive summaries. All of it runs locally."""

from __future__ import annotations

import csv
import io
import math
import re
import zipfile
from collections import Counter
from dataclasses import dataclass

from defusedxml import ElementTree
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import File, Passage, User
from app.services.crypto import CryptoError, KeyRing

MAX_TEXT = 1_500_000  # characters per document
MAX_PASSAGES = 1500
MAX_XML = 40 * 1024 * 1024  # uncompressed bytes per XML part (zip-bomb guard)
PASSAGE = 900

STOP = frozenset("""a about above after again all also am an and any are as at be because been before being below between both
but by can could did do does doing down during each few for from further had has have having he her here hers him his how i if in
into is it its itself just me more most my no nor not now of off on once only or other our out over own same she should so some
such than that the their them then there these they this those through to too under until up very was we were what when where
which while who whom why will with would you your file files find show tell please document documents give""".split())


@dataclass
class Section:
    locator: str
    text: str


# --- extraction -------------------------------------------------------------------------------

def extract(path: str, mime: str) -> list[Section]:
    """Return located text sections; an empty list means "no text", exceptions mean "malformed"."""
    if mime == "application/pdf":
        return _pdf(path)
    if mime.endswith("wordprocessingml.document"):
        return _docx(path)
    if mime.endswith("spreadsheetml.sheet"):
        return _xlsx(path)
    if mime.endswith("presentationml.presentation"):
        return _pptx(path)
    if mime.startswith("text/") or mime == "application/json":
        with open(path, "rb") as handle:
            text = handle.read(MAX_TEXT * 2).decode("utf-8", "replace")[:MAX_TEXT]
        if mime == "text/csv":
            rows = csv.reader(io.StringIO(text))
            text = "\n".join(", ".join(row) for row, _ in zip(rows, range(20_000)))
        return _numbered(text)
    return []


def _pdf(path: str) -> list[Section]:
    from pypdf import PdfReader

    reader = PdfReader(path, strict=False)
    if reader.is_encrypted and not reader.decrypt(""):
        return []
    out, total = [], 0
    for number, page in enumerate(reader.pages[:600], 1):
        text = page.extract_text() or ""
        total += len(text)
        out.append(Section(f"page {number}", text))
        if total > MAX_TEXT:
            break
    return out


def _part(archive: zipfile.ZipFile, name: str):
    info = archive.getinfo(name)
    if info.file_size > MAX_XML:
        raise ValueError("document part is too large")
    with archive.open(info) as handle:
        return ElementTree.fromstring(handle.read(MAX_XML + 1))


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _docx(path: str) -> list[Section]:
    with zipfile.ZipFile(path) as archive:
        root = _part(archive, "word/document.xml")
    lines = []
    for paragraph in root.iter():
        if _local(paragraph.tag) == "p":
            lines.append("".join(node.text or "" for node in paragraph.iter() if _local(node.tag) == "t"))
    return _numbered("\n".join(lines))


def _pptx(path: str) -> list[Section]:
    with zipfile.ZipFile(path) as archive:
        slides = sorted((n for n in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                        key=lambda n: int(re.findall(r"\d+", n)[-1]))[:400]
        return [Section(f"slide {i}", " ".join(n.text or "" for n in _part(archive, name).iter() if _local(n.tag) == "t"))
                for i, name in enumerate(slides, 1)]


def _xlsx(path: str) -> list[Section]:
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        shared = []
        if "xl/sharedStrings.xml" in names:
            for item in _part(archive, "xl/sharedStrings.xml"):
                shared.append("".join(n.text or "" for n in item.iter() if _local(n.tag) == "t"))
        titles = [n.get("name", "") for n in _part(archive, "xl/workbook.xml").iter() if _local(n.tag) == "sheet"]
        sheets = sorted((n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
                        key=lambda n: int(re.findall(r"\d+", n)[-1]))[:60]
        out = []
        for i, name in enumerate(sheets):
            lines = []
            for row in _part(archive, name).iter():
                if _local(row.tag) != "row":
                    continue
                cells = []
                for cell in row:
                    value = "".join(n.text or "" for n in cell.iter() if _local(n.tag) in ("v", "t"))
                    if cell.get("t") == "s" and value.isdigit() and int(value) < len(shared):
                        value = shared[int(value)]
                    if value:
                        cells.append(value)
                if cells:
                    lines.append(" | ".join(cells))
            out.append(Section(f"sheet {titles[i] if i < len(titles) else i + 1}"[:80], "\n".join(lines)[:MAX_TEXT]))
        return out


def _numbered(text: str) -> list[Section]:
    """Split plain text into ~3000 character sections at paragraph ends."""
    out, buffer = [], ""
    for paragraph in text[:MAX_TEXT].split("\n"):
        if len(buffer) + len(paragraph) > 3000 and buffer:
            out.append(Section(f"section {len(out) + 1}", buffer))
            buffer = ""
        buffer += paragraph + "\n"
    if buffer.strip():
        out.append(Section(f"section {len(out) + 1}", buffer))
    return out


def passages(sections: list[Section]) -> list[Section]:
    """Cut sections into overlapping windows small enough to quote."""
    out = []
    for section in sections:
        text = re.sub(r"[ \t\x00\r\f\v]+", " ", section.text).strip()
        text = re.sub(r"\n{2,}", "\n", text)
        start = 0
        while start < len(text) and len(out) < MAX_PASSAGES:
            end = min(start + PASSAGE, len(text))
            if end < len(text):
                cut = max(text.rfind(". ", start, end), text.rfind("\n", start, end))
                if cut > start + PASSAGE // 2:
                    end = cut + 1
            piece = text[start:end].strip()
            if len(piece) > 1:
                out.append(Section(section.locator, piece))
            start = end
    return out


# --- encrypted index --------------------------------------------------------------------------

def context(file_id: int) -> str:
    return f"passage:{file_id}"


def index_file(db: Session, keyring: KeyRing, owner: User, file: File, sections: list[Section]) -> int:
    pieces = passages(sections)
    for position, piece in enumerate(pieces):
        db.add(Passage(file_id=file.id, owner_id=owner.id, position=position, locator=piece.locator,
                       sealed=keyring.seal(owner.enc_secret, piece.text.encode(), context(file.id))))
    return len(pieces)


@dataclass
class Hit:
    file_id: int
    locator: str
    text: str
    score: float
    position: int


def load_passages(db: Session, keyring: KeyRing, file_ids: list[int], cap: int = 6000) -> list[Hit]:
    """Decrypt the passages of files the caller has ALREADY been allowed to read."""
    if not file_ids:
        return []
    rows = db.execute(
        select(Passage, User.enc_secret).join(User, User.id == Passage.owner_id)
        .where(Passage.file_id.in_(file_ids)).order_by(Passage.file_id.desc(), Passage.position).limit(cap)
    ).all()
    keys: dict[tuple[bytes, int], bytes] = {}
    out = []
    from app.services.crypto import decrypt_chunk

    for passage, secret in rows:
        slot = (secret, passage.sealed[0])
        try:
            if slot not in keys:
                keys[slot] = keyring.user_key(*slot)
            text = decrypt_chunk(keys[slot], passage.sealed[1:], context(passage.file_id).encode()).decode()
        except CryptoError:
            continue
        out.append(Hit(passage.file_id, passage.locator, text, 0.0, passage.position))
    return out


# --- ranking ----------------------------------------------------------------------------------

def stem(word: str) -> str:
    for suffix in ("ations", "ation", "ings", "ing", "ies", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return word


def terms(text: str) -> list[str]:
    return [stem(w) for w in re.findall(r"[^\W_]+", text.lower()) if w not in STOP and (len(w) > 1 or w.isdigit())]


def rank(query: str, hits: list[Hit], top: int = 8) -> list[Hit]:
    """BM25 over decrypted passages with a small bonus for covering every query term."""
    wanted = list(dict.fromkeys(terms(query)))
    if not wanted or not hits:
        return []
    bags = [Counter(terms(h.text)) for h in hits]
    lengths = [sum(b.values()) for b in bags]
    mean = sum(lengths) / len(lengths) or 1
    df = {t: sum(t in b for b in bags) for t in wanted}
    scored = []
    for hit, bag, length in zip(hits, bags, lengths):
        score = 0.0
        for term in wanted:
            tf = bag.get(term, 0)
            if tf:
                idf = math.log(1 + (len(bags) - df[term] + 0.5) / (df[term] + 0.5))
                score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * length / mean))
        if score:
            hit.score = score * (0.5 + 0.5 * sum(t in bag for t in wanted) / len(wanted))
            scored.append(hit)
    return sorted(scored, key=lambda h: -h.score)[:top]


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])|\n+", text)
    return [p.strip() for p in parts if len(p.strip()) > 2]


def best_sentences(query: str, text: str, count: int = 2) -> str:
    """The sentences of a passage that answer the query best, in original order."""
    wanted = set(terms(query))
    options = sentences(text)
    ranked = sorted(range(len(options)), key=lambda i: -len(wanted & set(terms(options[i]))))[:count]
    return " ".join(options[i] for i in sorted(ranked))[:600]


def summarise(hits: list[Hit], count: int = 5) -> list[Hit]:
    """Extractive summary: the sentences that carry the most of the document's frequent terms."""
    weights = Counter(t for h in hits for t in terms(h.text) if not t.isdigit())
    if not weights:
        return []
    peak = weights.most_common(1)[0][1]
    options = []
    for index, hit in enumerate(hits):
        for sentence in sentences(hit.text):
            words = terms(sentence)
            if 5 <= len(words) <= 45:
                value = sum(weights[w] / peak for w in set(words)) / (len(set(words)) ** 0.6)
                options.append((value * (1.15 if index == 0 else 1.0), index, sentence, hit))
    options.sort(key=lambda o: -o[0])
    chosen: list = []
    for value, index, sentence, hit in options:
        words = set(terms(sentence))
        if all(len(words & set(terms(s))) < 0.55 * len(words) for _, _, s, _ in chosen):
            chosen.append((value, index, sentence, hit))
        if len(chosen) == count:
            break
    chosen.sort(key=lambda o: o[1])
    return [Hit(h.file_id, h.locator, s[:500], v, h.position) for v, _, s, h in chosen]


# --- light entity extraction, categories, names --------------------------------------------------

_MONTH = "(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_PATTERNS = {
    "dates": re.compile(rf"\b(?:\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}[/.]\d{{1,2}}[/.]\d{{2,4}}|\d{{1,2}} {_MONTH}\.? \d{{4}}|{_MONTH}\.? \d{{1,2}},? \d{{4}})\b", re.I),
    "emails": re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
    "amounts": re.compile(r"(?:₹|Rs\.?|INR|\$|USD|€|EUR|£|GBP)\s?\d[\d,]*(?:\.\d+)?", re.I),
    "links": re.compile(r"https?://[^\s<>\")]+"),
}


def entities(text: str) -> dict[str, list[str]]:
    out = {name: list(dict.fromkeys(m.group().strip() for m in pattern.finditer(text)))[:12]
           for name, pattern in _PATTERNS.items()}
    names = Counter(re.findall(r"\b(?:[A-Z][a-z]+ ){1,3}[A-Z][a-z]+\b", text))
    out["names"] = [n for n, c in names.most_common(12) if c > 1 or len(names) < 12]
    return out


_CATEGORIES = {
    "Finance": "invoice receipt payment tax bill amount due bank statement total gst salary payslip balance",
    "Resume": "resume curriculum vitae experience skills education employment objective internship",
    "Legal": "agreement contract party parties clause hereby liability terms warranty law",
    "Study": "chapter lecture assignment exam syllabus university course theorem exercise semester",
    "Research": "abstract introduction method results conclusion references experiment dataset hypothesis",
    "Report": "report summary analysis findings overview objective quarter project milestone",
    "Travel": "flight booking hotel passenger itinerary departure arrival ticket boarding",
    "Health": "patient diagnosis prescription doctor hospital medical dosage clinic",
}


def categorise(text: str, name: str) -> str | None:
    """Suggest a category when the evidence is clear, otherwise say nothing."""
    bag = Counter(terms(text[:60_000] + " " + (name + " ") * 3))
    scores = {c: sum(min(bag[stem(w)], 4) for w in set(words.split())) for c, words in _CATEGORIES.items()}
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    return ranked[0][0] if ranked[0][1] >= 5 and ranked[0][1] > ranked[1][1] else None


def suggest_name(text: str, current: str) -> str | None:
    """A title-like first line becomes a tidy filename."""
    ext = "." + current.rsplit(".", 1)[-1] if "." in current else ""
    for line in text.strip().split("\n")[:12]:
        line = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", " ", line).strip(" .-#*")
        words = line.split()
        if 2 <= len(words) <= 14 and sum(c.isalpha() for c in line) > 0.6 * len(line.replace(" ", "")):
            name = " ".join(words)[:90] + ext
            return name if name.lower() != current.lower() else None
    return None
