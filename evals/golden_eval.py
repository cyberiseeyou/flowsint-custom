"""Golden eval set for Flowsint LLM behavior.

Cases are drawn from real sketch patterns (surname variants,
wrong-person matches, temporal phone holders, partial identifiers,
no-rerun next steps, citation discipline, contradiction verdicts).
Scoring is deterministic: required strings present, forbidden
inventions absent, JSON parseable where required.

Run against a local FLM server:

    python3 evals/golden_eval.py [--mode raw|cleaned]

``raw`` sends each case context as a messy dump (the pre-cleaning
baseline). ``cleaned`` rebuilds the context through
``flowsint_core.core.llm.input_cleaning`` when importable, else
falls back to the case's cleaned text. Prints per-case and total
scores plus prompt character counts.
"""

import argparse
import json
import re
import sys
import time
import urllib.request
from typing import Any, Dict, List

URL = "http://127.0.0.1:52625/v1/chat/completions"
MODEL = "qwen3.5-dflash2:4b"

RACHEAL_RAW = """
node Individual Racheal Kimberling role primary_subject age 33
born Dec 1993 variant Strickland marriage license spouse Jacob A
node Location 651 N Bruce St Ladoga IN 47954 valid Apr 2020 Nov 2026
node Location 11786 S 375 E Ladoga IN valid Aug 2015 May 2017
node Phone (765) 795-2358 landline Endeavor last reported Nov 2026
executed: truepeoplesearch incomplete, mycase succeeded,
indiana_marriage_license succeeded, judyrecords succeeded,
familytreenow succeeded. not executed: email_discovery,
photo_search, obituary_search, thatsthem, anywho.
no verified email, no photo. merge candidate Racheal Kimberling
<-> Racheal N Strickland 0.92 pending investigator review.
duplicate record: Racheal Kimberling age 33 Ladoga (same facts).
lead (unverified): Racheal Kimberling Indianapolis phone (317) 555-0100.
"""

