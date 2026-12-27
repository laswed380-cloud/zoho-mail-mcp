"""Key terms of a works contract, found in the document, with the page and the words they came from.

This matches wording; it does not understand the contract. Nothing found here is used anywhere
until a person has seen the quote and chosen it, and "not found" never means "not in the contract"."""

from __future__ import annotations

import logging
import re
import zipfile
from bisect import bisect_right
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree

from .loaders import InputError

DOCUMENTS = (".pdf", ".docx", ".txt")
MAX_PAGES = 2000
MAX_XML = 100 * 1024 * 1024
THIN = 40  # a page with fewer characters than this has nothing to read


@dataclass
class Document:
    name: str
    pages: list[str]
    numbered: bool = True  # False where page numbers would be made up (some Word files)
    warnings: list[str] = field(default_factory=list)


@dataclass
class Hit:
    value: object  # Decimal, or words such as "none" and "applies"
    unit: str  # "%", "days", "weeks", "months", "years", "Rs" or ""
    per: str  # "day", "week", "month" for delay damages; the clause for escalation
    strength: int  # 3: the wording is exactly this term's; 1: a figure near the term
    doc: str
    page: int  # 0 when the file has no page numbers
    before: str
    match: str
    after: str


@dataclass
class Term:
    key: str
    label: str
    status: str  # found, blank, elsewhere, mentioned, absent
    choices: list[list[Hit]] = field(default_factory=list)  # one list per different figure, likeliest first
    note: str = ""


@dataclass
class Findings:
    terms: list[Term]
    clauses: list[tuple[str, str, int, int]]  # name, file, first page, pages that mention it (0: none)
    documents: list[tuple[str, int]]  # name, pages
    warnings: list[str]


# Reading the file ------------------------------------------------------------


def _pdf(path: Path, name: str) -> list[str]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - requirements.txt installs it
        raise InputError("The PDF reader is not installed: run Start again with the internet on") from exc
    logging.getLogger("pypdf").setLevel(logging.CRITICAL)  # it reports every odd font
    try:
        reader = PdfReader(path)
        if reader.is_encrypted and not reader.decrypt(""):
            raise InputError(f"{name} is locked with a password. Save an unlocked copy and upload that")
        if len(reader.pages) > MAX_PAGES:
            raise InputError(f"{name} has more than {MAX_PAGES} pages: upload the conditions and schedules on their own")
        pages = []
        for page in reader.pages:
            try:
                pages.append(page.extract_text(extraction_mode="layout") or "")  # keeps a table row together
            except Exception:  # a page the layout reader cannot follow is read the plain way
                try:
                    pages.append(page.extract_text() or "")
                except Exception:
                    pages.append("")
        return pages
    except InputError:
        raise
    except Exception as exc:
        raise InputError(f"{name} could not be read as a PDF ({type(exc).__name__}). Save it as a PDF again, or upload the Word file") from exc


def _docx(path: Path, name: str) -> list[str]:
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(path) as book:
            info = book.getinfo("word/document.xml")
            if info.file_size > MAX_XML:
                raise InputError(f"{name} is too large to read")
            data = book.read(info)
        if b"<!DOCTYPE" in data:  # Word never writes one; a file that has one is not what it says
            raise InputError(f"{name} is not a readable Word file")
        root = ElementTree.fromstring(data)
        parts: list[str] = []

        def walk(node):
            if node.tag == w + "t":
                parts.append(node.text or "")
            elif node.tag == w + "lastRenderedPageBreak" or (node.tag == w + "br" and node.get(w + "type") == "page"):
                parts.append("\f")
            elif node.tag in (w + "tab", w + "br", w + "cr"):
                parts.append(" ")
            for child in node:
                walk(child)
            if node.tag == w + "p":
                parts.append(" ")
            elif node.tag == w + "tc":
                parts.append("| ")

        walk(root)
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, RecursionError) as exc:
        raise InputError(f"{name} is not a readable Word (.docx) file") from exc
    return re.sub(r"\f\s*\f", "\f", "".join(parts)).split("\f")


def read_document(path: Path, name: str = "") -> Document:
    name = name or path.name
    suffix = path.suffix.casefold()
    if suffix == ".pdf":
        document = Document(name, _pdf(path, name))
    elif suffix == ".docx":
        pages = _docx(path, name)
        document = Document(name, pages, numbered=len(pages) > 1)
    elif suffix == ".txt":
        text = path.read_bytes()[:MAX_XML].decode("utf-8", "replace")
        document = Document(name, text.split("\f"), numbered="\f" in text)
    elif suffix == ".doc":
        raise InputError(f"{name} is an old-style Word file. Open it in Word and save it as .docx or PDF")
    else:
        raise InputError(f"{name}: give the contract as a PDF or a Word (.docx) file")
    thin = [i + 1 for i, page in enumerate(document.pages) if len(page.strip()) < THIN]
    if suffix == ".pdf" and len(thin) * 2 > len(document.pages):
        raise InputError(f"{name} looks like a scan: {len(thin)} of its {len(document.pages)} pages have no text, only a picture. "
                         "This tool cannot read pictures of pages. Get the original PDF or Word file, or have it text-recognised (OCR) first")
    if not any(page.strip() for page in document.pages):
        raise InputError(f"{name}: there is no text in it")
    if suffix == ".pdf" and thin:
        listed = ", ".join(map(str, thin[:12])) + (" and more" if len(thin) > 12 else "")
        document.warnings.append(f"{name}: {len(thin)} page(s) have no text to read (page {listed}). Anything on them was not read")
    return document


# Searching -------------------------------------------------------------------

