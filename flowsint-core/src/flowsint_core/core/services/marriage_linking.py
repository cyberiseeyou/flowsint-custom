"""Marriage-license identity linking (core mirror of host logic).

A marriage license naming applicant X (maiden surname Sx) and
applicant Y (surname Sy) is documentary evidence that "First
Sx" and "First Sy" are one person before/after marriage.
Host entity resolution (scrapers/entity_resolution.py) applies
the same rule during sketch resolution; this module gives the
core review surfaces (contradictions, review queue, AI review
facts) the identical evidence so a maiden/married pair is
visible everywhere, not only when the host engine runs.

Rule (identical to host, test-pinned): maiden<->married
surname variants count as name agreement when first names
agree (nickname-aware) AND at least one corroborator aligns:
birth/age consistency, a shared associate (common person
neighbor, including the license spouse), address overlap
(shared address or common Location), a shared phone/email
identifier node, explicit middle-initial agreement, or the
license itself combined with first-name rarity in the sketch
(no third person shares the formal first name). License +
first-name agreement alone is a review-strength link. A birth
conflict downgrades any link to investigator review.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

from ..graph.types import node_props_dict
from . import name_normalization as _nn

# Nickname -> formal first name (subset mirror of review_service's
# map; first-name agreement must match host normalization).
_NICKNAME_TO_FORMAL = {
    "kenny": "kenneth", "ken": "kenneth", "bill": "william",
    "will": "william", "willie": "william", "bob": "robert",
    "rob": "robert", "bobby": "robert", "rick": "richard",
    "dick": "richard", "rich": "richard", "jim": "james",
    "jimmy": "james", "jamie": "james", "joe": "joseph",
    "joey": "joseph", "mike": "michael", "mick": "michael",
    "mickey": "michael", "tom": "thomas", "tommy": "thomas",
    "dave": "david", "davey": "david", "steve": "steven",
    "stephen": "steven", "chris": "christopher",
    "dan": "daniel", "danny": "daniel", "matt": "matthew",
    "mat": "matthew", "mathew": "matthew", "andy": "andrew",
    "drew": "andrew", "tony": "anthony", "ed": "edward",
    "eddie": "edward", "ted": "edward", "fred": "frederick",
    "al": "albert", "bert": "albert", "charlie": "charles",
    "chuck": "charles", "sam": "samuel", "sammy": "samuel",
    "ben": "benjamin", "benny": "benjamin", "jake": "jacob",
    "josh": "joshua", "zach": "zachary", "zack": "zachary",
    "nick": "nicholas", "alex": "alexander", "pat": "patrick",
    "larry": "lawrence", "jerry": "gerald", "terry": "terence",
    "ray": "raymond", "ron": "ronald", "ronnie": "ronald",
    "don": "donald", "donnie": "donald", "jeff": "jeffrey",
    "greg": "gregory", "tim": "timothy", "timmy": "timothy",
    "jon": "jonathan", "johnny": "john", "jack": "john",
    "hank": "henry", "harry": "henry", "walt": "walter",
    "art": "arthur", "liz": "elizabeth", "beth": "elizabeth",
    "betty": "elizabeth", "kate": "katherine", "kathy": "katherine",
    "katie": "katherine", "kat": "katherine", "cathy": "catherine",
    "sue": "susan", "susie": "susan", "peggy": "margaret",
    "maggie": "margaret", "jen": "jennifer", "jenny": "jennifer",
    "jess": "jessica", "jessie": "jessica", "becky": "rebecca",
    "vicky": "victoria", "vicki": "victoria", "tori": "victoria",
    "deb": "deborah", "debbie": "deborah", "kim": "kimberly",
    "cindy": "cynthia", "sandy": "sandra", "pam": "pamela",
    "barb": "barbara", "mandy": "amanda", "missy": "melissa",
    "angie": "angela", "racheal": "rachel", "rach": "rachel",
    "shelly": "michelle", "shelley": "michelle", "tiff": "tiffany",
}


def _formal_first(first: str) -> str:
    """Formal form of a first name (itself when not a nickname)."""
    token = (first or "").strip().lower()
    return _NICKNAME_TO_FORMAL.get(token, token)


def _node_type(node: Any) -> str:
    """Lowercased effective node type."""
    props = node_props_dict(node)
    stamped = str(props.get("custom_base_type") or "").strip().lower()
    return stamped or str(getattr(node, "nodeType", "") or "").lower()


def _is_person(node: Any) -> bool:
    """True for Individual / Individual-derived nodes."""
    return _node_type(node) == "individual"


def _repaired(props: Dict[str, Any]) -> Dict[str, Any]:
    """Props with defective name fields repaired."""
    try:
        repaired, _ = _nn.normalize_person_name_fields(props)
        return repaired
    except Exception:  # noqa: BLE001 - linking must not crash review
        return props


def person_name_forms(props: Dict[str, Any], label: str = "") -> List[Tuple[str, str]]:
    """(formal_first, surname) pairs for every name a person carries."""
    props = _repaired(props)
    raw: List[str] = [label or ""]
    for key in ("full_name", "legal_name", "preferred_name"):
        if props.get(key):
            raw.append(str(props[key]))
    structured = (
        f"{props.get('first_name') or ''} "
        f"{props.get('middle_name') or ''} "
        f"{props.get('last_name') or ''}"
    ).strip()
    if structured:
        raw.append(structured)
    aliases = props.get("aliases") or []
    if isinstance(aliases, str):
        try:
            import json

            parsed = json.loads(aliases)
            aliases = parsed if isinstance(parsed, list) else []
        except (ValueError, TypeError):
            aliases = []
    if isinstance(aliases, (list, tuple)):
        raw.extend(str(a) for a in aliases)
    forms: List[Tuple[str, str]] = []
    for value in raw:
        parsed = _nn.parse_person_name(full_name=value)
        first = _formal_first(parsed["first_name"])
        surname = parsed["last_name"].lower().split()[-1] if parsed["last_name"] else ""
        if first and surname:
            pair = (first, surname)
            if pair not in forms:
                forms.append(pair)
    return forms


def _applicant_form(applicant: Any) -> Optional[Tuple[str, str, str]]:
    """(formal_first, surname, display) for a license applicant."""
    text = str(applicant or "").strip()
    if not text:
        return None
    parsed = _nn.parse_person_name(full_name=text)
    first = _formal_first(parsed["first_name"])
    surname = parsed["last_name"].lower().split()[-1] if parsed["last_name"] else ""
    if not first or not surname:
        return None
    return first, surname, parsed["full_name"] or text


def extract_marriage_links(graph: Any) -> List[Dict[str, Any]]:
    """Marriage links from License nodes and MARRIED_TO edges.

    Args:
        graph: GraphData (nodes/edges) for one sketch.

    Returns:
        Links with license id/label, applicant display names,
        (formal_first, surname) forms, date, and holder uuids.
    """
    nodes = list(getattr(graph, "nodes", []) or [])
    edges = list(getattr(graph, "edges", []) or [])
    by_id = {str(n.id): n for n in nodes if getattr(n, "id", None)}
    links: List[Dict[str, Any]] = []
    seen: Set[Tuple[Any, ...]] = set()
    for node in nodes:
        props = node_props_dict(node)
        is_license = (
            "license" in _node_type(node)
            or str(props.get("license_type") or "").lower() == "marriage"
            or bool(props.get("applicant_1") or props.get("applicant_2"))
        )
        if not is_license:
            continue
        form_a = _applicant_form(props.get("applicant_1"))
        form_b = _applicant_form(props.get("applicant_2"))
        if not form_a or not form_b or form_a[1] == form_b[1]:
            continue
        license_id = str(getattr(node, "uuid", "") or getattr(node, "id", "") or "")
        key = (license_id, form_a, form_b)
        if key in seen:
            continue
        seen.add(key)
        holders = [
            str(by_id[str(e.source)].uuid)
            for e in edges
            if str(e.target) == str(node.id)
            and str(getattr(e, "label", "") or "").upper()
            in ("HOLDS_LICENSE", "MARRIED_TO")
            and str(e.source) in by_id
            and getattr(by_id[str(e.source)], "uuid", None)
        ]
        links.append({
            "license_id": license_id,
            "license_label": (
                f"Marriage license {props.get('license_number') or license_id}"
                f" ({form_a[2]} + {form_b[2]})"
            ),
            "applicant_a": form_a[2],
            "applicant_b": form_b[2],
            "form_a": form_a[:2],
            "form_b": form_b[:2],
            "date": str(props.get("issued_date") or props.get("marriage_date") or ""),
            "holder_uuids": holders,
        })
    for edge in edges:
        if str(getattr(edge, "label", "") or "").upper() != "MARRIED_TO":
            continue
        src = by_id.get(str(edge.source))
        tgt = by_id.get(str(edge.target))
        if not src or not tgt:
            continue
        forms_src = person_name_forms(node_props_dict(src), src.nodeLabel or "")
        forms_tgt = person_name_forms(node_props_dict(tgt), tgt.nodeLabel or "")
        if not forms_src or not forms_tgt:
            continue
        form_a = (*forms_src[0], src.nodeLabel or forms_src[0][0])
        form_b = (*forms_tgt[0], tgt.nodeLabel or forms_tgt[0][0])
        if form_a[1] == form_b[1]:
            continue
        key = ("married_to", str(edge.source), str(edge.target))
        if key in seen:
            continue
        seen.add(key)
        links.append({
            "license_id": "",
            "license_label": f"MARRIED_TO relationship ({form_a[2]} + {form_b[2]})",
            "applicant_a": form_a[2],
            "applicant_b": form_b[2],
            "form_a": form_a[:2],
            "form_b": form_b[:2],
            "date": "",
            "holder_uuids": [
                str(u) for u in (getattr(src, "uuid", ""), getattr(tgt, "uuid", "")) if u
            ],
        })
    return links


def _birth_parts(value: Any) -> Tuple[Optional[int], Optional[int]]:
    """(year, month) from a birth-date value."""
    text = str(value or "").strip()
    match = re.match(r"^(\d{4})(?:-(\d{1,2}))?", text)
    if match:
        return int(match.group(1)), int(match.group(2)) if match.group(2) else None
    match = re.search(r"\b(19|20)\d{2}\b", text)
    return (int(match.group(0)), None) if match else (None, None)


def _birth_consistent(props_a: Dict[str, Any], props_b: Dict[str, Any]) -> Optional[str]:
    """Birth/age consistency evidence, or None."""
    year_a, month_a = _birth_parts(props_a.get("birth_date"))
    year_b, month_b = _birth_parts(props_b.get("birth_date"))
    if year_a and year_b:
        if year_a == year_b and (month_a is None or month_b is None or month_a == month_b):
            return f"same birth year ({year_a})"
        return None
    def _age(props: Dict[str, Any]) -> Optional[int]:
        try:
            return int(props.get("age"))
        except (TypeError, ValueError):
            return None
    age_a, age_b = _age(props_a), _age(props_b)
    if age_a is not None and age_b is not None and abs(age_a - age_b) <= 1:
        return f"ages agree ({age_a} vs {age_b})"
    return None


def marriage_evidence_for_pair(
    node_a: Any,
    node_b: Any,
    graph: Any,
    links: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Marriage-license evidence linking two person nodes, or None."""
    if links is None:
        links = extract_marriage_links(graph)
    if not links:
        return None
    props_a = _repaired(node_props_dict(node_a))
    props_b = _repaired(node_props_dict(node_b))
    forms_a = person_name_forms(props_a, getattr(node_a, "nodeLabel", "") or "")
    forms_b = person_name_forms(props_b, getattr(node_b, "nodeLabel", "") or "")
    if not forms_a or not forms_b:
        return None

    nodes = list(getattr(graph, "nodes", []) or [])
    edges = list(getattr(graph, "edges", []) or [])
    by_id = {str(n.id): n for n in nodes if getattr(n, "id", None)}
    adjacency: Dict[str, Set[str]] = defaultdict(set)
    for edge in edges:
        src, tgt = str(edge.source), str(edge.target)
        if src in by_id and tgt in by_id and src != tgt:
            adjacency[src].add(tgt)
            adjacency[tgt].add(src)
    first_counts: Counter = Counter()
    for node in nodes:
        if _is_person(node):
            forms = person_name_forms(
                node_props_dict(node), getattr(node, "nodeLabel", "") or ""
            )
            if forms:
                first_counts[forms[0][0]] += 1

    for link in links:
        for maiden_form, spouse_form in (
            (link["form_a"], link["form_b"]),
            (link["form_b"], link["form_a"]),
        ):
            maiden_first, maiden_surname = maiden_form
            spouse_surname = spouse_form[1]

            def _matches(forms: List[Tuple[str, str]], surname: str) -> bool:
                return any(
                    first == maiden_first and last == surname
                    for first, last in forms
                )

            linked = (
                _matches(forms_a, maiden_surname)
                and _matches(forms_b, spouse_surname)
            ) or (
                _matches(forms_b, maiden_surname)
                and _matches(forms_a, spouse_surname)
            )
            if not linked:
                continue
            corroborators: List[str] = []
            birth_evidence = _birth_consistent(props_a, props_b)
            if birth_evidence:
                corroborators.append(birth_evidence)
            common = adjacency.get(str(node_a.id), set()) & adjacency.get(
                str(node_b.id), set()
            )
            common_persons = [
                by_id[nid] for nid in common
                if nid in by_id and _is_person(by_id[nid])
            ]
            if common_persons:
                corroborators.append(
                    "shared associate (common person neighbor, "
                    "e.g. the license spouse)"
                )
            common_locations = [
                nid for nid in common
                if nid in by_id and _node_type(by_id[nid]) == "location"
            ]
            if common_locations:
                corroborators.append("address overlap (common Location)")
            common_identifiers = [
                nid for nid in common
                if nid in by_id and _node_type(by_id[nid]) in ("phone", "email")
            ]
            if common_identifiers:
                corroborators.append("shared phone/email identifier node")
            addr_a = {
                str(props_a.get(k) or "").strip().lower()
                for k in ("current_address", "place_of_residence", "address")
            } - {""}
            addr_b = {
                str(props_b.get(k) or "").strip().lower()
                for k in ("current_address", "place_of_residence", "address")
            } - {""}
            if addr_a & addr_b:
                corroborators.append("shared address")
            mid_a = str(
                props_a.get("middle_initial")
                or (props_a.get("middle_name") or "")[:1]
            ).upper()
            mid_b = str(
                props_b.get("middle_initial")
                or (props_b.get("middle_name") or "")[:1]
            ).upper()
            if mid_a and mid_b and mid_a == mid_b:
                corroborators.append(f"middle initial agrees ({mid_a})")
            if first_counts.get(maiden_first, 0) <= 2:
                corroborators.append(
                    f"license + first-name rarity: no third person "
                    f"named {maiden_first} in this sketch"
                )
            return {
                "license_id": link.get("license_id") or "",
                "license_label": link.get("license_label") or "",
                "applicant_a": link.get("applicant_a") or "",
                "applicant_b": link.get("applicant_b") or "",
                "date": link.get("date") or "",
                "maiden_surname": maiden_surname,
                "married_surname": spouse_surname,
                "corroborators": corroborators,
                "strength": "strong" if corroborators else "review",
            }
    return None


def marriage_linked_pairs(
    graph: Any,
) -> List[Tuple[Any, Any, Dict[str, Any]]]:
    """All marriage-linked person pairs with their evidence."""
    links = extract_marriage_links(graph)
    if not links:
        return []
    persons = [n for n in (getattr(graph, "nodes", []) or []) if _is_person(n)]
    pairs: List[Tuple[Any, Any, Dict[str, Any]]] = []
    for i, node_a in enumerate(persons):
        for node_b in persons[i + 1:]:
            evidence = marriage_evidence_for_pair(node_a, node_b, graph, links)
            if evidence:
                pairs.append((node_a, node_b, evidence))
    return pairs
