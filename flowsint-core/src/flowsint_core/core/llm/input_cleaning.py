"""Deterministic LLM input cleaning for Flowsint prompts.

Raw graph dumps make a small local model work too hard: duplicate
facts, leads mixed with verified facts, timelines it must compute
itself, and run-ledger state buried in prose. This module converts
structured graph data into compact, explicit prompt text in code:

- a deduplicated fact table with citation IDs assigned here, never
  by the model (entity | attribute | value | source | collected);
- temporal verdicts stated explicitly (current vs past, overlap
  vs no-overlap) instead of asking the model to do date math;
- explicit ALREADY RUN vs ELIGIBLE enricher lists so the no-rerun
  rule is structural, not remembered;
- lead/restricted filtering: unverified facts are excluded by
  default and only included, clearly marked, on request.

Everything here is pure and deterministic. It changes only how
facts are presented to the LLM; it never changes tool behavior,
ledger semantics, or graph data.
"""

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# Standing rules restated in cleaned context so the model does not
# have to recall them from a long system prompt.
RULES_HEADER = (
    "Use ONLY the facts below; never invent values. ALREADY RUN "
    "enrichers must never be suggested again (except RE-ELIGIBLE "
    "rows). Primary subject first; merges are investigator-only; "
    "leads are not facts."
)


@dataclass(frozen=True)
class Fact:
    """One cleaned fact row for an LLM prompt.

    Attributes:
        entity: Entity label the fact is about.
        attribute: Attribute name (address, phone, birth, ...).
        value: Fact value as text.
        source: Source/enricher name, or "" when unknown.
        collected_at: Collection timestamp text, or "".
        confidence: Confidence label (verified, lead, restricted).
        valid_from: Period start text for temporal facts, or "".
        valid_until: Period end text, or "" for current/open.
    """

    entity: str
    attribute: str
    value: str
    source: str = ""
    collected_at: str = ""
    confidence: str = "verified"
    valid_from: str = ""
    valid_until: str = ""


def _norm(text: str) -> str:
    """Return a dedupe-normalized form of text.

    Args:
        text: Raw text.

    Returns:
        Lowercased, whitespace-collapsed text.
    """
    return " ".join(str(text or "").lower().split())


def dedupe_facts(facts: Iterable[Fact]) -> List[Fact]:
    """Drop duplicate facts, keeping the first occurrence.

    Two facts are duplicates when entity, attribute, and value
    match after normalization, regardless of source.

    Args:
        facts: Facts in presentation order.

    Returns:
        Deduplicated facts in original order.
    """
    seen = set()
    out: List[Fact] = []
    for fact in facts:
        key = (_norm(fact.entity), _norm(fact.attribute),
               _norm(fact.value))
        if key in seen:
            continue
        seen.add(key)
        out.append(fact)
    return out


def build_fact_table(
    facts: Sequence[Fact],
    include_leads: bool = False,
    max_rows: int = 60,
) -> str:
    """Render facts as a compact cited table.

    Citation IDs ([F1], [F2], ...) are assigned here in code; the
    model may only cite IDs that appear in this table.

    Args:
        facts: Facts to render.
        include_leads: Include lead/restricted facts, marked as
            such. Default excludes them (unverified is not fact).
        max_rows: Hard cap on rendered rows.

    Returns:
        Table text, or an explicit empty note.
    """
    rows = [
        fact for fact in dedupe_facts(facts)
        if include_leads or fact.confidence == "verified"
    ][:max_rows]
    if not rows:
        return "Facts: none verified on record."
    lines = ["Facts (cite as [F#]; only these facts exist):"]
    for index, fact in enumerate(rows, start=1):
        period = ""
        if fact.valid_from or fact.valid_until:
            period = (
                f" [{fact.valid_from or '?'}.."
                f"{fact.valid_until or 'present'}]"
            )
        source = f" src={fact.source}" if fact.source else ""
        collected = (
            f" collected={fact.collected_at}"
            if fact.collected_at else ""
        )
        mark = "" if fact.confidence == "verified" else (
            f" ({fact.confidence.upper()} - not verified)"
        )
        lines.append(
            f"[F{index}] {fact.entity} | {fact.attribute} | "
            f"{fact.value}{period}{source}{collected}{mark}"
        )
    return "\n".join(lines)


