"""Nickname / name-variant handling for OSINT scrapers.

People are often listed under a formal name (James) while Mat searches
for a nickname (Jim), or vice versa. When a name search returns no
results and the first name is a known nickname, the scraper retries
with the formal name.

Also provides street-address extraction (Beacon address search must
send only the street, never city/state/zip) and a collected_at
timestamp helper so every record carries when it was collected.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Dict, List, Optional

# Nickname (lowercase) -> formal first name. Covers the most common
# English nicknames; the formal name is the one most likely on a
# property record, voter roll, or people-search profile.
NICKNAME_TO_FORMAL: Dict[str, str] = {
    "jim": "James",
    "jimmy": "James",
    "jamie": "James",
    "bob": "Robert",
    "bobby": "Robert",
    "rob": "Robert",
    "robbie": "Robert",
    "bert": "Robert",
    "bill": "William",
    "billy": "William",
    "will": "William",
    "willie": "William",
    "liam": "William",
    "tom": "Thomas",
    "tommy": "Thomas",
    "dick": "Richard",
    "rick": "Richard",
    "ricky": "Richard",
    "rich": "Richard",
    "mike": "Michael",
    "mickey": "Michael",
    "mick": "Michael",
    "dave": "David",
    "davey": "David",
    "joe": "Joseph",
    "joey": "Joseph",
    "dan": "Daniel",
    "danny": "Daniel",
    "chris": "Christopher",
    "topher": "Christopher",
    "matt": "Matthew",
    "mattie": "Matthew",
    "nick": "Nicholas",
    "nicky": "Nicholas",
    "sam": "Samuel",
    "sammy": "Samuel",
    "ben": "Benjamin",
    "benny": "Benjamin",
    "alex": "Alexander",
    "al": "Alexander",
    "andy": "Andrew",
    "drew": "Andrew",
    "josh": "Joshua",
    "zach": "Zachary",
    "zack": "Zachary",
    "steve": "Steven",
    "stevie": "Steven",
    "johnny": "John",
    "jack": "John",
    "jake": "John",
    "hank": "Henry",
    "harry": "Henry",
    "charlie": "Charles",
    "chuck": "Charles",
    "chas": "Charles",
    "ed": "Edward",
    "eddie": "Edward",
    "ted": "Edward",
    "teddy": "Edward",
    "fred": "Frederick",
    "freddie": "Frederick",
    "frank": "Francis",
    "frankie": "Francis",
    "george": "George",
    "georgie": "George",
    "greg": "Gregory",
    "jerry": "Gerald",
    "larry": "Lawrence",
    "ron": "Ronald",
    "ronnie": "Ronald",
    "don": "Donald",
    "donnie": "Donald",
    "ray": "Raymond",
    "pete": "Peter",
    "paul": "Paul",
    "pat": "Patrick",
    "patty": "Patrick",
    "tony": "Anthony",
    "vince": "Vincent",
    "vinny": "Vincent",
    "al": "Albert",
    "bert": "Albert",
    "cal": "Calvin",
    "cliff": "Clifford",
    "cory": "Corey",
    "curt": "Curtis",
    "doug": "Douglas",
    "earl": "Earl",
    "ernie": "Ernest",
    "gene": "Eugene",
    "glen": "Glenn",
    "gordon": "Gordon",
    "howard": "Howard",
    "ian": "Ian",
    "ivan": "Ivan",
    "jay": "James",
    "jeff": "Jeffrey",
    "jerome": "Jerome",
    "jesse": "Jesse",
    "jordan": "Jordan",
    "ken": "Kenneth",
    "kenny": "Kenneth",
    "kevin": "Kevin",
    "kyle": "Kyle",
    "larry": "Lawrence",
    "leo": "Leonard",
    "leon": "Leonard",
    "louis": "Louis",
    "lou": "Louis",
    "luke": "Lucas",
    "marc": "Marcus",
    "mark": "Marcus",
    "martin": "Martin",
    "marty": "Martin",
    "marvin": "Marvin",
    "mel": "Melvin",
    "mitch": "Mitchell",
    "nathan": "Nathan",
    "nate": "Nathan",
    "neal": "Neil",
    "nelson": "Nelson",
    "norm": "Norman",
    "ollie": "Oliver",
    "oscar": "Oscar",
    "owen": "Owen",
    "perry": "Perry",
    "phil": "Philip",
    "randy": "Randall",
    "reggie": "Reginald",
    "rex": "Rex",
    "rod": "Rodney",
    "rodney": "Rodney",
    "roland": "Roland",
    "ross": "Ross",
    "roy": "Roy",
    "rudy": "Rudolph",
    "russ": "Russell",
    "ryan": "Ryan",
    "scott": "Scott",
    "sean": "Sean",
    "shane": "Shane",
    "sid": "Sidney",
    "stan": "Stanley",
    "stu": "Stuart",
    "terry": "Terrence",
    "tim": "Timothy",
    "timmy": "Timothy",
    "todd": "Todd",
    "tom": "Thomas",
    "tony": "Anthony",
    "troy": "Troy",
    "tyler": "Tyler",
    "vern": "Vernon",
    "victor": "Victor",
    "wade": "Wade",
    "walt": "Walter",
    "warren": "Warren",
    "wes": "Wesley",
    "wilbur": "Wilbur",
    "willard": "Willard",
    "winston": "Winston",
    "wyatt": "Wyatt",
    "xavier": "Xavier",
    "yancy": "Yancy",
    "zane": "Zane",
    "ada": "Ada",
    "amy": "Amelia",
    "annie": "Anne",
    "barb": "Barbara",
    "barbie": "Barbara",
    "becky": "Rebecca",
    "beth": "Elizabeth",
    "betsy": "Elizabeth",
    "betty": "Elizabeth",
    "bonnie": "Bonnie",
    "carrie": "Caroline",
    "cathy": "Catherine",
    "cindy": "Cynthia",
    "claire": "Claire",
    "connie": "Constance",
    "daisy": "Daisy",
    "debbie": "Deborah",
    "deb": "Deborah",
    "denise": "Denise",
    "diane": "Diane",
    "donna": "Donna",
    "doris": "Doris",
    "edith": "Edith",
    "elaine": "Elaine",
    "ellen": "Eleanor",
    "ellie": "Eleanor",
    "emily": "Emily",
    "emma": "Emma",
    "erica": "Erica",
    "erin": "Erin",
    "esther": "Esther",
    "evelyn": "Evelyn",
    "faith": "Faith",
    "fannie": "Frances",
    "faye": "Faye",
    "flora": "Flora",
    "gabby": "Gabrielle",
    "gail": "Abigail",
    "gina": "Regina",
    "ginger": "Virginia",
    "gladys": "Gladys",
    "gloria": "Gloria",
    "grace": "Grace",
    "gwen": "Gwendolyn",
    "hannah": "Hannah",
    "harriet": "Harriet",
    "hazel": "Hazel",
    "heather": "Heather",
    "helen": "Helen",
    "henrietta": "Henrietta",
    "holly": "Holly",
    "ida": "Ida",
    "irene": "Irene",
    "iris": "Iris",
    "isabel": "Isabel",
    "jackie": "Jacqueline",
    "jamie": "James",
    "janet": "Janet",
    "janice": "Janice",
    "jean": "Jean",
    "jennie": "Jennifer",
    "jenny": "Jennifer",
    "jessica": "Jessica",
    "jessie": "Jessica",
    "jill": "Jillian",
    "joan": "Joan",
    "joanna": "Joanna",
    "jodi": "Jodi",
    "jody": "Judith",
    "joyce": "Joyce",
    "judy": "Judith",
    "julia": "Julia",
    "julie": "Julia",
    "june": "June",
    "kara": "Kara",
    "karen": "Karen",
    "kate": "Katherine",
    "kathy": "Katherine",
    "katie": "Katherine",
    "kay": "Katherine",
    "kelly": "Kelly",
    "kim": "Kimberly",
    "kristen": "Kristen",
    "kristin": "Kristin",
    "kristina": "Kristina",
    "laura": "Laura",
    "laurie": "Laura",
    "leah": "Leah",
    "lena": "Lena",
    "lillian": "Lillian",
    "linda": "Linda",
    "lindsay": "Lindsay",
    "lisa": "Lisa",
    "liz": "Elizabeth",
    "lizzie": "Elizabeth",
    "lois": "Lois",
    "lora": "Laura",
    "lorraine": "Lorraine",
    "louise": "Louise",
    "lucy": "Lucy",
    "lydia": "Lydia",
    "lynn": "Lynn",
    "maggie": "Margaret",
    "mamie": "Mary",
    "mandy": "Amanda",
    "mara": "Mara",
    "marcella": "Marcella",
    "margaret": "Margaret",
    "margie": "Margaret",
    "maria": "Maria",
    "marian": "Marian",
    "marie": "Marie",
    "marilyn": "Marilyn",
    "marion": "Marion",
    "marjorie": "Marjorie",
    "marlene": "Marlene",
    "marsha": "Marsha",
    "martha": "Martha",
    "martina": "Martina",
    "mary": "Mary",
    "maureen": "Maureen",
    "maxine": "Maxine",
    "may": "May",
    "megan": "Megan",
    "melanie": "Melanie",
    "melinda": "Melinda",
    "melissa": "Melissa",
    "meredith": "Meredith",
    "mildred": "Mildred",
    "mindy": "Melinda",
    "minnie": "Minnie",
    "miriam": "Miriam",
    "misty": "Misty",
    "molly": "Mary",
    "mona": "Mona",
    "monica": "Monica",
    "nadia": "Nadia",
    "nancy": "Nancy",
    "naomi": "Naomi",
    "natalie": "Natalie",
    "nellie": "Eleanor",
    "nina": "Nina",
    "nora": "Nora",
    "norma": "Norma",
    "olga": "Olga",
    "olive": "Olive",
    "olivia": "Olivia",
    "ollie": "Oliver",
    "opal": "Opal",
    "pam": "Pamela",
    "pamela": "Pamela",
    "patricia": "Patricia",
    "patsy": "Patricia",
    "patti": "Patricia",
    "paula": "Paula",
    "pauline": "Pauline",
    "pearl": "Pearl",
    "peggy": "Margaret",
    "penny": "Penelope",
    "phoebe": "Phoebe",
    "phyllis": "Phyllis",
    "priscilla": "Priscilla",
    "rachel": "Rachel",
    "ramona": "Ramona",
    "rebecca": "Rebecca",
    "regina": "Regina",
    "rene": "Rene",
    "rhonda": "Rhonda",
    "rita": "Rita",
    "roberta": "Roberta",
    "rosa": "Rosa",
    "rosalie": "Rosalie",
    "rose": "Rose",
    "rosemary": "Rosemary",
    "roxanne": "Roxanne",
    "ruby": "Ruby",
    "ruth": "Ruth",
    "sadie": "Sarah",
    "sally": "Sarah",
    "samantha": "Samantha",
    "sandra": "Sandra",
    "sandy": "Sandra",
    "sara": "Sarah",
    "sarah": "Sarah",
    "shannon": "Shannon",
    "sharon": "Sharon",
    "sheila": "Sheila",
    "shelly": "Michelle",
    "shelley": "Michelle",
    "sherri": "Sherry",
    "sherry": "Sherry",
    "shirley": "Shirley",
    "sonia": "Sonia",
    "sonya": "Sonia",
    "sophia": "Sophia",
    "sophie": "Sophia",
    "stacey": "Stacey",
    "stacy": "Stacey",
    "stella": "Stella",
    "stephanie": "Stephanie",
    "sue": "Susan",
    "susan": "Susan",
    "suzanne": "Suzanne",
    "sylvia": "Sylvia",
    "tabitha": "Tabitha",
    "tamara": "Tamara",
    "tami": "Tamara",
    "tanya": "Tanya",
    "tara": "Tara",
    "teresa": "Teresa",
    "terri": "Teresa",
    "tessa": "Tessa",
    "thea": "Thea",
    "theresa": "Theresa",
    "tiffany": "Tiffany",
    "tina": "Christina",
    "tracy": "Tracy",
    "valerie": "Valerie",
    "vanessa": "Vanessa",
    "vera": "Vera",
    "veronica": "Veronica",
    "vicki": "Victoria",
    "vickie": "Victoria",
    "victoria": "Victoria",
    "violet": "Violet",
    "virginia": "Virginia",
    "vivian": "Vivian",
    "wanda": "Wanda",
    "wilma": "Wilma",
    "winifred": "Winifred",
    "yvonne": "Yvonne",
    "yvette": "Yvette",
    "zoe": "Zoe",
}


def formal_first_name(first: str) -> Optional[str]:
    """Return the formal first name for a nickname, or None.

    E.g. formal_first_name("Jim") -> "James". Returns None when the
    name is not a known nickname (or is already formal).
    """
    if not first:
        return None
    formal = NICKNAME_TO_FORMAL.get(first.strip().lower())
    if formal and formal.lower() != first.strip().lower():
        return formal
    return None


def name_variants(first: str, last: str) -> List[str]:
    """Return the name variants to try for a search, formal first.

    E.g. name_variants("Jim", "Behnke") -> ["James Behnke", "Jim Behnke"].
    When the first name is not a known nickname, returns just the
    given name.
    """
    first = (first or "").strip()
    last = (last or "").strip()
    if not first or not last:
        return []
    formal = formal_first_name(first)
    if formal:
        return [f"{formal} {last}", f"{first} {last}"]
    return [f"{first} {last}"]


def split_name(full_name: str) -> Dict[str, str]:
    """Split a full name into first / middle / last parts.

    Delegates to the shared parser (name_normalization):
    comma form, generational suffixes, and the
    initial+surname defect are handled there, identically
    across host, enrichers, and core.
    """
    try:
        import name_normalization as _nn

        parsed = _nn.parse_person_name(full_name=full_name)
        return {
            "first": parsed["first_name"],
            "middle": parsed["middle_name"],
            "last": parsed["last_name"],
        }
    except Exception:  # noqa: BLE001 - fallback keeps old behavior
        parts = (full_name or "").strip().split()
        if not parts:
            return {"first": "", "middle": "", "last": ""}
        if len(parts) == 1:
            return {"first": parts[0], "middle": "", "last": ""}
        return {
            "first": parts[0],
            "middle": " ".join(parts[1:-1]),
            "last": parts[-1],
        }


def extract_street_address(address: str) -> str:
    """Extract ONLY the street address from a full address string.

    Beacon address search must send just the street (e.g. "1911 Spang
    Ave"), never the city/state/zip. Handles "1911 Spang Ave",
    "1911 Spang Ave, Terre Haute, IN 47805", and
    "1911 Spang Ave Terre Haute IN 47805".
    """
    if not address:
        return ""
    addr = address.strip()
    # Split on the first comma — everything before it is the street.
    if "," in addr:
        return addr.split(",", 1)[0].strip()
    # No comma: try to strip a trailing "City ST ZIP" pattern.
    m = re.match(
        r"^(.*?)\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?$",
        addr,
    )
    if m:
        return m.group(1).strip()
    return addr


def now_iso() -> str:
    """Current UTC time as an ISO 8601 string (collected_at)."""
    return datetime.now(timezone.utc).isoformat()


def born_to_yyyy_mm(born: Optional[str]) -> Optional[str]:
    """Convert a TPS 'born' value ("Month YYYY") to "YYYY-MM".

    E.g. born_to_yyyy_mm("January 1956") -> "1956-01".
    Returns None when the value cannot be parsed.
    """
    if not born:
        return None
    months = {
        "january": "01", "february": "02", "march": "03", "april": "04",
        "may": "05", "june": "06", "july": "07", "august": "08",
        "september": "09", "october": "10", "november": "11", "december": "12",
        "jan": "01", "feb": "02", "mar": "03", "apr": "04",
        "jun": "06", "jul": "07", "aug": "08", "sep": "09",
        "oct": "10", "nov": "11", "dec": "12",
    }
    m = re.match(r"^\s*([A-Za-z]+)\s+(\d{4})\s*$", born.strip())
    if not m:
        return None
    month = months.get(m.group(1).lower())
    if not month:
        return None
    return f"{m.group(2)}-{month}"


def age_from_yyyy_mm(yyyy_mm: Optional[str]) -> Optional[int]:
    """Compute current age from a "YYYY-MM" birth month/year."""
    if not yyyy_mm:
        return None
    m = re.match(r"^(\d{4})-(\d{2})$", yyyy_mm)
    if not m:
        return None
    year, month = int(m.group(1)), int(m.group(2))
    now = datetime.now(timezone.utc)
    age = now.year - year
    if (now.month, now.day) < (month, 1):
        age -= 1
    return age
