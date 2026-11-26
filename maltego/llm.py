#!/usr/bin/env python3
"""Local LLM client for the Maltego LLM Enrichment transforms.

Talks to the FLM server on the Kali box (qwen3.5:9b on the Ryzen AI
NPU, OpenAI-compatible ``/v1/chat/completions``). Small, specialized
prompts only — deterministic parsing does everything it can first;
the LLM adds narrative, inference and explanation. Everything it
produces is candidate data for the investigator to review, never a
confirmed fact.

Env vars (all optional):
  LLM_BASE_URL  FLM server base URL (default:
                http://127.0.0.1:52625/v1 — the FLM service on Kali)
  LLM_MODEL     model tag (default: qwen3.5:9b)
  LLM_TIMEOUT   HTTP timeout in seconds (default: 300)
"""

from __future__ import annotations

import json
import logging
import os
import re
import time

_log = logging.getLogger(__name__)

LLM_BASE_URL = os.environ.get(
    "LLM_BASE_URL", "http://127.0.0.1:52625/v1"
)
LLM_MODEL = os.environ.get("LLM_MODEL", "qwen3.5:9b")
LLM_TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "300"))

DOCKET_SUMMARY_PROMPT_VERSION = "docket-summary-v1"
RELATIONSHIP_PROMPT_VERSION = "relationship-inference-v3"
DOCUMENT_SUMMARY_PROMPT_VERSION = "document-summary-v1"
PROFILE_SUMMARY_PROMPT_VERSION = "profile-summary-v1"

# The relationship vocabulary the inference prompt may return.
RELATIONSHIP_VALUES = (
    "spouse",
    "sibling",
    "parent",
    "child",
    "relative",
    "associate",
    "other",
)


class LLMError(RuntimeError):
    """The local LLM could not be reached or returned no usable output."""


def chat_completion(
    system: str,
    user: str,
    *,
    max_tokens: int = 400,
    temperature: float = 0.0,
) -> str:
    """One chat completion against the local LLM server.

    Retries once on a transient failure — a connection error or an
    HTTP 5xx. The FLM NPU server occasionally drops a decode with
    an ERT_CMD_STATE_TIMEOUT (HTTP 500) and succeeds on the next
    attempt, so one retry keeps the transforms from failing on a
    flaky NPU run. A 4xx, an empty reply, or a malformed response
    is not retried.

    Args:
        system: System prompt.
        user: User prompt.
        max_tokens: Maximum completion tokens.
        temperature: Sampling temperature (0 = deterministic).

    Returns:
        The assistant's reply text, stripped.

    Raises:
        LLMError: The server is unreachable, returns an error, or
            returns no usable content (after the retry, if any).
    """
    import httpx

    for attempt in (1, 2):
        try:
            with httpx.Client(timeout=LLM_TIMEOUT) as client:
                resp = client.post(
                    f"{LLM_BASE_URL}/chat/completions",
                    json={
                        "model": LLM_MODEL,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": user},
                        ],
                        "max_tokens": max_tokens,
                        "temperature": temperature,
                    },
                )
        except httpx.RequestError as exc:
            if attempt == 1:
                _log.warning("LLM request failed (%s); retrying once", exc)
                time.sleep(5)
                continue
            raise LLMError(
                f"LLM server unreachable at {LLM_BASE_URL}: {exc}. "
                "Start the FLM service on the Kali box "
                "(systemctl --user start flm.service)."
            ) from exc
        if resp.status_code != 200:
            if resp.status_code >= 500 and attempt == 1:
                _log.warning(
                    "LLM server returned HTTP %s; retrying once",
                    resp.status_code,
                )
                time.sleep(5)
                continue
            raise LLMError(
                f"LLM server returned HTTP {resp.status_code}: "
                f"{resp.text[:200]}"
            )
        try:
            data = resp.json()
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LLMError(
                f"LLM server returned an unexpected response: "
                f"{resp.text[:200]}"
            ) from exc
        text = (text or "").strip()
        if not text:
            raise LLMError("LLM server returned an empty reply.")
        return text
    raise LLMError("LLM server did not return a usable reply.")


def build_docket_summary_prompt(
    case_number: str,
    style: str | None,
    case_type: str | None,
    docket_text: str,
) -> tuple[str, str]:
    """System + user prompt for a docket summary."""
    system = (
        "You are an investigator's assistant summarizing an Indiana "
        "court docket. Write a short factual summary: what the case "
        "is about, the key events in order, and the current status "
        "or outcome. Use only facts that appear in the docket. Do "
        "not invent dates, charges, or outcomes. If the docket does "
        "not show an outcome, say so. 3-6 sentences, plain language."
    )
    header = [f"Case: {case_number}"]
    if style:
        header.append(f"Style: {style}")
    if case_type:
        header.append(f"Type: {case_type}")
    user = "\n".join(header) + "\n\nDocket:\n" + docket_text[:4000]
    return system, user