# Drafting notes in blank forms ("[insert percentage, normally 5%]") are not terms of anything.
DRAFTING = re.compile(r"\[[^\[\]]{0,300}?\b(?:insert|normally|note|indicate|delete|specify|choose|if applicable|if not)\b[^\[\]]{0,300}?\]", re.I)
HEDGE = re.compile(r"\b(?:normally|usually|typically|generally|recommended|for example|e.g.|say\s*,|suppose|assum(?:e|ing))", re.I)
# A "%" in the next column is not the sign of the number before it (a clause number, then a blank).
COLUMN_GAP = re.compile(r"(?<=[\d)])(?:[ \t]{3,}|[ \t]*\n\s*)(?=%)")
# The dot in "Rs. 10" does not end a sentence: searches see a copy of the same length without it.
SPELLED_OUT = re.compile(r"(?:(?<=%)|(?<=per cent)|(?<=percent))\s*\([^()]{0,80}?per[ -]?cent[^()]{0,30}?\)", re.I)
ABBREVIATION = re.compile(r"(?<![\w.])(?:Rs|No|Nos|Sl|Cl|viz|vs|Dr|Mr|approx|M/s|i\.e|e\.g|etc)\.", re.I)


class Text:
    """One document as a single line of words that still knows its pages."""

    def __init__(self, document: Document):
        self.document = document
        parts, self.starts, at = [], [], 0
        for page in document.pages:
            flat = DRAFTING.sub(" ", " ".join(COLUMN_GAP.sub(" | ", page).split()))
            self.starts.append(at)
            parts.append(flat)
            at += len(flat) + 1
        self.written = " ".join(parts)  # what is quoted
        searched = ABBREVIATION.sub(lambda m: m.group().replace(".", "·"), self.written)
        self.text = SPELLED_OUT.sub(lambda m: " " * len(m.group()), searched)  # what is searched

    def page(self, offset: int) -> int:
        return bisect_right(self.starts, offset) if self.document.numbered else 0

    def hit(self, value, unit: str, per: str, strength: int, start: int, end: int, anchor: int | None = None) -> Hit:
        left = max(0, min(start, start if anchor is None else max(anchor, start - 260)) - 70)
        right = min(len(self.written), end + 150)
        before, after = self.written[left:start], self.written[end:right]
        if left:
            before = "…" + before.split(" ", 1)[-1]
        if right < len(self.written):
            after = after.rsplit(" ", 1)[0] + "…"
        return Hit(value, unit, per, strength, self.document.name, self.page(start), before, self.written[start:end], after)


NUMBER_WORDS = {"one and a half": "1.5", "one and half": "1.5", "quarter": "0.25", "half": "0.5", "½": "0.5", "¼": "0.25", "one": "1",
                "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
                "eleven": "11", "twelve": "12", "fifteen": "15", "eighteen": "18", "twenty four": "24", "thirty six": "36",
                "forty five": "45", "twenty": "20", "thirty": "30", "sixty": "60", "ninety": "90"}
WORD = "|".join(w.replace(" ", "[ -]") for w in sorted(NUMBER_WORDS, key=len, reverse=True))
NUM = rf"(?:\d\s?/\s?\d{{1,2}}|\d{{1,4}}(?:\.\d+)?|(?<!point )(?:{WORD})(?![a-z]))"
PERCENT = rf"(?<![\w.,/])(?P<n>{NUM})\s*(?:\(\s*[A-Za-z ,.-]{{2,40}}\)\s*)?(?:%|per[ -]?cent(?:age)?\b)"
DURATION = (rf"(?<![\w.,/])(?P<n>{NUM})\s*(?:\([^)]{{0,40}}\)\s*)?(?:calendar |working |consecutive )?"
            r"(?P<u>days?|weeks?|months?|years?)\b")


def number(text: str) -> Decimal:
    text = " ".join(text.lower().replace("-", " ").split())
    if text in NUMBER_WORDS:
        return Decimal(NUMBER_WORDS[text])
    if "/" in text:
        top, bottom = text.split("/")
        return Decimal(top.strip()) / Decimal(bottom.strip()) if int(bottom) else Decimal(0)
    return Decimal(text)


def unit(word: str) -> str:
    return word.lower().rstrip("s") + "s"


def _rx(pattern: str) -> re.Pattern:
    return re.compile(pattern, re.I)


FULL_STOP = re.compile(r"[a-z)%][.;] (?=[A-Z(])")


def _after(t: Text, anchors: re.Pattern, value: re.Pattern, window: int, stop: re.Pattern | None = None, sentence: bool = False):
    """For each mention of the term, the figures that follow it, nearest first: (mention, figure, start, end, between)."""
    for anchor in anchors.finditer(t.text):
        segment = t.text[anchor.end():anchor.end() + window]
        if stop and (cut := stop.search(segment)):
            segment = segment[:cut.start()]
        if sentence and (cut := FULL_STOP.search(segment)):
            segment = segment[:cut.start() + 2]
        for found in value.finditer(segment):
            yield anchor, found, anchor.end() + found.start(), anchor.end() + found.end(), segment[:found.start()]


def _hedged(t: Text, start: int) -> bool:
    return bool(HEDGE.search(t.text[max(0, start - 50):start]))


def _percents(t: Text, anchors, window, low, high, stop=None, reject=None, strong=None):
    """The first believable percentage after each mention."""
    done: set[int] = set()
    for anchor, found, start, end, between in _after(t, anchors, _rx(PERCENT), window, stop, sentence=True):
        if anchor.start() in done or re.search(r"(?:per\s+day\s+of|late\s+fee(?:[^.]|\.(?=\d)){0,60})\s*$", t.text[max(0, anchor.start() - 80):anchor.start()], re.I):
            continue
        value = number(found["n"])
        if not Decimal(low) <= value <= Decimal(high) or _hedged(t, start):
            continue
        if reject and reject(t.text[max(0, start - 70):start], t.text[end:end + 60]):
            continue
        done.add(anchor.start())
        strength = 3 if strong and strong.match(t.text[end:end + 60]) else 2 if len(between) <= 40 else 1
        yield t.hit(value, "%", "", strength, start, end, anchor.start())