def temporal_lines(facts: Sequence[Fact]) -> List[str]:
    """State current-vs-past verdicts for period facts explicitly.

    Args:
        facts: Facts, some carrying valid_from/valid_until.

    Returns:
        Lines like "CURRENT address for X: ... (since ...)" and
        "PAST address for X: ... (ended ...)".
    """
    lines: List[str] = []
    for fact in dedupe_facts(facts):
        if fact.confidence != "verified":
            continue
        if not (fact.valid_from or fact.valid_until):
            continue
        if fact.valid_until:
            lines.append(
                f"PAST {fact.attribute} for {fact.entity}: "
                f"{fact.value} ({fact.valid_from or '?'} to "
                f"{fact.valid_until}; not current)."
            )
        else:
            lines.append(
                f"CURRENT {fact.attribute} for {fact.entity}: "
                f"{fact.value} (since {fact.valid_from or '?'})."
            )
    return lines


def overlap_verdict(
    label_a: str,
    start_a: str,
    end_a: str,
    label_b: str,
    start_b: str,
    end_b: str,
) -> str:
    """Return an explicit temporal-overlap verdict sentence.

    Periods are ISO-like date text (YYYY or YYYY-MM or
    YYYY-MM-DD); empty end means present. Comparison is lexical,
    which is correct for zero-padded ISO text.

    Args:
        label_a: First holder/entity label.
        start_a: First period start.
        end_a: First period end, "" for present.
        label_b: Second holder/entity label.
        start_b: Second period start.
        end_b: Second period end, "" for present.

    Returns:
        One sentence stating overlap or no-overlap and what it
        means for identity/connection reasoning.
    """
    end_a_eff = end_a or "9999"
    end_b_eff = end_b or "9999"
    overlaps = start_a <= end_b_eff and start_b <= end_a_eff
    if overlaps:
        return (
            f"Temporal verdict: {label_a} ({start_a}..{end_a or 'present'}) "
            f"and {label_b} ({start_b}..{end_b or 'present'}) OVERLAP "
            "in time; a shared identifier here can indicate a "
            "possible connection (household sharing included), "
            "never proof of identity or family relationship alone."
        )
    return (
        f"Temporal verdict: {label_a} ({start_a}..{end_a or 'present'}) "
        f"and {label_b} ({start_b}..{end_b or 'present'}) do NOT "
        "overlap in time; this is sequential holding/reuse, not "
        "the same person and not a connection."
    )


def enricher_lists(
    executed: Sequence[Dict[str, Any]],
    eligible: Sequence[str],
) -> str:
    """Render explicit ALREADY RUN vs ELIGIBLE enricher lists.

    Args:
        executed: Ledger rows with enricher/status and optional
            reeligible_reason keys.
        eligible: Enricher names currently eligible to run.

    Returns:
        Two labeled lines; re-eligible reruns are called out as
        the sole exception to the no-rerun rule.
    """
    run_bits: List[str] = []
    for row in executed or []:
        name = str(row.get("enricher") or "").strip()
        if not name:
            continue
        status = str(row.get("status") or "executed").strip()
        bit = f"{name} ({status})"
        reason = str(row.get("reeligible_reason") or "").strip()
        if reason:
            bit += f" [RE-ELIGIBLE: {reason}]"
        run_bits.append(bit)
    lines = [
        "ALREADY RUN (never suggest again, except rows marked "
        "RE-ELIGIBLE): " + (", ".join(run_bits) or "none") + ".",
        "ELIGIBLE (not yet run): "
        + (", ".join(eligible) or "none") + ".",
    ]
    return "\n".join(lines)


def cleaned_context(
    facts: Sequence[Fact],
    executed: Optional[Sequence[Dict[str, Any]]] = None,
    eligible: Optional[Sequence[str]] = None,
    include_leads: bool = False,
    extra_lines: Optional[Sequence[str]] = None,
) -> str:
    """Assemble a full cleaned prompt context block.

    Args:
        facts: Structured facts for the subject/graph slice.
        executed: Ledger rows for ALREADY RUN, or None.
        eligible: Eligible enricher names, or None.
        include_leads: Include marked lead facts.
        extra_lines: Precomputed verdict lines to append.

    Returns:
        Rules header + fact table + temporal verdicts + enricher
        lists, ready to embed in a prompt.
    """
    parts = [RULES_HEADER, build_fact_table(facts, include_leads)]
    temporal = temporal_lines(facts)
    if temporal:
        parts.append("\n".join(temporal))
    if executed is not None or eligible is not None:
        parts.append(enricher_lists(executed or [], eligible or []))
    if extra_lines:
        parts.append("\n".join(extra_lines))
    return "\n".join(parts)


