#!/usr/bin/env python3
"""
Maltego Transform — TruePeopleSearch person fan-out
===================================================

Input : maltego.Person (or any entity whose value is a name).
Output: candidates, current + previous addresses, phones, emails,
        possible relatives, possible associates.

Only the *default* (person) flow of tps.py is used here. Phone /
address / email reverse lookups are intentionally not handled.

Env vars (all optional):
  TPS_CAPTURE_DIR   capture/profile dir        (default: ~/.maltego/tps)
  TPS_HEADLESS      "0" → visible browser      (default: headless)
  TPS_REAL_CHROME   "0" → bundled browser      (default: installed Chrome)
  TPS_TIMEOUT_MS    navigation timeout         (default: 60000)
  TPS_MANUAL_WAIT   manual-CAPTCHA wait (s)    (default: 120)
  TPS_SAVE_HTML     "1" → dump HTML snapshots  (default: off)
  TPS_MIN_SCORE     drop candidates below this (default: 0 = keep all)
"""

from __future__ import annotations

import os
from pathlib import Path

from extensions import registry
from maltego_trx.entities import Email, Location, Person, PhoneNumber
from maltego_trx.maltego import MaltegoMsg, MaltegoTransform
from maltego_trx.transform import DiscoverableTransform

from tps import TruePeopleSearch

# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _clean_str(value) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def _int_or_none(value) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _format_address(addr: dict | None) -> str | None:
    """Render an address record as 'Street, City, ST 12345'."""
    if not isinstance(addr, dict):
        return None

    street = _clean_str(addr.get("street"))
    city = _clean_str(addr.get("city"))
    state = _clean_str(addr.get("state"))
    zipc = _clean_str(addr.get("zip"))

    if not any((street, city, state, zipc)):
        return None

    tail = " ".join(p for p in (state, zipc) if p)  # "IN 47805"
    line2 = ", ".join(p for p in (city, tail) if p)  # "Terre Haute, IN 47805"
    if street and line2:
        return f"{street}, {line2}"
    return street or line2


def _add_address_props(ent, addr: dict) -> None:
    for fld, disp, key in (
        ("location.street", "Street", "street"),
        ("location.city", "City", "city"),
        ("location.state", "State", "state"),
        ("location.zip", "ZIP", "zip"),
        ("location.county", "County", "county"),
    ):
        v = _clean_str(addr.get(key))
        if v:
            ent.addProperty(fld, disp, "strict", v)


# ---------------------------------------------------------------------------
# transform
# ---------------------------------------------------------------------------