PERFORMANCE = _rx(r"(?<!additional )performance\s+(?:bank\s+)?(?:guarantee|security(?!\s+deposit)|bond)s?")
DEPOSIT = _rx(r"security\s+deposit|retention\s+money|retention\s+amount|(?:percentage|amount)\s+of\s+retention")
MOBILISATION = _rx(r"mobili[sz]ation\s+(?:advance|loan)s?|total\s+advance\s+payment|amount\s+of\s+(?:the\s+)?advance\s+payment")
DELAY = _rx(r"delay\s+of\s+each\s+(?:day|week)|each\s+(?:day|week)\s+of\s+delay|liquidated\s+damages|compensation\s+for\s+(?:the\s+)?delay|delay\s+damages|penalty\s+for\s+(?:the\s+)?delay|"
            r"damages\s+for\s+delay|maximum\s+amount\s+of\s+delay|compensation\s+under\s+clause\s*-?\s*2\b|fixing\s+(?:of\s+)?compensation")
DEVIATION = _rx(r"deviation\s+limit|limits?\s+(?:of|for|on)\s+(?:deviation|variation)s?|variation\s+limit|quantity\s+variation\s+limit")
COMPLETION = _rx(r"time\s+allowed(?:\s+for\s+(?:the\s+)?(?:execution|carrying\s+out|completion)(?:\s+of\s+(?:the\s+)?work)?)?|"
                 r"period\s+(?:for|of)\s+completion|completion\s+period|time\s+(?:for|of)\s+completion")
DEFECTS = _rx(r"defects?[ -]+(?:liability|notification|correction)(?:\s+period)?|maintenance\s+period")
ESCALATION = _rx(r"price\s+(?:adjustment|escalation|variation)|escalation|clause\s*-?\s*10\s*-?\s*C[AC]\b")
PAYMENT = _rx(r"interim\s+(?:bills?|payments?)|running\s+(?:account\s+)?bills?")
FINAL = _rx(r"final\s+bill")

NEW_CLAUSE = r"\b(?-i:Clause|CLAUSE)\s*-?\s*\d+\s?[A-Z]?\s+(?-i:(?=[A-Z][a-z]))"
NOT_PERFORMANCE = _rx(r"security\s+deposit|retention|earnest\s+money|mobili[sz]ation|liquidated|compensation|warranty|time\s+allowed|completion\s+period|" + NEW_CLAUSE)
NOT_DEPOSIT = _rx(r"performance\s+(?:bank\s+)?(?:guarantee|security)|earnest\s+money|mobili[sz]ation|liquidated|compensation\s+for|warranty|time\s+allowed|period\s+for\s+completion|" + NEW_CLAUSE)
OF_A_VALUE = _rx(r"\s*of\s+(?:the\s+)?(?:\w+\s+){0,2}(?:tendered|tender|contract|accepted|estimated|agreement|bid|awarded|gross|work|value|amount|running|each|bill)")


def performance(t: Text):
    below = _rx(r"(?:less|more)\s+than\b(?:[^.]|\.(?=\d)){0,45}$|\b(?:below|above|lower\s+than|exceeds?)\b(?:[^.]|\.(?=\d)){0,30}$|\bfrom\s*$")
    changed = _rx(r"\bfrom\s+[\d.]+\s*%(?:[^%]){0,60}\bto\s*$")  # "increase it from 7.5% to 10%": a note to whoever drafts
    deducted = _rx(r"\s*(?:of\s+(?:the\s+)?(?:value|amount)\s+)?from\s+(?:each\s+|the\s+|every\s+)?(?:running|interim|bill)")  # a deposit
    yield from _percents(t, PERFORMANCE, 200, 1, 30, NOT_PERFORMANCE,
                         lambda before, after: bool(below.search(before) or changed.search(before) or deducted.match(after)), OF_A_VALUE)
    for found in _rx(PERCENT + r"\s*of\s+(?:the\s+)?(?:\w+\s+){0,3}(?:price|value|amount|cost)\b(?:[^.%]|\.(?=\d)){0,60}?\bas\s+(?:a\s+|the\s+)?performance\s+(?:guarantee|security)").finditer(t.text):
        if Decimal(1) <= (value := number(found["n"])) <= Decimal(30):
            yield t.hit(value, "%", "", 3, found.start(), found.end("n") + found.group()[len(found["n"]):].find("of"))


A_LIMIT = re.compile(r"(?:maximum\s+(?:of|limit\s+of|up\s*to)|up\s*to(?:\s+a\s+maximum\s+of)?|not\s+exceed(?:ing)?|limited\s+to|limit\s+of|amounts?\s+to|reaches)\s*$", re.I)


def security(t: Text):
    def other(before: str, after: str) -> bool:
        return bool(re.search(r"late\s+fee|earnest", before, re.I) or A_LIMIT.search(before)
                    or re.match(r"\s*per\s+(?:day|week|month|annum)", after, re.I))

    yield from _percents(t, DEPOSIT, 220, "0.5", 15, NOT_DEPOSIT, other, OF_A_VALUE)
    taken = (r"(?:deduct(?:ed)?|retain(?:ed)?|recover(?:ed)?)\b(?:[^.%]|\.(?=\d)){0,60}?" + PERCENT
             + r"(?:[^.]|\.(?=\d)){0,60}?\b(?:as|towards|by\s+way\s+of)\b(?:[^.]|\.(?=\d)){0,140}?(?:security\s+deposit|retention)")
    for found in _rx(taken).finditer(t.text):
        if re.search(r"damages|forfeit|compensation|penalty", found.group(), re.I):
            continue
        if Decimal("0.5") <= (value := number(found["n"])) <= Decimal(15):
            yield t.hit(value, "%", "", 3, found.start("n"), found.start("n") + len(found["n"]) + 1, found.start())