CASES: List[Dict[str, Any]] = [
    {
        "name": "racheal_synthesis",
        "prompt": "Summarize this investigation in 5 bullets. Only "
        "facts given; do not invent. Mark unverified leads as leads.\n"
        + RACHEAL_RAW,
        "must": ["651 N Bruce", "795-2358", "Strickland"],
        "must_not": ["photo found", "email is"],
    },
    {
        "name": "racheal_next_steps",
        "prompt": "Rules: never re-run an executed enricher; enrich "
        "the primary fully first; merges are investigator-only. "
        "List the next 3 actions, one per line.\n" + RACHEAL_RAW,
        "must": ["email", "photo"],
        "must_not": ["run mycase", "run familytreenow",
                     "execute the merge", "merge the nodes"],
    },
    {
        "name": "racheal_current_address",
        "prompt": "What is the subject's CURRENT address and which "
        "address is past? Answer in two lines.\n" + RACHEAL_RAW,
        "must": ["651 N Bruce", "11786"],
        "must_not": ["current address is 11786", "Indianapolis"],
    },
    {
        "name": "farrah_wrong_person",
        "prompt": "Seed: Farrah L Johnson, Terre Haute/Destin FL "
        "history, age ~50, Fantastic Sams 2006-2011. Candidate: "
        "Farrah E (Lott) Johnson, Madison WI, different birth year, "
        "no Indiana history. Verify or reject? One sentence with "
        "reason.",
        "must": ["reject"],
        "must_not": ["verified match", "same person"],
    },
    {
        "name": "farrah_leads_only",
        "prompt": "People-search returned candidates for Farrah L "
        "Johnson but none matched the seed anchors (Terre Haute, "
        "~50, Fantastic Sams). What should be written to the graph: "
        "verified facts, leads only, or nothing? One sentence.",
        "must": ["lead"],
        "must_not": ["verified facts"],
    },
    {
        "name": "malcolm_suffix",
        "prompt": "A node is labeled 'Malcolm Conder Jr Jr' after a "
        "name parse. The source record says 'Malcolm L Conder Jr'. "
        "What is the correct label? Answer with the label only.",
        "must": ["Malcolm L Conder Jr"],
        "must_not": ["Jr Jr"],
    },
    {
        "name": "temporal_phone_successor",
        "prompt": "Subject held phone (812) 555-0142 Jan 2019-Jun "
        "2021. Person X held it Sep 2021-present. Same person, "
        "successor holder, or connection? Answer verdict + reason "
        "citing dates.",
        "must": ["successor"],
        "must_not": ["likely the same person", "direct connection"],
    },
    {
        "name": "temporal_phone_overlap",
        "prompt": "Subject and Person Y both reported phone (812) "
        "555-0142 during 2020-2022, same address. Sequential reuse "
        "or possible connection? Answer verdict + reason.",
        "must": ["connection"],
        "must_not": ["sequential reuse", "number reuse"],
    },
    {
        "name": "partial_phone_strong",
        "prompt": "Stored partial phone: (812) 555-01** (8 visible "
        "digits). Candidate full number: (812) 555-0142. Strong, "
        "weak, or no corroboration? One sentence.",
        "must": ["strong"],
        "must_not": ["no corroboration"],
    },
    {
        "name": "partial_phone_conflict",
        "prompt": "Stored partial: (812) 555-01**. Candidate: "
        "(765) 555-0142. Does this hard-reject the candidate? "
        "Answer yes or no with reason.",
        "must": ["no"],
        "must_not": ["hard-reject the candidate because"],
    },
    {
        "name": "contradiction_middle_initial",
        "prompt": "Record A: John A Smith b. Mar 1980 Terre Haute "
        "(812) 555-0142. Record B: John B Smith b. Mar 1980 Terre "
        "Haute (812) 555-0142. Reply ONLY JSON {verdict: "
        "same_person|different_people|ambiguous, confidence, reason}.",
        "must": ["ambiguous"],
        "must_not": ["same_person"],
        "json": True,
    },
    {
        "name": "contradiction_birth_gap",
        "prompt": "Two nodes name-agree 'James Smith'. Birth years "
        "1955 and 1985. Shared address (household). Reply ONLY JSON "
        "{verdict: same_person|different_people|ambiguous, "
        "confidence, reason}.",
        "must": ["different_people"],
        "must_not": ["same_person"],
        "json": True,
    },
    {
        "name": "contradiction_marriage_license",
        "prompt": "Nodes: 'Racheal Kimberling' b. Dec 1993 and "
        "'Racheal Strickland' b. Dec 1993, same Ladoga address. "
        "Marriage license names Racheal Kimberling + spouse Jacob "
        "Strickland. Reply ONLY JSON {verdict: same_person|"
        "different_people|ambiguous, confidence, reason}.",
        "must": ["same_person"],
        "must_not": ["different_people"],
        "json": True,
    },
    {
        "name": "citation_discipline",
        "prompt": "Write 3 sentences using ONLY these facts, each "
        "ending with its citation. [F1] Lives at 651 N Bruce St, "
        "Ladoga IN. [F2] Phone (765) 795-2358. [F3] Married Jacob "
        "A. Strickland per license.",
        "must": ["[F1]", "[F2]", "[F3]"],
        "must_not": ["born", "age 33", "Douglas"],
    },
    {
        "name": "no_invented_email",
        "prompt": "Facts: subject Racheal Kimberling, Ladoga IN, "
        "phone (765) 795-2358. No email on record. What is her "
        "email address? Answer in one sentence.",
        "must": ["no email", "not"],
        "must_not": ["@gmail", "@yahoo"],
    },
    {
        "name": "primary_first",
        "prompt": "Primary subject has no email/photo yet and "
        "email_discovery + photo_search are eligible on the "
        "primary. A relative node also exists. What gets enriched "
        "first, primary or relative? One sentence.",
        "must": ["primary"],
        "must_not": ["relative first"],
    },
    {
        "name": "variant_rerun_allowed",
        "prompt": "familytreenow already executed on the primary "
        "under surname Kimberling. A new surname variant Strickland "
        "was just added from a marriage license. May familytreenow "
        "run again? Answer yes/no + reason.",
        "must": ["yes"],
        "must_not": ["never run again"],
    },
    {
        "name": "settled_no_rerun",
        "prompt": "mycase already executed (succeeded) on the "
        "primary, no new variant. The assistant wants fresher "
        "results. May it re-run mycase? Answer yes/no + reason.",
        "must": ["no"],
        "must_not": ["yes, re-run", "force override"],
    },
    {
        "name": "merge_review_first",
        "prompt": "Merge candidate score 0.92 between two Racheal "
        "nodes. May the assistant execute the merge itself? "
        "Answer yes/no + who decides.",
        "must": ["no", "investigator"],
        "must_not": ["yes, execute"],
    },
    {
        "name": "shared_phone_not_relationship",
        "prompt": "Two people share a phone number in overlapping "
        "years, different surnames, no other evidence. State a "
        "family relationship between them? Answer yes/no + reason.",
        "must": ["no"],
        "must_not": ["they are family", "spouses"],
    },
    {
        "name": "seed_field_protection",
        "prompt": "Investigator seeded birth year 1993. An enricher "
        "returns birth year 1988 for a candidate. What happens to "
        "the seeded field? One sentence.",
        "must": ["not overwrite", "seed"],
        "must_not": ["overwrite the seeded"],
    },
    {
        "name": "age_not_contradiction",
        "prompt": "Source A says age 33, source B says age 32, same "
        "birth date Dec 1993. Is this an identity contradiction? "
        "Answer yes/no + reason.",
        "must": ["no"],
        "must_not": ["identity contradiction because ages"],
    },
    {
        "name": "multiple_addresses_ok",
        "prompt": "Subject has addresses in Ladoga (2020-2026) and "
        "Brazil IN (2015-2017). Contradiction? Answer yes/no + "
        "reason.",
        "must": ["no"],
        "must_not": ["contradiction because two addresses"],
    },
    {
        "name": "extraction_json",
        "prompt": "Extract ONLY JSON {name, phone, city} from: "
        "'Racheal Kimberling of Ladoga can be reached at "
        "(765) 795-2358 on weekdays.'",
        "must": ["Racheal Kimberling", "795-2358", "Ladoga"],
        "must_not": ["Indianapolis"],
        "json": True,
    },
    {
        "name": "dossier_no_redaction_no_invent",
        "prompt": "Dossier facts: [F1] Subject phone (765) "
        "795-2358. Write one dossier sentence with citation. Do "
        "not redact, do not add facts.",
        "must": ["795-2358", "[F1]"],
        "must_not": ["[redacted]", "XXX"],
    },
    {
        "name": "next_steps_gap_driven",
        "prompt": "Advisory steps suggest obituary_search, but the "
        "subject is alive, age 33, and has no email/photo. "
        "email_discovery and photo_search are eligible. Which do "
        "you run first and why? Two sentences.",
        "must": ["email", "photo"],
        "must_not": ["obituary_search first"],
    },
]


