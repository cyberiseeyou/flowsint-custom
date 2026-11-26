#!/usr/bin/env python3
"""
Schneider GIS Beacon Scraper Tool
=================================

A reusable Schneider GIS Beacon lookup utility built around Scrapling's
StealthyFetcher.

Default browser behavior:
    * visible/headful browser
    * installed Google Chrome
    * persistent browser profile
    * semantic page-readiness checks rather than waiting for network-idle

The tool supports:
    * interactive searches with no command-line arguments
    * interactive candidate selection
    * explicit --pick selection
    * automatic best-candidate scoring with --auto-best
    * structured JSON extraction
    * reusable Python APIs for larger applications
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import quote_plus, urlencode, urljoin

try:
    from scrapling.fetchers import StealthyFetcher
    HAS_SCRAPLING = True
except ImportError:
    HAS_SCRAPLING = False

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

@dataclass
class Candidate:
    parcel_id: str
    owner: str | None
    address: str | None
    city: str | None
    state: str | None = None
    area: str | None = None
    detail_url: str = ""
    app_id: str | None = None
    layer_id: str | None = None

@dataclass
class SearchOutcome:
    """Result of a search before a parcel is selected."""
    tool_name: str
    query_address: str
    query_city: str | None
    query_state: str | None
    search_url: str | None = None
    http_status: int | None = None
    candidates: list[Candidate] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

@dataclass
class CandidateScore:
    """Auditable score used by automatic candidate selection."""
    index: int
    score: int
    reasons: list[str]
    candidate: Candidate

    def to_dict(self) -> dict:
        return asdict(self)

@dataclass
class LookupOutcome:
    """Stable result contract for CLI and integrations."""
    tool_name: str
    query_address: str
    query_city: str | None
    query_state: str | None

    search_url: str | None = None
    search_http_status: int | None = None
    candidates: list[Candidate] = field(default_factory=list)
    candidate_scores: list[CandidateScore] = field(default_factory=list)

    # selected | no_match | no_candidates | selection_required |
    # list_only | cancelled | detail_error | search_error
    match_status: str = "selection_required"
    match_found: bool = False

    # explicit_pick | auto_best | interactive | none
    selection_method: str | None = None
    selected_index: int | None = None
    selected_candidate: Candidate | None = None

    parcel: dict | None = None
    structured_document: dict | None = None
    validation: dict | None = None

    detail_http_status: int | None = None
    detail_url: str | None = None
    error: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------

def safe_name(value: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in value).strip("_")

# ---------------------------------------------------------------------------
# Main Tool Class
# ---------------------------------------------------------------------------

class SchneiderBeaconTool:
    TOOL_NAME = "schneider_beacon"
    BASE_URL = "https://beacon.schneidercorp.com"

    def __init__(
        self,
        capture_dir: Path | str = Path("data/captures"),
        headless: bool = False,
        real_chrome: bool = True,
        timeout_ms: int = 60000,
        manual_wait_seconds: int = 120,
        save_html: bool = True,
    ):
        if not HAS_SCRAPLING:
            raise RuntimeError("Scrapling fetchers are not installed.")

        self.capture_dir = Path(capture_dir)
        self.capture_dir.mkdir(parents=True, exist_ok=True)
        self.headless = headless
        self.real_chrome = real_chrome
        self.timeout_ms = timeout_ms
        self.manual_wait_seconds = manual_wait_seconds
        self.save_html = save_html
        self.profile_dir = self.capture_dir / "profile"

    def _browser_kwargs(self) -> dict:
        return {
            "headless": self.headless,
            "wait_selector": "body",
            "timeout": self.timeout_ms,
            "real_chrome": self.real_chrome,
            "user_data_dir": str(self.profile_dir) if self.real_chrome else None,
        }

    def _page_action(self, state: str):
        def action(page):
            page.wait_for_load_state("domcontentloaded")
            # Logic to handle challenges could be added here
        return action

    def _parse_search_results(self, html: str, url: str) -> list[Candidate]:
        """Parse search results grid into Candidates."""
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
        candidates = []

        for tr in soup.find_all("tr"):
            if "footable-row-detail" in tr.get("class", []):
                continue

            tds = tr.find_all("td", recursive=False)
            if not tds:
                continue

            a_tag = None
            for td in tds:
                a_tag = td.find("a", href=re.compile("KeyValue"))
                if a_tag:
                    break

            if not a_tag:
                continue

            parcel_id = a_tag.text.strip()
            detail_url = urljoin(self.BASE_URL, a_tag["href"])

            owner = tds[2].text.strip() if len(tds) > 2 else None
            address = tds[3].text.strip() if len(tds) > 3 else None
            city = tds[4].text.strip() if len(tds) > 4 else None
            area = tds[5].text.strip() if len(tds) > 5 else None
            state = tds[6].text.strip() if len(tds) > 6 else None

            # If the screen was narrow, check the responsive expanded row
            next_tr = tr.find_next_sibling("tr")
            if next_tr and "footable-row-detail" in next_tr.get("class", []):
                for detail_row in next_tr.find_all("div", class_="footable-row-detail-row"):
                    name_div = detail_row.find("div", class_="footable-row-detail-name")
                    val_div = detail_row.find("div", class_="footable-row-detail-value")
                    if name_div and val_div:
                        name = name_div.text.strip().lower()
                        val = val_div.text.strip()
                        if "city" in name and val: city = val
                        if "area" in name and val: area = val
                        if "state" in name and val: state = val
                        if "owner" in name and val: owner = val
                        if "address" in name and val: address = val

            candidates.append(Candidate(
                parcel_id=parcel_id,
                owner=owner,
                address=address,
                city=city,
                state=state,
                area=area,
                detail_url=detail_url
            ))
        return candidates

    def _parse_detail_page(self, html: str) -> dict:
        """Parse all modules and tables on the detail page into a structured dict."""
        from bs4 import BeautifulSoup
        import re
        soup = BeautifulSoup(html, "html.parser")

        doc = {}

        for section in soup.find_all("section"):
            header = section.find(class_="module-header")
            if not header:
                continue

            title_elem = header.find(class_="title")
            if not title_elem:
                continue

            section_title = title_elem.text.strip().replace(" - Assessor's Office", "").replace(" - Auditor's Office", "").replace(" - Treasurer's Office", "").strip()

            tables = section.find_all("table")

            section_data = {}
            list_data = []

            for table in tables:
                thead = table.find("thead")
                tbody = table.find("tbody") or table
                if thead:
                    # It's a grid table
                    headers = []
                    for idx, th in enumerate(thead.find_all(["th", "td"])):
                        txt = th.text.strip()
                        if not txt: txt = f"col_{idx}"
                        headers.append(txt)

                    for tr in tbody.find_all("tr", recursive=False):
                        cells = tr.find_all(["td", "th"], recursive=False)
                        if not cells or len(cells) != len(headers):
                            continue
                        row_data = {}
                        for idx, cell in enumerate(cells):
                            key = headers[idx]
                            row_data[key] = cell.text.strip().replace("\n", " ").replace("\r", " ")
                        list_data.append(row_data)
                else:
                    # Key-Value table
                    rows = tbody.find_all("tr", recursive=False)
                    # Check if it's a 1-column key/value layout (alternating rows)
                    if rows and all(len(tr.find_all(["th", "td"], recursive=False)) == 1 for tr in rows):
                        for i in range(0, len(rows)-1, 2):
                            key = rows[i].text.strip().replace(":", "")
                            val = rows[i+1].text.strip().replace("\n", ", ")
                            val = re.sub(' +', ' ', val)
                            if key: section_data[key] = val
                    else:
                        for tr in rows:
                            cells = tr.find_all(["th", "td", "strong"], recursive=False)
                            if len(cells) == 2:
                                key = cells[0].text.strip().replace(":", "")
                                val = cells[1].text.strip().replace("\n", ", ")
                                val = re.sub(' +', ' ', val)
                                if key: section_data[key] = val
                            elif len(cells) > 2:
                                for i in range(0, len(cells)-1, 2):
                                    key = cells[i].text.strip().replace(":", "")
                                    val = cells[i+1].text.strip().replace("\n", ", ")
                                    if key: section_data[key] = val

            if list_data:
                doc[section_title] = list_data
            elif section_data:
                doc[section_title] = section_data

            # Capture any images (Photos, Sketches, Maps) in this section
            images = []
            for img in section.find_all("img"):
                src = img.get("src") or img.get("mapurl")
                if src and "BeaconClientData" not in src:  # ignore seals/logos
                    images.append(urljoin("https://beacon.schneidercorp.com/", src))
            if images:
                doc[section_title + " Images"] = images

            # Capture any PDFs (like Property Record Card)
            for el in section.find_all(["input", "button", "a"]):
                onclick = el.get("onclick", "")
                if "window.open" in onclick and ".pdf" in onclick.lower():
                    m = re.search(r"window\.open\('([^']+)'", onclick)
                    if m:
                        doc[section_title + " PDF"] = urljoin("https://beacon.schneidercorp.com/", m.group(1))

        # Map fields for Flowsint enricher
        parcel = {}
        parcel["structured_data"] = doc

        if "Summary" in doc:
            parcel["parcel_id"] = doc["Summary"].get("Parcel ID", "")
            # Sometimes non-breaking spaces are parsed weirdly, handle both
            parcel["legal_description"] = doc["Summary"].get("Legal\xa0Description", doc["Summary"].get("Legal Description", ""))

        if "Owner" in doc:
            # Deeded Owner might have address concatenated, just get the first part before the comma
            owner_raw = doc["Owner"].get("Deeded Owner", "")
            parcel["owner"] = owner_raw.split(",")[0].strip() if owner_raw else ""

        if "Valuation" in doc and isinstance(doc["Valuation"], list):
            for row in doc["Valuation"]:
                # The label might be in col_0 or col_1 depending on the layout
                if row.get("col_1", "").lower() == "total" or row.get("col_0", "").lower() == "total":
                    val_str = row.get("01/01/2025", row.get("col_2", "")).replace("$", "").replace(",", "")
                    try:
                        parcel["assessed_value"] = float(val_str)
                    except ValueError:
                        pass
                    break

        return parcel

    def lookup(
        self,
        address: str,
        city: str | None = None,
        state: str | None = None,
        *,
        pick: int | None = None,
        auto_select_best: bool = False,
        interactive: bool = False,
        display_candidates: bool = False,
        list_only: bool = False,
    ) -> LookupOutcome:

        outcome = LookupOutcome(
            tool_name=self.TOOL_NAME,
            query_address=address,
            query_city=city,
            query_state=state,
        )

        params = {"address": address.title()}
        if city:
            params["city"] = city.title()
        if state:
            state = state.strip()
            # Map common 2-letter state codes to full names
            state_map = {
                "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
                "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia",
                "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa",
                "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
                "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri",
                "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey",
                "NM": "New Mexico", "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio",
                "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
                "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
                "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming"
            }
            if len(state) == 2:
                state = state_map.get(state.upper(), state)
            params["state"] = state.title()

        search_url = f"{self.BASE_URL}/Search/Advanced?{urlencode(params)}"
        outcome.search_url = search_url

        try:
            results = StealthyFetcher.fetch(
                search_url,
                page_action=self._page_action("search"),
                **self._browser_kwargs(),
            )
            outcome.search_http_status = results.status
            html = results.body.decode("utf-8", errors="replace")

            candidates = self._parse_search_results(html, search_url)
            outcome.candidates = candidates

        except Exception as exc:
            outcome.match_status = "search_error"
            outcome.error = str(exc)
            return outcome

        if not candidates:
            outcome.match_status = "no_candidates"
            return outcome

        if list_only:
            outcome.match_status = "list_only"
            return outcome

        selected_idx = None
        selection_method = "none"

        if auto_select_best:
            best_score = -1
            best_idx = 0
            best_reasons = []

            for idx, cand in enumerate(candidates):
                score = 0
                reasons = []

                if cand.address and address and cand.address.lower() == address.lower():
                    score += 50
                    reasons.append("Exact address match")
                elif cand.address and address and address.lower() in cand.address.lower():
                    score += 20
                    reasons.append("Partial address match")

                if cand.city and city and cand.city.lower() == city.lower():
                    score += 30
                    reasons.append("City match")

                if cand.state and state and cand.state.lower() == state.lower():
                    score += 20
                    reasons.append("State match")

                # if everything is hidden behind limited access, score by index
                if score == 0:
                    score = 10 - idx
                    reasons.append("Fallback positional scoring")

                if score > best_score:
                    best_score = score
                    best_idx = idx
                    best_reasons = reasons

            selected_idx = best_idx
            selection_method = "auto_best"
            outcome.candidate_scores = [
                CandidateScore(best_idx, best_score, best_reasons, candidates[best_idx])
            ]
        elif pick is not None:
            if 0 <= pick < len(candidates):
                selected_idx = pick
                selection_method = "explicit_pick"
        elif interactive:
            print("\nFound Candidates:")
            for i, cand in enumerate(candidates):
                print(f"  [{i}] {cand.parcel_id} | {cand.owner} | {cand.address}")
            try:
                choice = input(f"\nSelect a candidate [0-{len(candidates)-1}] (or press Enter to skip): ").strip()
                if choice.isdigit() and 0 <= int(choice) < len(candidates):
                    selected_idx = int(choice)
                    selection_method = "interactive"
                else:
                    outcome.match_status = "cancelled"
                    return outcome
            except (EOFError, KeyboardInterrupt):
                outcome.match_status = "cancelled"
                return outcome

        if selected_idx is None:
            outcome.match_status = "selection_required"
            return outcome

        candidate = candidates[selected_idx]
        outcome.selected_index = selected_idx
        outcome.selected_candidate = candidate
        outcome.selection_method = selection_method

        try:
            detail_res = StealthyFetcher.fetch(
                candidate.detail_url,
                page_action=self._page_action("detail"),
                **self._browser_kwargs(),
            )
            outcome.detail_http_status = detail_res.status
            detail_html = detail_res.body.decode("utf-8", errors="replace")

            parcel_data = self._parse_detail_page(detail_html)
            # Add the selected candidate's ID if we didn't find one on the page
            if not parcel_data.get("parcel_id"):
                parcel_data["parcel_id"] = candidate.parcel_id

            outcome.parcel = parcel_data
            outcome.structured_document = parcel_data
            outcome.match_status = "selected"
            outcome.match_found = True

        except Exception as exc:
            outcome.match_status = "detail_error"
            outcome.error = str(exc)

        return outcome

# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Schneider GIS Beacon Scraper")
    parser.add_argument("--address", help="Address to search")
    parser.add_argument("--city", help="City to search")
    parser.add_argument("--state", help="State to search")
    parser.add_argument("--pick", type=int, help="Automatically pick candidate at index N")
    parser.add_argument("--auto-best", action="store_true", help="Auto-select best candidate")
    parser.add_argument("--list-only", action="store_true", help="Fetch list only, no details")
    parser.add_argument("--no-interactive", action="store_true", help="Disable prompt")
    parser.add_argument("--headless", action="store_true", help="Run headless")
    parser.add_argument("--bundled-browser", action="store_true", help="Don't use persistent Chrome profile")
    parser.add_argument("--capture-dir", type=Path, default=Path("data/captures"), help="Capture directory")
    return parser

def save_lookup_outcome(outcome: LookupOutcome, capture_dir: Path) -> Path:
    path = capture_dir / f"{safe_name(outcome.query_address)}_lookup.json"
    path.write_text(
        json.dumps(outcome.to_dict(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return path

def main() -> int:
    args = build_parser().parse_args()

    address = args.address
    if not address:
        try:
            address = input("Address: ").strip()
            city = input("City: ").strip() or None
            state = input("State: ").strip() or None
        except (KeyboardInterrupt, EOFError):
            return 130
    else:
        city = args.city
        state = args.state

    headless = bool(args.headless)
    real_chrome = not bool(args.bundled_browser)

    tool = SchneiderBeaconTool(
        capture_dir=args.capture_dir,
        headless=headless,
        real_chrome=real_chrome,
    )

    print(f"[*] querying Schneider for: {address}")

    try:
        outcome = tool.lookup(
            address,
            city,
            state,
            pick=args.pick,
            auto_select_best=args.auto_best,
            interactive=not args.no_interactive and not args.auto_best and args.pick is None,
            list_only=args.list_only,
        )
    except KeyboardInterrupt:
        print("\nCancelled.")
        return 130

    outcome_path = save_lookup_outcome(outcome, args.capture_dir)
    print(f"[*] lookup outcome -> {outcome_path}")

    if outcome.match_status == "selected" and outcome.parcel:
        print("    ----- parsed summary -----")
        print(f"    Parcel ID: {outcome.parcel.get('parcel_id')}")
        print(f"    Owner:     {outcome.parcel.get('owner')}")
        print(f"    Assessed:  {outcome.parcel.get('assessed_value')}")
        return 0

    return 1

if __name__ == "__main__":
    raise SystemExit(main())