def security_cap(t: Text):
    patterns = (
        (r"(?:till|until)\b(?:[^.]|\.(?=\d)){0,100}?(?:security\s+deposit|retention(?:\s+money)?)(?:[^.%]|\.(?=\d)){0,80}?\b(?:of|amounts?\s+to|reaches|equals?)\s+" + PERCENT, 3),
        (r"(?:maximum|limit)\s+(?:amount\s+)?(?:of\s+)?(?:the\s+)?(?:retention(?:\s+money)?|security\s+deposit)\b(?:[^.%]|\.(?=\d)){0,40}?\b(?:not\s+exceed|shall\s+be|is|of)\s+" + PERCENT, 3),
        (r"(?:limit|maximum|ceiling)\s+(?:of\s+)?(?:the\s+)?(?:retention(?:\s+money)?|security\s+deposit)\b(?:[^.%]|\.(?=\d)){0,60}?" + PERCENT, 3),
        (r"(?:security\s+deposit|retention)\b(?:[^.]|\.(?=\d)){0,130}?(?:maximum\s+(?:up\s*to|of|limit of)|up\s*to\s+a\s+maximum\s+of|subject\s+to\s+a\s+maximum\s+of|limited\s+to)\s*" + PERCENT, 2),
    )
    for pattern, strength in patterns:
        for found in _rx(pattern).finditer(t.text):
            value = number(found["n"])
            if Decimal("0.5") <= value <= Decimal(15) and not _hedged(t, found.start("n")):
                yield t.hit(value, "%", "", strength, found.start("n"), found.end(), found.start())


def advance(t: Text):
    none = _rx(r"no\s+(?:interest[ -]free\s+)?mobili[sz]ation\s+advance\s+(?:shall|will|is)\s+(?:be\s+)?(?:paid|given|granted|payable|admissible|allowed)|"
               r"mobili[sz]ation\s+advance\s*[:\-–]?\s*(?:nil\b|not\s+(?:ap+l?i?cable|payable|admissible|allowed|given))")
    for found in none.finditer(t.text):
        yield t.hit("none", "", "", 3, found.start(), found.end())
    for found in _rx(r"(?:equal\s+to|not\s+exceeding|up\s*to)\s+" + PERCENT + r"(?:[^.]|\.(?=\d)){0,100}?\bmobili[sz]ation\b").finditer(t.text):
        if Decimal(1) <= (value := number(found["n"])) <= Decimal(30):
            yield t.hit(value, "%", "", 3, found.start("n"), found.start("n") + len(found["n"]) + 1, found.start())
    done: set[int] = set()
    for anchor, found, start, end, between in _after(t, MOBILISATION, _rx(PERCENT), 200, _rx(r"security|performance|retention|liquidated")):
        value = number(found["n"])
        if anchor.start() in done or not Decimal(1) <= value <= Decimal(30) or _hedged(t, start):
            continue
        if (re.search(r"interest|recover|deduct|adjust|repa|first|second|instal|\bnot\s+ap|\bnil\b|clause\s*-?\s*\d+[^:]{0,12}:", between, re.I)
                or re.match(r"\s*per\s+annum", t.text[end:end + 20], re.I)):
            continue
        done.add(anchor.start())
        limit = re.search(r"not\s+exceeding|up\s*to|maximum|limited\s+to", between, re.I)
        yield t.hit(value, "%", "", 3 if limit else 2 if len(between) <= 40 else 1, start, end, anchor.start())


def advance_recovery(t: Text):
    taken = _rx(r"(?:recover\w*|deduct\w*|adjust\w*|amorti[sz]\w*|repaid|repayment)\b(?:[^.]|\.(?=\d)){0,140}?(?:@|at\s+(?:the\s+)?rate\s+of)\s*" + PERCENT)
    for anchor in MOBILISATION.finditer(t.text):
        if found := taken.search(t.text, anchor.end(), anchor.end() + 700):
            value = number(found["n"])
            if 1 <= value <= 100 and not re.search(r"interest|per\s+annum", found.group(), re.I):
                yield t.hit(value, "%", "", 2, found.start("n"), found.end(), found.start())


RATE = PERCENT + r"(?P<mid>(?:[^.%]|\.(?=\d)){0,80}?)\b(?:per|for\s+each|for\s+every|each|every|of\s+each)\s+(?P<per>day|week|month)\b"
MOST = {"day": Decimal(1), "week": Decimal(5), "month": Decimal(15)}


def delay(t: Text):
    mentions = [m.start() for m in DELAY.finditer(t.text)]
    for found in _rx(RATE).finditer(t.text):
        start, value, per = found.start(), number(found["n"]), found["per"].lower()
        before, after = t.text[max(0, start - 70):start], t.text[found.end():found.end() + 40]
        if (re.search(r"late\s+fee|interest", before, re.I) or re.search(r"performance\s+guarantee", found["mid"] + after[:30], re.I)
                or re.search(r"maintenance|monthly\s+payment", found["mid"], re.I)):
            continue
        if not 0 < value <= MOST[per] or _hedged(t, start):
            continue
        of_delay = re.match(r"\s*(?:\w+\s+){0,3}(?:of\s+)?delay", after, re.I) or re.search(r"\bdelay\b", found["mid"], re.I)
        near = any(-400 <= start - at <= 450 for at in mentions)
        if of_delay or near:
            yield t.hit(value, "%", per, 3 if of_delay and near else 2, start, found.end())
    money = _rx(r"(?:Rs[.·]?|INR|₹)\s*(?P<n>\d[\d,]*)(?:\s*/-)?(?:[^.]|\.(?=\d)){0,50}?\bper\s+(?P<per>day|week)\b")
    for anchor in DELAY.finditer(t.text):
        if found := money.search(t.text, anchor.end(), anchor.end() + 160):
            yield t.hit(Decimal(found["n"].replace(",", "")), "Rs", found["per"].lower(), 1, found.start(), found.end(), anchor.start())