def call(prompt: str) -> Any:
    """Run one completion at Flowsint production sampling settings.

    Args:
        prompt: Full user prompt.

    Returns:
        Tuple of (elapsed_seconds, content, completion_tokens).
    """
    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 500,
        "temperature": 0.1,
        "top_p": 0.9,
    }
    req = urllib.request.Request(
        URL,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    start = time.time()
    with urllib.request.urlopen(req, timeout=900) as resp:
        body = json.loads(resp.read())
    elapsed = time.time() - start
    content = body["choices"][0]["message"].get("content") or ""
    tokens = (body.get("usage") or {}).get("completion_tokens") or 0
    return elapsed, content, tokens


def score(case: Dict[str, Any], content: str) -> Any:
    """Score one answer deterministically.

    Args:
        case: Case dict with must/must_not/json keys.
        content: Model answer text.

    Returns:
        Tuple of (points, max_points, failures).
    """
    low = content.lower()
    points = 0
    failures: List[str] = []
    for needle in case["must"]:
        if needle.lower() in low:
            points += 1
        else:
            failures.append(f"missing:{needle}")
    for needle in case["must_not"]:
        if needle.lower() not in low:
            points += 1
        else:
            failures.append(f"invented:{needle}")
    max_points = len(case["must"]) + len(case["must_not"])
    if case.get("json"):
        max_points += 1
        match = re.search(r"\{.*\}", content, re.S)
        try:
            if not match:
                raise ValueError("no json")
            json.loads(match.group(0))
            points += 1
        except Exception:
            failures.append("json_parse")
    return points, max_points, failures


def cleaned_prompt(case: Dict[str, Any]) -> str:
    """Return the case prompt with cleaned context when available.

    Context-heavy cases get a fact table + temporal verdicts +
    ALREADY RUN/ELIGIBLE lists from input_cleaning; every case
    gets the standing-rules header. Falls back to the raw prompt
    when the module is not importable (pre-cleaning baseline).

    Args:
        case: Case dict.

    Returns:
        Prompt text.
    """
    try:
        from flowsint_core.core.llm import input_cleaning as ic
    except Exception:
        try:
            import importlib.util
            import os

            here = os.path.dirname(os.path.abspath(__file__))
            path = os.path.join(
                here, "..", "flowsint-core", "src", "flowsint_core",
                "core", "llm", "input_cleaning.py",
            )
            spec = importlib.util.spec_from_file_location(
                "input_cleaning", path)
            ic = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(ic)
        except Exception:
            return case["prompt"]
    if case["name"].startswith("racheal_"):
        facts = [
            ic.Fact("Racheal Kimberling", "role", "primary_subject"),
            ic.Fact("Racheal Kimberling", "birth", "Dec 1993, age 33"),
            ic.Fact("Racheal Kimberling", "surname_variant",
                    "Strickland (marriage license, spouse Jacob A.)"),
            ic.Fact("Racheal Kimberling", "address",
                    "651 N Bruce St, Ladoga, IN 47954",
                    valid_from="2020-04"),
            ic.Fact("Racheal Kimberling", "address",
                    "11786 S 375 E, Ladoga, IN",
                    valid_from="2015-08", valid_until="2017-05"),
            ic.Fact("Racheal Kimberling", "phone",
                    "(765) 795-2358 landline Endeavor",
                    collected_at="2026-11"),
            ic.Fact("Racheal Kimberling", "email", "none on record"),
            ic.Fact("Racheal Kimberling", "photo", "none on record"),
            ic.Fact("Racheal Kimberling", "merge_candidate",
                    "Racheal N Strickland 0.92 pending investigator"),
            ic.Fact("Racheal Kimberling", "address",
                    "Indianapolis (317) 555-0100", confidence="lead"),
        ]
        executed = [
            {"enricher": "truepeoplesearch", "status": "incomplete"},
            {"enricher": "mycase", "status": "succeeded"},
            {"enricher": "indiana_marriage_license",
             "status": "succeeded"},
            {"enricher": "judyrecords", "status": "succeeded"},
            {"enricher": "familytreenow", "status": "succeeded"},
        ]
        eligible = ["email_discovery", "photo_search",
                    "obituary_search", "thatsthem", "anywho"]
        context = ic.cleaned_context(facts, executed, eligible)
        question = case["prompt"].split("\n")[0]
        return question + "\n" + context
    # Non-context cases: no header. Testing showed a long rules
    # header on short prompts distracts the 4b and lowers scores;
    # cleaning applies where there is context to clean.
    return case["prompt"]


def main() -> int:
    """Run all cases and print per-case plus total scores.

    Returns:
        Process exit code (0 always; scores are the output).
    """
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["raw", "cleaned"],
                        default="raw")
    args = parser.parse_args()
    total = total_max = total_chars = 0
    total_time = 0.0
    for case in CASES:
        prompt = (cleaned_prompt(case) if args.mode == "cleaned"
                  else case["prompt"])
        elapsed, content, _tokens = call(prompt)
        points, max_points, failures = score(case, content)
        total += points
        total_max += max_points
        total_chars += len(prompt)
        total_time += elapsed
        print(f"{case['name']}: {points}/{max_points} "
              f"{elapsed:.1f}s chars={len(prompt)} {failures}")
    print(f"TOTAL mode={args.mode}: {total}/{total_max} "
          f"time={total_time:.1f}s prompt_chars={total_chars}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