@registry.register_transform(
    display_name="TPS Person Search",
    input_entity="maltego.Person",
    description="Search TruePeopleSearch for a person and fan out candidates, addresses, phones, emails, relatives and associates.",
    output_entities=[
        "maltego.Person",
        "maltego.Location",
        "maltego.PhoneNumber",
        "maltego.EmailAddress",
    ],
)
class TPSPersonSearch(DiscoverableTransform):
    @classmethod
    def create_entities(cls, request: MaltegoMsg, response: MaltegoTransform) -> None:
        # --- inputs ----------------------------------------------------
        name = (
            _clean_str(request.getProperty("person.fullname"))
            or _clean_str(request.getProperty("person.name"))
            or _clean_str(request.Value)
        )
        location = _clean_str(request.getProperty("person.location")) or _clean_str(
            request.getProperty("location.full")
        )
        query_age = _int_or_none(request.getProperty("person.age"))

        if not name:
            response.addUIMessage(
                "No person name in input. Set person.fullname / person.name "
                "or provide the name as the entity value.",
                messageType="FatalError",
            )
            return

        # --- runtime config -------------------------------------------
        capture_dir = Path(
            os.environ.get("TPS_CAPTURE_DIR", "~/.maltego/tps")
        ).expanduser()
        headless = os.environ.get("TPS_HEADLESS", "1") != "0"
        real_chrome = os.environ.get("TPS_REAL_CHROME", "1") != "0"
        save_html = os.environ.get("TPS_SAVE_HTML", "0") == "1"
        timeout_ms = int(os.environ.get("TPS_TIMEOUT_MS", "60000"))
        manual_wait = int(os.environ.get("TPS_MANUAL_WAIT", "120"))
        min_score = int(os.environ.get("TPS_MIN_SCORE", "0"))

        tps = TruePeopleSearch(
            capture_dir=capture_dir,
            headless=headless,
            real_chrome=real_chrome,
            timeout_ms=timeout_ms,
            manual_wait_seconds=manual_wait,
            save_html=save_html,
        )

        # --- lookup ----------------------------------------------------
        try:
            outcome = tps.lookup(
                subject_name=name,
                citystatezip=location,
                query_age=query_age,
                auto_select_best=True,
                interactive=False,
                prompt_for_missing=False,
                display_candidates=False,
                list_only=False,
            )
        except Exception as exc:  # noqa: BLE001
            response.addUIMessage(
                f"TPS lookup failed: {type(exc).__name__}: {exc}",
                messageType="PartialError",
            )
            return

        response.addUIMessage(
            f"Search status: {outcome.match_status} "
            f"({len(outcome.candidates)} candidate(s) from results page)",
            messageType="Inform",
        )

        if not outcome.match_found:
            return

        person = outcome.person or {}
        selected_index = outcome.selected_index

        # ---------------------------------------------------------------
        # 1) candidate fan-out (dedupe by detail URL, honour min_score)
        # ---------------------------------------------------------------
        seen_candidate_urls: set[str] = set()
        emitted_candidates = 0

        for score in outcome.candidate_scores:
            cand = score.candidate

            if not _clean_str(cand.name):
                continue
            if score.score < min_score and score.index != selected_index:
                continue
            if cand.detail_url in seen_candidate_urls:
                continue
            seen_candidate_urls.add(cand.detail_url)

            ent = response.addEntity(Person, cand.name)
            if cand.detail_url:
                ent.addProperty(
                    "tps.detail_url", "TPS Detail URL", "strict", cand.detail_url
                )
            if cand.age is not None:
                ent.addProperty("person.age", "Age", "strict", str(cand.age))
            if cand.current_city:
                ent.addProperty("location.city", "City", "strict", cand.current_city)
            if cand.current_state:
                ent.addProperty("location.state", "State", "strict", cand.current_state)
            ent.addProperty("tps.score", "TPS Score", "loose", str(score.score))
            ent.addProperty(
                "tps.match",
                "Selected",
                "strict",
                "true" if score.index == selected_index else "false",
            )
            if score.reasons:
                ent.addProperty(
                    "tps.score_reasons",
                    "Score reasons",
                    "loose",
                    "; ".join(score.reasons),
                )

            ent.setLinkLabel(f"TPS candidate (score {score.score})")
            if score.index == selected_index:
                ent.setWeight(100)
                # Put the background summary on the note for the selected record
                bg = _clean_str(person.get("background_profile"))
                if bg:
                    ent.setNote(bg[:500])
            else:
                ent.setWeight(max(20, min(80, 20 + score.score // 5)))

            emitted_candidates += 1

        # ---------------------------------------------------------------
        # 2) current address
        # ---------------------------------------------------------------
        current_addr = person.get("current_address")
        current_val = _format_address(current_addr)
        seen_addresses: set[str] = set()

        if current_val:
            seen_addresses.add(current_val.casefold())
            ent = response.addEntity(Location, current_val)
            _add_address_props(ent, current_addr or {})
            ent.setLinkLabel("Current address")
            ent.setWeight(90)

        # ---------------------------------------------------------------
        # 3) previous addresses (dedupe against current)
        # ---------------------------------------------------------------
        for prev in person.get("previous_addresses", []) or []:
            value = _format_address(prev)
            if not value:
                continue
            key = value.casefold()
            if key in seen_addresses:
                continue
            seen_addresses.add(key)

            ent = response.addEntity(Location, value)
            _add_address_props(ent, prev)

            period = prev.get("reported_period") or {}
            raw_period = _clean_str(period.get("raw"))
            if raw_period:
                ent.addProperty(
                    "tps.reported_period",
                    "Reported period",
                    "loose",
                    raw_period,
                )
            ent.setLinkLabel("Previous address")
            ent.setWeight(60)

        # ---------------------------------------------------------------
        # 4) phones
        # ---------------------------------------------------------------
        seen_phones: set[str] = set()
        for phone in person.get("phones", []) or []:
            number = _clean_str(phone.get("number"))
            if not number:
                continue
            norm = number.lower()
            if norm in seen_phones:
                continue
            seen_phones.add(norm)

            ent = response.addEntity(PhoneNumber, number)
            if phone.get("type"):
                ent.addProperty("phone.type", "Type", "loose", phone["type"])
            if phone.get("carrier"):
                ent.addProperty("phone.carrier", "Carrier", "loose", phone["carrier"])
            if phone.get("last_reported"):
                ent.addProperty(
                    "tps.last_reported",
                    "Last reported",
                    "loose",
                    phone["last_reported"],
                )
            ent.addProperty(
                "tps.possible_primary",
                "Possible primary",
                "strict",
                "true" if phone.get("possible_primary") else "false",
            )
            if phone.get("url"):
                ent.addProperty(
                    "tps.detail_url", "TPS Detail URL", "strict", phone["url"]
                )

            ent.setLinkLabel(
                f"Phone ({phone['type']})" if phone.get("type") else "Phone"
            )
            ent.setWeight(85 if phone.get("possible_primary") else 70)

        # ---------------------------------------------------------------
        # 5) emails
        # ---------------------------------------------------------------
        seen_emails: set[str] = set()
        for email in person.get("emails", []) or []:
            value = _clean_str(email)
            if not value:
                continue
            norm = value.lower()
            if norm in seen_emails:
                continue
            seen_emails.add(norm)

            ent = response.addEntity(Email, value)
            ent.setLinkLabel("Email")
            ent.setWeight(60)

        # ---------------------------------------------------------------
        # 6) relatives + associates (dedupe by name)
        # ---------------------------------------------------------------
        seen_people: set[str] = set()
        for section, label, rel_label, default_weight in (
            ("possible_relatives", "Possible relative", "relative", 40),
            ("possible_associates", "Possible associate", "associate", 30),
        ):
            for rel in person.get(section, []) or []:
                rel_name = _clean_str(rel.get("name"))
                if not rel_name:
                    continue

                name_key = rel_name.casefold()
                if name_key in seen_people:
                    continue
                seen_people.add(name_key)

                ent = response.addEntity(Person, rel_name)
                age = _int_or_none(rel.get("age"))
                if age is not None:
                    ent.addProperty("person.age", "Age", "strict", str(age))
                if rel.get("url"):
                    ent.addProperty(
                        "tps.detail_url", "TPS Detail URL", "strict", rel["url"]
                    )
                ent.addProperty("tps.relationship", "Relationship", "strict", rel_label)
                ent.setLinkLabel(label)
                ent.setWeight(default_weight)

        response.addUIMessage(
            f"Emitted {emitted_candidates} candidate(s), "
            f"{len(seen_addresses)} address(es), "
            f"{len(seen_phones)} phone(s), "
            f"{len(seen_emails)} email(s), "
            f"{len(seen_people)} related person(s).",
            messageType="Inform",
        )