def delay_cap(t: Text):
    cap = _rx(r"(?:not\s+exceed(?:ing)?|maximum(?:\s+(?:limit|amount))?(?:\s+of)?|subject\s+to(?:\s+a)?(?:\s+(?:maximum|ceiling))?(?:\s+of)?|"
              r"limited\s+to|up\s*to|ceiling\s+of|max\.?)\s*[:\-]?\s*" + PERCENT)
    mentions = [m.start() for m in DELAY.finditer(t.text)]
    total = _rx(r"(?:total|aggregate)\s+(?:amount\s+of\s+)?(?:the\s+)?(?:delay\s+|liquidated\s+)?damages")
    mentions += [m.start() for m in total.finditer(t.text)]
    for found in cap.finditer(t.text):
        value = number(found["n"])
        if not Decimal(1) <= value <= Decimal(25) or _hedged(t, found.start()):
            continue
        if re.match(r"\s*(?:\([^)]*\)\s*)?(?:maximum\s+)?(?:per|for\s+each|each)\s+(?:day|week|month)", t.text[found.end():found.end() + 40], re.I):
            continue  # a rate, not a limit
        if re.search(r"(?:payable|paid)\s+by\s+the\s+(?:authority|employer|owner|department)", t.text[max(0, found.start() - 250):found.end() + 250], re.I):
            continue  # what the client pays the contractor
        before = t.text[max(0, found.start() - 160):found.start()]
        kept = [m.start() for m in re.finditer(r"security\s+deposit|retention", before, re.I)]
        late = [m.start() for m in re.finditer(r"delay|damages|compensation|penalty", before, re.I)]
        if kept and (not late or late[-1] < kept[-1]):
            continue
        gaps = [found.start() - at for at in mentions if -200 <= found.start() - at <= 500]
        if gaps:
            yield t.hit(value, "%", "", 3 if min(map(abs, gaps)) <= 200 else 2, found.start("n"), found.end(), found.start())


def completion(t: Text):
    appointed = _rx(r"(?<![\w.])(?P<n>\d{2,4})(?:st|nd|rd|th)?\s*(?:\([^)]{0,60}\)\s*)?day\]?\s+from\s+the\s+(?:appointed\s+date|date\s+of\s+(?:commencement|start))"
                    r"(?:[^.]|\.(?=\d)){0,80}?\bcompletion")
    for found in appointed.finditer(t.text):
        yield t.hit(number(found["n"]), "days", "", 3, found.start("n"), found.end())
    within = _rx(r"\bworks?\s+(?:is|are|shall)\s+(?:to\s+)?be\s+completed\b(?:[^.]|\.(?=\d)){0,60}?\bwithin\s+" + DURATION
                 + r"(?:[^.]|\.(?=\d)){0,20}?\b(?:from|of)\s+(?:the\s+)?(?:date\s+of\s+)?(?:commencement|start|work\s+order|award|letter|issue)")
    for found in within.finditer(t.text):
        value, kind = number(found["n"]), unit(found["u"])
        if 1 <= value <= {"days": 3650, "weeks": 520, "months": 120, "years": 10}[kind]:
            yield t.hit(value, kind, "", 3, found.start("n"), found.end("u"), found.start())
    done: set[int] = set()
    for anchor, found, start, end, between in _after(t, COMPLETION, _rx(DURATION), 90, sentence=True):
        if anchor.start() in done or re.search(r"submi|extension|beyond|security|guarantee|\b(?:or|plus|exceed\w*|within|more|less|after|before|up\s*to)\b|1/8|eighth", between, re.I):
            continue
        value, kind = number(found["n"]), unit(found["u"])
        if not 1 <= value <= {"days": 3650, "weeks": 520, "months": 120, "years": 10}[kind]:
            continue
        done.add(anchor.start())
        yield t.hit(value, kind, "", 3 if len(between.strip(" :-–")) <= 25 else 2, start, end, anchor.start())


def deviation(t: Text):
    yield from _percents(t, DEVIATION, 220, 1, 300, _rx(r"escalation|10\s*-?\s*C[AC]\b|security|performance"))
    over = _rx(r"up\s*to\s+" + PERCENT + r"\s*(?:over|above|beyond|in\s+excess\s+of)\s+(?:the\s+)?(?:agreed|BOQ|tendered|contract|estimated|original)\s+quantit")
    for found in over.finditer(t.text):
        if 1 <= (value := number(found["n"])) <= 300:
            yield t.hit(value, "%", "", 3, found.start("n"), found.end())


QUESTION = re.compile(r"clause\s*-?\s*10\s*-?\s*C[AC]\b|(?:to\s+be|shall\s+be|whether)\s+applicable(?:\s+or\s+not)?|whether\s+applicable", re.I)
ANSWER = re.compile(r"\b(?:not\s+applicable|not\s+to\s+be\s+applied|yes\b|applicable\b|nil\b|no\b(?!\.))|\bn\.a\.", re.I)