def build_relationship_prompt(
    subject_name: str,
    subject_facts: str,
    people_text: str,
    marriage_text: str | None = None,
    subject_age: int | None = None,
) -> tuple[str, str]:
    """System + user prompt for relationship inference.

    The model must evaluate EVERY person on the list, not just the
    most obvious one: a parent, sibling or child is as much a find
    as a spouse, and stopping after the first match loses real
    relationships (v2 returned only the spouse). Inference rules,
    in priority order: a person named as the subject's spouse on a
    marriage license IS the spouse, even if they now share the
    subject's surname (a married name) — never call a spouse a
    sibling; same surname + age within ~15 years = likely sibling;
    same surname + 20-40 years older = likely parent; same surname
    + 20-40 years younger = likely child; a person with a different
    surname who shared the subject's addresses = likely spouse;
    otherwise use 'other' only with concrete evidence. When the
    subject's age is known the age bands are spelled out as
    concrete numbers, so the model does not have to do the
    arithmetic itself.

    Args:
        subject_name: The subject's full name.
        subject_facts: One-line facts about the subject.
        people_text: One line per related person.
        marriage_text: Marriage-record lines (``- Spouse: <name>,
            married <date> (<county> County)``), or None when no
            marriage records were found.
        subject_age: The subject's age in years, when known.
    """
    if subject_age is not None:
        lo_sib, hi_sib = subject_age - 15, subject_age + 15
        lo_par, hi_par = subject_age + 20, subject_age + 40
        lo_ch, hi_ch = max(subject_age - 40, 0), subject_age - 20
        age_rules = (
            f"The subject is {subject_age}. Use these age bands: "
            f"same surname and age {lo_sib}-{hi_sib} suggests "
            f"sibling; same surname and age {lo_par}-{hi_par} "
            f"suggests parent; same surname and age {lo_ch}-{hi_ch} "
            f"suggests child."
        )
    else:
        age_rules = (
            "Otherwise use these rules: same surname and age within "
            "about 15 years suggests sibling; same surname and "
            "20-40 years older suggests parent; same surname and "
            "20-40 years younger suggests child; a different "
            "surname with a shared address history suggests spouse."
        )
    system = (
        "You are an investigator's assistant inferring family "
        "relationships from public-records data. Return ONLY a JSON "
        "list, no other text. Work through EVERY person in the list "
        "below, one by one, and include EACH person where you can "
        "infer a specific relationship — spouse, sibling, parent, "
        "child, or other with concrete evidence. Do not stop after "
        "the first match; a parent, sibling or child is as much a "
        "find as a spouse. OMIT only the people where no rule fits; "
        "do not include them as 'relative' or 'associate'. Format: "
        '[{"name": "<person name>", "relationship": "<one of '
        'spouse, sibling, parent, child, other>", "evidence": "<one '
        'sentence, citing the facts you used>"}]. '
        "Marriage records are authoritative: a person named as the "
        "subject's spouse on a marriage license IS the spouse, even "
        "if they now share the subject's surname (a married name). "
        "Never call a spouse a sibling. " + age_rules + " Use only "
        "the people listed. Do not invent people."
    )
    user = (
        f"Subject: {subject_name}\n{subject_facts}\n\n"
        f"Related people:\n{people_text}"
    )
    if marriage_text:
        user += f"\n\nMarriage records (authoritative):\n{marriage_text}"
    return system, user


def build_document_summary_prompt(
    case_number: str,
    style: str | None,
    documents_text: str,
) -> tuple[str, str]:
    """System + user prompt for a case-document summary."""
    system = (
        "You are an investigator's assistant summarizing court case "
        "documents. For each document, say what it is and the key "
        "facts it adds about the case. Use only facts that appear in "
        "the documents. Do not invent dates, amounts, names, or "
        "outcomes. If a document is a form or cover sheet with no "
        "substantive facts, say so in one line. Plain language, one "
        "short paragraph per document, then a 2-3 sentence overall "
        "takeaway at the end."
    )
    header = [f"Case: {case_number}"]
    if style:
        header.append(f"Style: {style}")
    user = "\n".join(header) + "\n\nDocuments:\n" + documents_text[:6000]
    return system, user


def build_profile_summary_prompt(
    subject_name: str,
    profile_text: str,
) -> tuple[str, str]:
    """System + user prompt for a person profile summary."""
    system = (
        "You are an investigator's assistant writing a briefing on a "
        "person from public-records data. Write a concise brief with "
        "short sections: identity (name, aliases, age/birth), "
        "whereabouts (current and previous addresses), contacts "
        "(phones, emails), and family and associates. Use only facts "
        "in the profile. Do not invent anything. Flag anything that "
        "looks inconsistent or worth a second look. Plain language, "
        "no more than about 300 words."
    )
    user = f"Subject: {subject_name}\n\nProfile:\n" + profile_text[:5000]
    return system, user


def parse_relationship_json(text: str) -> list[dict]:
    """Parse the relationship-inference JSON list.

    Tolerates a fenced code block. Drops malformed entries and any
    entry whose relationship is outside the vocabulary, so a sloppy
    model reply degrades to fewer inferences rather than bad data.
    """
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1).strip()
    try:
        data = json.loads(cleaned)
    except ValueError:
        # The model may have wrapped the list in prose — take the
        # first JSON array in the reply.
        match = re.search(r"\[.*\]", cleaned, re.DOTALL)
        if not match:
            return []
        try:
            data = json.loads(match.group(0))
        except ValueError:
            return []
    if not isinstance(data, list):
        return []
    out = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        name = (entry.get("name") or "").strip()
        relationship = (entry.get("relationship") or "").strip().lower()
        evidence = (entry.get("evidence") or "").strip()
        if not name or relationship not in RELATIONSHIP_VALUES:
            continue
        out.append(
            {
                "name": name,
                "relationship": relationship,
                "evidence": evidence,
            }
        )
    return out