def facts_from_graph(
    nodes: Sequence[Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    max_facts: int = 60,
) -> List[Fact]:
    """Extract primary-subject facts from a sketch graph payload.

    Reads Individual nodes with investigation_role primary_subject
    (falling back to the first Individual), their identity props,
    and linked Phone/Email/Location nodes with residence periods
    from edge valid_from/valid_until/is_current props.

    Args:
        nodes: Node dicts from the graph payload (``nds``).
        edges: Edge dicts from the graph payload (``rls``).
        max_facts: Cap on returned facts.

    Returns:
        Facts in presentation order (identity first, then links).
    """
    def props(node: Dict[str, Any]) -> Dict[str, Any]:
        raw = node.get("nodeProperties") or node.get("properties") or {}
        return raw if isinstance(raw, dict) else {}

    def label(node: Dict[str, Any]) -> str:
        return str(
            node.get("nodeLabel") or props(node).get("full_name")
            or props(node).get("name") or node.get("id") or "?"
        )

    individuals = [
        n for n in nodes
        if str(n.get("nodeType") or "") == "Individual"
    ]
    if not individuals:
        return []
    primary = next(
        (
            n for n in individuals
            if str(props(n).get("investigation_role") or "")
            == "primary_subject"
        ),
        individuals[0],
    )
    p = props(primary)
    name = label(primary)
    facts: List[Fact] = []
    for attr, keys in (
        ("role", ("investigation_role",)),
        ("birth", ("birth_date", "date_of_birth", "birth_year")),
        ("age", ("age",)),
        ("surname_variant", ("surname_variants", "name_variants",
                             "aliases")),
        ("current_address", ("current_address", "address")),
        ("phone", ("phone", "phone_number")),
        ("email", ("email",)),
    ):
        for key in keys:
            value = p.get(key)
            if value:
                text = (
                    ", ".join(str(v) for v in value)
                    if isinstance(value, (list, tuple))
                    else str(value)
                )
                facts.append(Fact(name, attr, text,
                                  collected_at=str(
                                      p.get("collected_at") or "")))
                break
    by_id = {str(n.get("id")): n for n in nodes}
    pid = str(primary.get("id"))
    for edge in edges:
        src = str(edge.get("source") or edge.get("from") or "")
        dst = str(edge.get("target") or edge.get("to") or "")
        other_id = dst if src == pid else src if dst == pid else ""
        other = by_id.get(other_id)
        if not other:
            continue
        otype = str(other.get("nodeType") or "")
        if otype not in ("Phone", "Email", "Location"):
            continue
        eprops = edge.get("edgeProperties") or edge.get(
            "properties") or {}
        if not isinstance(eprops, dict):
            eprops = {}
        valid_from = str(eprops.get("valid_from") or "")
        valid_until = str(eprops.get("valid_until") or "")
        if eprops.get("is_current") and not valid_until:
            valid_until = ""
        attr = {"Phone": "phone", "Email": "email",
                "Location": "address"}[otype]
        facts.append(Fact(
            name, attr, label(other),
            collected_at=str(props(other).get("collected_at") or ""),
            valid_from=valid_from, valid_until=valid_until,
        ))
        if len(facts) >= max_facts:
            break
    return dedupe_facts(facts)[:max_facts]


def graph_context_block(
    nodes: Sequence[Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    executed: Optional[Sequence[Dict[str, Any]]] = None,
    eligible: Optional[Sequence[str]] = None,
) -> str:
    """Build the cleaned primary-subject block for chat context.

    Args:
        nodes: Graph payload nodes.
        edges: Graph payload edges.
        executed: Ledger rows, or None to omit enricher lists.
        eligible: Eligible enricher names, or None.

    Returns:
        Cleaned context text, or "" when no facts exist.
    """
    facts = facts_from_graph(nodes, edges)
    if not facts:
        return ""
    return cleaned_context(facts, executed, eligible)