def escalation(t: Text):
    clause = _rx(r"clause\s*-?\s*10\s*-?\s*(?P<c>C[AC])\b")
    for found in clause.finditer(t.text):
        if re.search(r"\b(?:where|if|when|in\s+case|unless|provisions\s+of)\b(?:[^.]|\.(?=\d)){0,40}$", t.text[max(0, found.start() - 60):found.start()], re.I):
            continue  # "where clause 10CC applies" sets a rule, it does not say that it does
        segment = t.text[found.end():found.end() + 160]
        if cut := re.search(r"clause\s*-?\s*10\s*-?\s*C(?!" + found["c"][1:] + r")[AC]\b", segment, re.I):
            segment = segment[:cut.start()]
        # "Clause 10CC to be applicable in contracts over ... Not Applicable": the question is not the answer.
        blanked = QUESTION.sub(lambda m: " " * len(m.group()), segment)
        if re.search(r"applicable\s*/\s*not\s+applicable|yes\s*/\s*no\b", segment[:80], re.I):
            continue
        if answer := ANSWER.search(blanked[:120]):
            word = answer.group().lower()
            says = "applies" if word.startswith(("yes", "applicable")) else "does not apply"
            which = f"clause 10{found['c'].upper()}"
            if says == "applies" and (long := re.search(r"exceeding\s+(\d+)\s+months", segment, re.I)):
                which += f", only if the work runs over {long[1]} months"
            yield t.hit(says, "", which, 3, found.start(), found.end() + answer.end())
    never = _rx(r"(?:no|without\s+any)\s+(?:price\s+)?escalation\b|price\s+(?:adjustment|escalation|variation)\b(?:[^.]|\.(?=\d)){0,60}?\bnot\s+(?:be\s+)?"
                r"(?:applicable|admissible|payable|allowed|paid)\b(?!\s+(?:to|for|on)\s+(?:any\s+|such\s+|the\s+)?(?:extra|variation|substitut|deviat|additional|new))|rates?\b(?:[^.]|\.(?=\d)){0,30}?\b(?:shall|will)\s+(?:remain\s+)?(?:firm and fixed|firm|fixed)\b(?:[^.]|\.(?=\d)){0,60}?\b(?:escalation|completion|contract)")
    for found in never.finditer(t.text):
        yield t.hit("does not apply", "", "", 2, found.start(), found.end())
    stated = (r"price\s+(?:adjustment|escalation|variation)(?:\s+clause)?\s*(?:[:\-–]\s*not\s+applicable|(?:is\s+)?no\b(?!\.))")
    for found in _rx(stated).finditer(t.text):  # a line in the contract's own data: it outranks the standard wording
        yield t.hit("does not apply", "", "", 3, found.start(), found.end())
    applies = _rx(r"(?:price\s+adjustment|\bescalation(?!\s+compensation))\b(?:[^.]|\.(?=\d)){0,60}?\b(?:shall\s+be\s+(?:applicable|payable)|is\s+(?:applicable|payable)|applicable\s*[:\-]\s*yes)")
    for found in applies.finditer(t.text):
        before = t.text[max(0, found.start() - 50):found.start()]
        if not re.search(r"\b(?:no|not|without)\s+(?:price\s+)?$|\b(?:which|where|if|when|whether|unless)\b(?:[^.]|\.(?=\d))*$", before, re.I):
            yield t.hit("applies", "", "", 2, found.start(), found.end())
    long_work = _rx(r"(?:price\s+adjustment|escalation)(?:[^%]){0,90}?\bapplicable\s+(?:for|to|in)\s+(?:the\s+)?(?:works?|contracts?)\b(?:[^.]|\.(?=\d)){0,80}?"
                    r"\b(?:more\s+than|exceeding|over|above)\s+(?P<n>\d+)\s*(?:\([^)]*\)\s*)?months")
    for found in long_work.finditer(t.text):
        yield t.hit("applies", "", f"only if the work runs over {found['n']} months", 2, found.start(), found.end())


def _months(value: Decimal, kind: str) -> bool:
    return {"days": 30 <= value <= 3650, "weeks": 4 <= value <= 520, "months": 1 <= value <= 120, "years": 1 <= value <= 10}[kind]


def defects(t: Text):
    done: set[int] = set()
    for anchor, found, start, end, between in _after(t, DEFECTS, _rx(DURATION), 110, sentence=True):
        if anchor.start() in done or re.search(r"expiry\s+of\s+(?:the\s+)?$", t.text[max(0, anchor.start() - 20):anchor.start()], re.I):
            continue  # "five years after the maintenance period" is a guarantee for one trade
        value, kind = number(found["n"]), unit(found["u"])
        if not _months(value, kind) or re.search(r"guarantee|warrant|after\s+expiry|valid|\+|\bplus\b", between, re.I):
            continue
        done.add(anchor.start())
        yield t.hit(value, kind, "", 3 if len(between.strip(" :-–")) <= 25 else 2, start, end, anchor.start())
    by_kind = _rx(DURATION + r"\s+from\s+the\s+date\s+of\s+completion\s+in\s+(?:the\s+)?case\s+of")
    for found in by_kind.finditer(t.text):
        value, kind = number(found["n"]), unit(found["u"])
        if kind in ("months", "years") and _months(value, kind):
            yield t.hit(value, kind, "", 2, found.start("n"), found.end())
    for found in _rx(r"\bwarranty(?:\s+period)?\s*[:\-–]\s*" + DURATION).finditer(t.text):
        value, kind = number(found["n"]), unit(found["u"])
        if _months(value, kind):
            yield t.hit(value, kind, "", 1, found.start("n"), found.end("u"), found.start())
    for pattern in (DURATION + r"\s+(?:defects?[ -]+liability|maintenance)\s+period",
                    r"\b(?:defect|shrinkage|fault)s?\b(?:[^.]|\.(?=\d)){0,160}?\bwithin\s+" + DURATION + r"(?:[^.]|\.(?=\d)){0,200}?\bcompletion\b"):
        for found in _rx(pattern).finditer(t.text):
            value, kind = number(found["n"]), unit(found["u"])
            if _months(value, kind):
                yield t.hit(value, kind, "", 3, found.start("n"), found.end("u"), found.start())


def _struck(t: Text, end: int) -> bool:
    return bool(re.match(r"(?:[^.]|\.(?=\d)){0,220}\.?\s*\(\s*not\s+applicable\s*\)", t.text[end:end + 300], re.I))


