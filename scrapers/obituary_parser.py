"""Obituary survivor parser (T144).

Extracts family structure from obituary/memorial text: the deceased,
survivors with their stated relationship to the deceased, people who
preceded the deceased in death, survivor locations, and inferred
links (married-name maiden inference, grandchild parentage by
surname). Deterministic grammar first; a small local-LLM fallback
runs only when a survivor section exists but the grammar finds no
names, and every LLM name must appear verbatim in the source text or
it is dropped.

Every extracted fact carries the exact cited text span it came from.
Relationships are labeled ``stated`` (the text says it) or
``inferred`` (derived by surname/age logic) so downstream review can
tell them apart. Relatives created from this data are family members
(unrestricted) under the 2026-12-01 policy; inferred edges are
flagged for investigator review.

Example (Mat, 2026-12-01): "James Doe died ... survived by his son
Jon Doe, daughter Jane Smith, and 2 grandsons, Timmy Doe and Eric
Smith" yields Jon (son), Jane (daughter, maiden name Doe inferred),
Timmy (grandson; parent Jon inferred by surname), Eric (grandson;
parent Jane inferred by surname). Relative to POI Jon Doe: Jane is
his sister, Timmy his son, Eric his nephew.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

RELATIONSHIP_WORDS = {
    "son": "son",
    "daughter": "daughter",
    "child": "child",
    "children": "child",
    "wife": "spouse",
    "husband": "spouse",
    "spouse": "spouse",
    "partner": "spouse",
    "fiancé": "spouse",
    "fiance": "spouse",
    "fiancée": "spouse",
    "fiancee": "spouse",
    "brother": "sibling",
    "sister": "sibling",
    "sibling": "sibling",
    "siblings": "sibling",
    "mother": "parent",
    "father": "parent",
    "parent": "parent",
    "parents": "parent",
    "grandson": "grandchild",
    "granddaughter": "grandchild",
    "grandchild": "grandchild",
    "grandchildren": "grandchild",
    "grandmother": "grandparent",
    "grandfather": "grandparent",
    "grandparent": "grandparent",
    "nephew": "nephew_niece",
    "niece": "nephew_niece",
    "son-in-law": "child_in_law",
    "daughter-in-law": "child_in_law",
    "brother-in-law": "sibling_in_law",
    "sister-in-law": "sibling_in_law",
    "stepson": "stepchild",
    "step-son": "stepchild",
    "stepdaughter": "stepchild",
    "step-daughter": "stepchild",
    "stepbrother": "stepsibling",
    "step-brother": "stepsibling",
    "stepsister": "stepsibling",
    "step-sister": "stepsibling",
    "stepmother": "stepparent",
    "stepfather": "stepparent",
    "aunt": "aunt_uncle",
    "uncle": "aunt_uncle",
    "cousin": "cousin",
}

# Inverse labels: relationship of A to B -> relationship of B to A.
INVERSE = {
    "son": "parent",
    "daughter": "parent",
    "child": "parent",
    "parent": "child",
    "spouse": "spouse",
    "sibling": "sibling",
    "grandchild": "grandparent",
    "grandparent": "grandchild",
    "nephew_niece": "aunt_uncle",
    "aunt_uncle": "nephew_niece",
    "child_in_law": "parent_in_law",
    "sibling_in_law": "sibling_in_law",
    "stepchild": "stepparent",
    "stepsibling": "stepsibling",
    "stepparent": "stepchild",
    "cousin": "cousin",
}

NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}

SURVIVOR_MARKERS = [
    "is survived by",
    "survived by",
    "leaves behind",
    "leaving behind",
    "left to cherish",
    "survivors include",
    "surviving are",
    "he leaves",
    "she leaves",
]

PREDECEASED_MARKERS = [
    "preceded in death by",
    "predeceased by",
    "was preceded by",
    "preceded by",
]

SECTION_ENDERS = [
    "preceded in death",
    "in lieu of",
    "funeral service",
    "visitation",
    "burial will",
    "interment",
    "memorial service",
    "arrangements",
    "donations",
    "condolences",
    "online condolences",
]

US_STATES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
    "california": "CA", "colorado": "CO", "connecticut": "CT",
    "delaware": "DE", "florida": "FL", "georgia": "GA", "hawaii": "HI",
    "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA",
    "kansas": "KS", "kentucky": "KY", "louisiana": "LA", "maine": "ME",
    "maryland": "MD", "massachusetts": "MA", "michigan": "MI",
    "minnesota": "MN", "mississippi": "MS", "missouri": "MO",
    "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM",
    "new york": "NY", "north carolina": "NC", "north dakota": "ND",
    "ohio": "OH", "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA",
    "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT",
    "virginia": "VA", "washington": "WA", "west virginia": "WV",
    "wisconsin": "WI", "wyoming": "WY",
}

_NAME_TOKEN = r"(?:[A-Z]\.|[A-Z][a-z]+(?:['’-][a-z]+)*)"
NAME_RE = re.compile(
    rf"\b({_NAME_TOKEN}(?:\s+{_NAME_TOKEN}){{1,3}})"
    r"(?:\s*,\s*(Jr\.|Sr\.|II|III|IV))?"
)
MONTHS = {
    "january": "01", "february": "02", "march": "03", "april": "04",
    "may": "05", "june": "06", "july": "07", "august": "08",
    "september": "09", "october": "10", "november": "11", "december": "12",
}


def _clean(text: str) -> str:
    """Collapse whitespace and strip HTML-ish markup from obituary text."""
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = text.replace("\u00a0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _surname(name: str) -> str:
    """Return the last name token of a full name, lowercased."""
    parts = [p for p in re.split(r"\s+", name.strip()) if p]
    parts = [p for p in parts if p.lower().rstrip(".") not in ("jr", "sr", "ii", "iii", "iv")]
    return parts[-1].lower().strip(".,") if parts else ""


def _parse_date(text: str) -> Optional[str]:
    """Extract an ISO date (YYYY-MM-DD) from a date phrase, if present."""
    m = re.search(
        r"(January|February|March|April|May|June|July|August|September|"
        r"October|November|December)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})",
        text, re.IGNORECASE,
    )
    if m:
        month = MONTHS[m.group(1).lower()]
        return f"{m.group(3)}-{month}-{int(m.group(2)):02d}"
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if m:
        return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    return None


def extract_deceased(text: str, hint: Optional[str] = None) -> Dict[str, Any]:
    """Extract deceased name, death date/place, and age from obituary text.

    Args:
        text: Cleaned obituary text.
        hint: Known deceased name from the source (memorial title).

    Returns:
        Dict with name, death_date, death_place, age (any may be None).
    """
    deceased: Dict[str, Any] = {
        "name": hint, "death_date": None, "death_place": None, "age": None,
    }
    if not deceased["name"]:
        # Leading name followed (within the first sentence) by a death
        # verb, an age, or a residence phrase: "James Doe, age 81, of
        # Terre Haute, Indiana, passed away ..." / "Robert A. Miller,
        # 74, passed away ...".
        m = NAME_RE.match(text)
        if m:
            window = text[m.end():m.end() + 160].lower()
            if any(v in window for v in (
                "passed away", "died", "passed", "departed", "age ",
                "of ", "entered into rest",
            )):
                name = m.group(1).strip()
                if m.group(2):
                    name = f"{name} {m.group(2)}"
                deceased["name"] = name
        if not deceased["name"]:
            m = re.search(
                r"([A-Z][a-zA-Z'’.-]+(?:\s+[A-Z]\.?)?"
                r"(?:\s+[A-Z][a-zA-Z'’.-]+){1,3})"
                r"(?:\s*,\s*(?:age\s*)?\d{1,3})?[^.]{0,80}?"
                r"(?:passed away|died|departed this life)",
                text,
            )
            if m:
                deceased["name"] = m.group(1).strip()
    m = re.search(
        r"(?:passed away|died|departed this life|entered into rest)"
        r"(?:\s+peacefully)?(?:\s+on|\s+at)?\s+"
        r"((?:January|February|March|April|May|June|July|August|September|"
        r"October|November|December)\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4})",
        text, re.IGNORECASE,
    )
    if m:
        deceased["death_date"] = _parse_date(m.group(1))
    m = re.search(r"\bage\s+(\d{1,3})\b", text, re.IGNORECASE)
    if m:
        deceased["age"] = int(m.group(1))
    m = re.search(
        r"(?:passed away|died)(?:[^.]*?)\bat\s+([A-Z][^,.]{2,60}?(?:Hospital|"
        r"Medical Center|Hospice|Nursing|Care Center|home))",
        text, re.IGNORECASE,
    )
    if m:
        deceased["death_place"] = m.group(1).strip()
    return deceased


def _section(text: str, markers: List[str]) -> Tuple[str, int]:
    """Return (section text, start offset) after the first marker found."""
    lowered = text.lower()
    best: Optional[Tuple[int, int]] = None
    for marker in markers:
        idx = lowered.find(marker)
        if idx >= 0 and (best is None or idx < best[0]):
            best = (idx, idx + len(marker))
    if best is None:
        return "", -1
    start = best[1]
    end = len(text)
    tail = lowered[start:]
    for ender in SECTION_ENDERS:
        pos = tail.find(ender)
        if pos > 0:
            end = min(end, start + pos)
    # A survivor list rarely spans more than two sentences.
    sentences = [m.end() for m in re.finditer(r"\.\s", text[start:end])]
    if len(sentences) >= 2:
        end = start + sentences[1]
    return text[start:end].strip(" :;"), start


def _split_names(segment: str) -> List[str]:
    """Split a name list segment ("A, B and C") into individual names."""
    segment = segment.strip(" ,;:")
    if not segment:
        return []
    parts = re.split(r"\s*,\s*|\s+and\s+", segment)
    names = []
    for part in parts:
        part = part.strip(" ,;:.")
        m = NAME_RE.search(part)
        if m:
            name = m.group(1).strip()
            if m.group(2):
                name = f"{name} {m.group(2)}"
            names.append(name)
    return names


def _parse_location(segment: str) -> Tuple[Optional[str], Optional[str]]:
    """Extract (city, state) from a trailing "of City, State" phrase."""
    m = re.search(r"\bof\s+([A-Z][a-zA-Z .'-]+?)(?:,\s*([A-Z][a-zA-Z ]+))?(?:\.|;|$|\s+and\s+)", segment)
    if not m:
        return None, None
    city = m.group(1).strip()
    state_raw = (m.group(2) or "").strip()
    state = US_STATES.get(state_raw.lower())
    if state is None and re.fullmatch(r"[A-Z]{2}", state_raw):
        state = state_raw
    if len(city) > 40 or city.lower() in ("his", "her", "their"):
        return None, None
    return city, state


def _parse_people_section(
    section: str,
    deceased_surname: str,
    kind: str,
) -> List[Dict[str, Any]]:
    """Parse one survivor/predeceased section into person records.

    Handles "his son Jon Doe", "daughter Jane Smith of Terre Haute,
    Indiana", counted lists ("2 grandsons, Timmy Doe and Eric
    Smith"), and continuations inheriting the current relationship.

    Args:
        section: The section text after its marker.
        deceased_surname: Lowercased deceased surname for maiden logic.
        kind: "survivor" or "predeceased".

    Returns:
        Person dicts with name, relationship_to_deceased, city, state,
        maiden_name (inferred or None), basis, cited_text.
    """
    people: List[Dict[str, Any]] = []
    if not section:
        return people
    rel_pattern = "|".join(
        sorted((re.escape(k) for k in RELATIONSHIP_WORDS), key=len, reverse=True)
    )
    # Tokenize into clauses split by commas/semicolons, keeping "and".
    clauses = re.split(r";", section)
    current_rel: Optional[str] = None
    for clause in clauses:
        clause = clause.strip()
        if not clause:
            continue
        # Find every relationship phrase in the clause. The trailing
        # \b plus optional plural "s" prevents "son" matching inside
        # "grandsons" as a second, bogus relationship phrase.
        matches = list(re.finditer(
            rf"\b(?:his|her|their|the)?\s*(?:(\d+|{'|'.join(NUMBER_WORDS)})\s+)?"
            rf"({rel_pattern})s?\b[:,]?\s*",
            clause, re.IGNORECASE,
        ))
        if not matches:
            # Continuation clause: names inherit current relationship.
            if current_rel:
                for name in _split_names(clause):
                    city, state = _parse_location(clause)
                    people.append(_person(name, current_rel, city, state,
                                          deceased_surname, kind, clause))
            continue
        for i, m in enumerate(matches):
            rel_word = m.group(2).lower()
            current_rel = RELATIONSHIP_WORDS[rel_word]
            start = m.end()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(clause)
            segment = clause[start:end]
            # A segment may contain a location for the whole group;
            # per-name locations ride along in _split_names order.
            names = _split_names(segment)
            city, state = _parse_location(segment)
            for name in names:
                people.append(_person(name, current_rel, city, state,
                                      deceased_surname, kind, clause))
    return people


def _person(
    name: str,
    relationship: str,
    city: Optional[str],
    state: Optional[str],
    deceased_surname: str,
    kind: str,
    cited: str,
) -> Dict[str, Any]:
    """Build one person record, applying married-name maiden inference."""
    maiden = None
    basis = "stated"
    surname = _surname(name)
    if (
        relationship in ("daughter", "sibling", "child")
        and deceased_surname
        and surname
        and surname != deceased_surname
    ):
        # A daughter/sister with a different surname likely carries a
        # married name; her maiden name is inferred as the deceased's.
        maiden = deceased_surname.title()
    return {
        "name": name,
        "relationship_to_deceased": relationship,
        "city": city,
        "state": state,
        "maiden_name": maiden,
        "maiden_basis": "inferred" if maiden else None,
        "kind": kind,
        "basis": basis,
        "cited_text": cited.strip()[:300],
    }


def _infer_grandchild_parents(
    survivors: List[Dict[str, Any]],
    deceased_surname: str,
) -> List[Dict[str, Any]]:
    """Infer grandchild -> parent links by surname matching.

    A grandchild whose surname matches a child-of-deceased survivor's
    surname is linked to that survivor as parent (inferred). A
    grandchild carrying the deceased's surname links to a son survivor
    when exactly one son is present; with multiple sons the link is
    marked ambiguous and left unassigned.
    """
    links: List[Dict[str, Any]] = []
    children = [p for p in survivors
                if p["relationship_to_deceased"] in ("son", "daughter", "child")]
    sons = [p for p in children if p["relationship_to_deceased"] == "son"]
    for gc in [p for p in survivors if p["relationship_to_deceased"] == "grandchild"]:
        gc_surname = _surname(gc["name"])
        parent = None
        ambiguous = False
        for child in children:
            if _surname(child["name"]) == gc_surname and gc_surname:
                if parent is not None:
                    ambiguous = True
                parent = child
        if parent is None and gc_surname == deceased_surname and len(sons) == 1:
            parent = sons[0]
        if parent is not None and not ambiguous:
            links.append({
                "from": gc["name"],
                "to": parent["name"],
                "relationship": "child",
                "basis": "inferred",
                "inference": "grandchild surname matches survivor child",
                "cited_text": gc["cited_text"],
            })
        elif ambiguous:
            links.append({
                "from": gc["name"],
                "to": None,
                "relationship": "child",
                "basis": "inferred",
                "inference": "ambiguous: multiple survivor children share surname",
                "cited_text": gc["cited_text"],
            })
    return links


def _llm_fallback(section: str, deceased_name: str) -> List[Dict[str, Any]]:
    """Small-LLM survivor extraction, used only when grammar finds none.

    Every returned name must appear verbatim in the section text;
    uncited names are dropped. Returns [] on any failure.
    """
    base = os.environ.get("FLM_BASE_URL", "http://127.0.0.1:52625/v1")
    model = os.environ.get("FLM_MODEL", "qwen3.5:9b")
    prompt = (
        "Extract survivors from this obituary text. Return ONLY JSON: "
        '{"survivors":[{"name":"...","relationship":"son|daughter|spouse|'
        'sibling|parent|grandchild|nephew_niece|other","city":null,'
        '"state":null}]}. Use only names that appear verbatim in the text.\n\n'
        f"Deceased: {deceased_name}\nText: {section[:2000]}"
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You extract structured data. Output JSON only."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.1,
        "max_tokens": 800,
    }
    try:
        req = urllib.request.Request(
            f"{base}/chat/completions",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer <redacted>"},
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            content = json.loads(resp.read().decode())["choices"][0]["message"]["content"]
        start, end = content.find("{"), content.rfind("}")
        data = json.loads(content[start:end + 1])
    except Exception:
        return []
    people = []
    for entry in data.get("survivors", []):
        name = str(entry.get("name") or "").strip()
        if not name or name.lower() not in section.lower():
            continue  # uncited name: drop, never retain
        rel = str(entry.get("relationship") or "other").lower()
        people.append({
            "name": name,
            "relationship_to_deceased": rel,
            "city": entry.get("city"),
            "state": entry.get("state"),
            "maiden_name": None,
            "maiden_basis": None,
            "kind": "survivor",
            "basis": "inferred",
            "cited_text": section[:300],
            "extraction": "llm_fallback",
        })
    return people


def parse_obituary(
    text: str,
    deceased_hint: Optional[str] = None,
    use_llm_fallback: bool = True,
) -> Dict[str, Any]:
    """Parse obituary text into deceased + family structure.

    Args:
        text: Raw obituary or memorial biography text (HTML allowed).
        deceased_hint: Deceased name from the source, when known.
        use_llm_fallback: Allow the local-LLM fallback when the
            deterministic grammar finds a survivor section but no names.

    Returns:
        Dict: deceased, survivors, predeceased, inferred_links,
        counts {survivors_named, grandchildren_unnamed}. Unnamed
        counts ("survived by 3 grandchildren" with no names) are
        reported as counts, never as invented people.
    """
    cleaned = _clean(text)
    deceased = extract_deceased(cleaned, deceased_hint)
    d_surname = _surname(deceased["name"] or "")

    survivor_section, _ = _section(cleaned, SURVIVOR_MARKERS)
    predeceased_section, _ = _section(cleaned, PREDECEASED_MARKERS)

    survivors = _parse_people_section(survivor_section, d_surname, "survivor")
    predeceased = _parse_people_section(
        predeceased_section, d_surname, "predeceased")

    if not survivors and survivor_section and use_llm_fallback:
        survivors = _llm_fallback(survivor_section, deceased["name"] or "")

    # Unnamed counts: "2 grandsons" with fewer names parsed than count.
    unnamed = 0
    m = re.search(
        r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
        r"(grandchildren|grandsons|granddaughters|great-grandchildren)\b",
        survivor_section, re.IGNORECASE,
    )
    if m:
        raw = m.group(1).lower()
        count = int(raw) if raw.isdigit() else NUMBER_WORDS.get(raw, 0)
        named_gc = len([p for p in survivors
                        if p["relationship_to_deceased"] == "grandchild"])
        unnamed = max(0, count - named_gc)

    inferred_links = _infer_grandchild_parents(survivors, d_surname)
    return {
        "deceased": deceased,
        "survivors": survivors,
        "predeceased": predeceased,
        "inferred_links": inferred_links,
        "counts": {
            "survivors_named": len(survivors),
            "predeceased_named": len(predeceased),
            "grandchildren_unnamed": unnamed,
        },
    }


def relate_to_poi(
    parsed: Dict[str, Any],
    poi_name: str,
) -> List[Dict[str, Any]]:
    """Compute each survivor's relationship to the POI.

    Works when the POI is one of the survivors (the common case: the
    deceased is the POI's parent/relative) or the deceased. Uses the
    stated relationships to the deceased plus inferred grandchild
    parent links to derive sibling/child/nephew-niece labels.

    Args:
        parsed: Output of parse_obituary.
        poi_name: The POI's full name as it appears in the graph.

    Returns:
        Survivor dicts augmented with relationship_to_poi and
        poi_basis ("stated" when direct, "inferred" when derived).
    """
    survivors = parsed.get("survivors", [])
    deceased = parsed.get("deceased", {})
    poi_key = poi_name.strip().lower()
    poi = next((p for p in survivors if p["name"].lower() == poi_key), None)
    deceased_is_poi = (deceased.get("name") or "").lower() == poi_key

    parent_of: Dict[str, str] = {}
    for link in parsed.get("inferred_links", []):
        if link.get("to"):
            parent_of[link["from"].lower()] = link["to"]

    results: List[Dict[str, Any]] = []
    for person in survivors:
        entry = dict(person)
        rel_dec = person["relationship_to_deceased"]
        if deceased_is_poi:
            entry["relationship_to_poi"] = rel_dec
            entry["poi_basis"] = "stated"
        elif poi is not None:
            poi_rel = poi["relationship_to_deceased"]
            if person["name"].lower() == poi_key:
                entry["relationship_to_poi"] = "self"
                entry["poi_basis"] = "stated"
            elif parent_of.get(person["name"].lower()) == poi["name"]:
                entry["relationship_to_poi"] = "child"
                entry["poi_basis"] = "inferred"
            elif poi_rel in ("son", "daughter", "child") and rel_dec in (
                "son", "daughter", "child",
            ):
                entry["relationship_to_poi"] = "sibling"
                entry["poi_basis"] = "inferred"
            elif rel_dec == "grandchild" and parent_of.get(
                person["name"].lower()
            ):
                entry["relationship_to_poi"] = "nephew_niece"
                entry["poi_basis"] = "inferred"
            elif rel_dec == "spouse" and poi_rel in ("son", "daughter", "child"):
                entry["relationship_to_poi"] = "parent"
                entry["poi_basis"] = "inferred"
            elif rel_dec == "grandchild":
                entry["relationship_to_poi"] = "nephew_niece"
                entry["poi_basis"] = "inferred"
            else:
                entry["relationship_to_poi"] = rel_dec
                entry["poi_basis"] = "inferred"
        else:
            entry["relationship_to_poi"] = rel_dec
            entry["poi_basis"] = "inferred"
        results.append(entry)
    return results