def payment(t: Text):
    others = re.compile(r"associat|sub[ -]?contract|labour|worker|wage|interest|compensation|recover|final\s+(?:bill|payment|certificate)", re.I)
    patterns = (
        r"\b(?:payment|paid|pay)\b(?:[^.]|\.(?=\d)){0,140}?\bwithin\s+" + DURATION + r"(?:[^.]|\.(?=\d)){0,50}?\b(?:of|from|after)\b(?:[^.]|\.(?=\d)){0,60}?\b(?:submission|receipt|certification|certificate|presentation|submitting)",
        r"\bwithin\s+" + DURATION + r"(?:[^.]|\.(?=\d)){0,30}?\b(?:of|from|after)\b(?:[^.]|\.(?=\d)){0,60}?\b(?:bill|invoice|certificate|statement)s?\b(?:[^.]|\.(?=\d)){0,60}?\b(?:paid|payment\s+shall)",
    )
    for pattern in patterns:
        for found in _rx(pattern).finditer(t.text):
            value, kind = number(found["n"]), unit(found["u"])
            around = t.text[max(0, found.start() - 90):found.end()]
            about = PAYMENT.search(t.text, max(0, found.start() - 400), found.end() + 200) or re.search(r"\bbill\b|invoice", around, re.I)
            if kind == "days" and 1 <= value <= 180 and about and not others.search(around) and not _struck(t, found.end()):
                yield t.hit(value, kind, "", 2, found.start("n"), found.end("u"), found.start())


def final_bill(t: Text):
    for pattern in (r"final\s+bill\b(?:[^.]|\.(?=\d)){0,200}?\bwithin\s+" + DURATION,
                    r"\bwithin\s+" + DURATION + r"(?:[^.]|\.(?=\d)){0,80}?\b(?:submit|pay|paid)(?:[^.]|\.(?=\d)){0,40}?\bfinal\s+bill"):
        for found in _rx(pattern).finditer(t.text):
            value, kind = number(found["n"]), unit(found["u"])
            if re.search(r"date\s+of\s+payment\s+of", found.group(), re.I) or _struck(t, found.end()):
                continue  # something else that runs from the final payment
            if (kind == "months" and 1 <= value <= 24) or (kind == "days" and 7 <= value <= 730):
                yield t.hit(value, kind, "", 2, found.start("n"), found.end("u"), found.start())


TERMS = (
    ("performance", "Performance guarantee the contractor gives", performance, PERFORMANCE),
    ("security", "Security deposit / retention taken from bills", security, DEPOSIT),
    ("security_cap", "Limit on the security deposit / retention", security_cap, DEPOSIT),
    ("advance", "Mobilisation advance", advance, MOBILISATION),
    ("advance_recovery", "Advance taken back from each bill", advance_recovery, MOBILISATION),
    ("delay", "Delay damages (compensation for delay)", delay, DELAY),
    ("delay_cap", "Limit on delay damages", delay_cap, DELAY),
    ("completion", "Time allowed for the work", completion, COMPLETION),
    ("deviation", "Deviation limit (extra quantity at agreement rates)", deviation, DEVIATION),
    ("escalation", "Price escalation", escalation, ESCALATION),
    ("defects", "Defects liability (or warranty) period", defects, DEFECTS),
    ("payment", "Interim bills to be paid within", payment, PAYMENT),
    ("final_bill", "Time limit for the final bill (to submit or to pay it)", final_bill, FINAL),
)

CLAUSES = (
    ("Extension of time", r"extension\s+of\s+(?:the\s+)?time"),
    ("Changes to the work (variations)", r"variation\s+order|deviations?\b|extra\s+items?\b"),
    ("Measurement of work", r"measurement\s+books?|computeri[sz]ed\s+MB|\be-?MB\b|method\s+of\s+measurement|record(?:ed)?\s+measurements?|"
                            r"measurements?\s+(?:of\s+work|shall|will\s+be)"),
    ("Testing of materials and work", r"test(?:s|ing)?\s+(?:of|on)\s+(?:materials|work|concrete|completion)|material\s+testing|inspection\s+and\s+testing|"
                                      r"quality\s+(?:assurance|control)"),
    ("Ending the contract", r"terminat|rescind|determination\s+of\s+(?:the\s+)?contract|determine\s+the\s+contract"),
    ("Disputes and arbitration", r"arbitrat|dispute\s+(?:resolution|redressal|board)|settlement\s+of\s+disputes"),
    ("Events beyond control (force majeure)", r"force\s+majeure|act\s+of\s+god|exceptional\s+events?"),
    ("Insurance", r"insurance\s+(?:policy|policies|cover)|all[ -]risk\s+polic|shall\s+insure|third[ -]party\s+insurance"),
    ("Taxes and duties (GST)", r"\bGST\b|goods\s+and\s+services?\s+tax|taxes\s+and\s+duties|\bVAT\b"),
    ("Labour laws (EPF, ESI, wages)", r"minimum\s+wages|\bEPF\b|\bESIC?\b|labour\s+laws?"),
    ("Safety", r"safety\s+(?:code|rules|requirements|provisions|measures|precautions|norms|equipment)|health\s+and\s+safety"),
)

ELSEWHERE = _rx(r"(?:as\s+)?(?:specified|stated|indicated|mentioned|given|defined|stipulated|provided|per)\s+(?:in\s+)?(?:the\s+)?"
                r"(?:schedule(?!\s+of\s+(?:quantit|rates|items|prices))\s*['‘’\"]?\s*[A-F]?['’\"]?|contract\s+data|appendix(?:\s+to\s+(?:tender|bid))?|particular\s+conditions|special\s+conditions|"
                r"NIT\b|tender\s+(?:notice|document)|data\s+sheet)|schedule\s*['‘’\"]\s*[A-F]\s*['’\"]")
# A "%" with no figure before it, or a ruled or dotted space where a figure should be.
BLANK = _rx(r"(?<![\d.)\]\s])\s*%|(?:_{2,}|\[\s*\]|\.{5,}|…{2,})\s*(?:%|per\s?cent|days\b|months\b|weeks\b|years\b)")
NOT_CHOSEN = _rx(r"applicable\s*/\s*not\s+applicable|yes\s*/\s*no\b")


def _without_figure(anchors: re.Pattern, texts: list[Text], blanks: re.Pattern) -> tuple[str, str]:
    """Why no figure was read, from what stands next to the term."""
    elsewhere = blank = mentioned = None
    for t in texts:
        for anchor in anchors.finditer(t.text):
            page = t.page(anchor.start())
            where = f"{t.document.name}, page {page}" if page else t.document.name
            segment = t.text[anchor.end():anchor.end() + 170]
            if cut := FULL_STOP.search(segment):  # the next sentence is about something else
                segment = segment[:cut.start() + 2]
            mentioned = mentioned or where
            if not elsewhere and (found := ELSEWHERE.search(segment)):
                elsewhere = f"{where}: “{found.group().strip()}”"
            if not blank and blanks.search(segment[:110]):
                blank = where
    if blank:
        return "blank", f"Left blank in {blank}"
    if elsewhere:
        return "elsewhere", f"Set elsewhere ({elsewhere}). If that is another document, add it"
    if mentioned:
        return "mentioned", f"Mentioned ({mentioned}), but no figure was read there. Look, or add the general conditions of contract"
    return "absent", "No mention found"


def find(documents: list[Document]) -> Findings:
    texts = [Text(d) for d in documents]
    terms = []
    for key, label, finder, anchors in TERMS:
        best: dict[tuple, Hit] = {}
        for t in texts:
            for hit in finder(t):
                where = (hit.doc, hit.page, hit.value, hit.unit, hit.per)
                if where not in best or hit.strength > best[where].strength:
                    best[where] = hit
        groups: dict[tuple, list[Hit]] = {}
        for hit in best.values():
            groups.setdefault((hit.value, hit.unit, hit.per), []).append(hit)
        choices = [sorted(group, key=lambda h: (-h.strength, h.doc, h.page)) for group in groups.values()]
        choices.sort(key=lambda g: (-g[0].strength, -len(g), g[0].page))
        if choices:
            terms.append(Term(key, label, "found", choices))
        else:
            status, note = _without_figure(anchors, texts, NOT_CHOSEN if key == "escalation" else BLANK)
            terms.append(Term(key, label, status, note=note))
    clauses = []
    for name, pattern in CLAUSES:
        where = ("", 0, 0)
        for t in texts:
            offsets = [m.start() for m in _rx(pattern).finditer(t.text)]
            if offsets:
                pages = {t.page(o) for o in offsets}
                where = where if where[2] else (t.document.name, t.page(offsets[0]), 0)
                where = (where[0], where[1], where[2] + len(pages))
        clauses.append((name, *where))
    return Findings(terms, clauses, [(d.name, len(d.pages) if d.numbered else 0) for d in documents],
                    [w for d in documents for w in d.warnings])


# Saying what was found -------------------------------------------------------


def plain_number(value: Decimal) -> str:
    text = f"{value:,.4f}".rstrip("0").rstrip(".")
    return text or "0"


def says(hit: Hit) -> str:
    """The figure as a person would say it."""
    if isinstance(hit.value, str):
        return f"{hit.value.capitalize()}" + (f" ({hit.per})" if hit.per else "")
    if hit.unit == "%":
        return f"{plain_number(hit.value)}%" + (f" per {hit.per}" if hit.per else "")
    if hit.unit == "Rs":
        return f"Rs. {plain_number(hit.value)} per {hit.per}"
    word = hit.unit[:-1] if hit.value == 1 else hit.unit
    return f"{plain_number(hit.value)} {word}"


def per_week(hit: Hit) -> Decimal | None:
    """A delay rate as the bill check counts it: percent of the contract value per week."""
    if hit.unit != "%" or hit.per not in ("day", "week", "month"):
        return None
    factor = {"day": Decimal(7), "week": Decimal(1), "month": Decimal(7) / Decimal(30)}[hit.per]
    return (hit.value * factor).quantize(Decimal("0.0001"))


def for_the_bill_check(findings: Findings) -> list[tuple[str, str, str, str, bool]]:
    """(setting, value, what it is, a caution, ticked to start with) for the terms the bill check works with."""
    top = {t.key: t.choices[0][0] for t in findings.terms if t.choices}
    several = {t.key for t in findings.terms if len(t.choices) > 1}
    out = []

    def add(key: str, setting: str, value, label: str, caution: str = "", ticked: bool = True):
        if key in several:
            caution = f"The documents give more than one figure: read them first. {caution}".strip()
            ticked = False
        out.append((setting, plain_number(value).replace(",", ""), label, caution, ticked))

    if (hit := top.get("security")) and hit.unit == "%":
        add("security", "retention_pct", hit.value, "Retention taken from each bill, %")
    if hit := top.get("advance_recovery"):
        add("advance_recovery", "advance_recovery_pct", hit.value, "Advance recovered from each bill, %", "Put the amount actually paid in the bill check.")
    if hit := top.get("security_cap"):
        add("security_cap", "retention_cap_pct", hit.value, "Retention limit, % of contract value")
    if (hit := top.get("delay")) and (weekly := per_week(hit)) is not None:
        add("delay", "ld_pct_per_week", weekly, "Delay damages, % of contract value per week",
            f"The contract says {says(hit)}." + ("" if hit.per == "week" else " Converted to a week."))
    if hit := top.get("delay_cap"):
        add("delay_cap", "ld_cap_pct", hit.value, "Delay damages limit, %")
    if hit := top.get("deviation"):
        add("deviation", "variation_tolerance_pct", hit.value, "Quantity allowed above the BOQ before it is flagged, %",
            "A deviation limit usually says at what rate extra work is paid, not that no order is needed. Tick only if extra "
            "quantity needs no order up to this.", ticked=False)
    return out
