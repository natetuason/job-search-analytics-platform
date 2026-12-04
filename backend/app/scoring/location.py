"""Classify a job's locations against my location settings.

preferred  NYC (any borough), Jersey City, or anywhere in New Jersey (Settings: preferred_locations)
remote     U.S. remote
secondary  another big U.S. city from Settings: secondary_locations
other      anywhere else in the U.S. or unclear
foreign    outside the U.S.
"""

import re

from app.ingestion.normalize import US_NAMES, US_STATES

RANK = {"preferred": 4, "remote": 3, "secondary": 2, "other": 1, "foreign": 0}
_NYC = {"new york", "new york city", "nyc", "manhattan", "brooklyn", "queens", "bronx", "the bronx", "staten island"}
_NOISE = re.compile(r"\b(hq|hub|office|headquarters|metro(?:politan)? area|area|downtown)\b", re.I)
# Shorthand some employers use for a whole city.
_CITY_ALIASES = {"sf": ("san francisco", "CA"), "sfo": ("san francisco", "CA"), "dc": ("washington", "DC")}
# Places abroad that postings often name without a country ("Pune", "London").
_FOREIGN = {
    "united kingdom", "uk", "england", "scotland", "canada", "india", "germany", "france", "spain", "ireland",
    "netherlands", "poland", "australia", "japan", "singapore", "brazil", "mexico", "israel", "switzerland",
    "philippines", "serbia", "portugal", "italy", "sweden", "denmark", "china", "korea", "south korea", "colombia",
    "argentina", "uae", "united arab emirates", "hong kong", "taiwan", "belgium", "austria", "romania", "czechia",
    "london", "manchester", "edinburgh", "dublin", "toronto", "vancouver", "montreal", "calgary", "ottawa", "paris",
    "berlin", "munich", "frankfurt", "hamburg", "amsterdam", "madrid", "barcelona", "lisbon", "zurich", "geneva",
    "stockholm", "copenhagen", "oslo", "warsaw", "krakow", "prague", "bucharest", "belgrade", "tel aviv", "tokyo",
    "seoul", "sydney", "melbourne", "bangalore", "bengaluru", "pune", "delhi", "new delhi", "gurgaon", "gurugram",
    "hyderabad", "mumbai", "chennai", "noida", "kolkata", "manila", "sao paulo", "são paulo", "mexico city",
    "bogota", "bogotá", "buenos aires", "dubai", "shanghai", "beijing", "shenzhen", "taipei", "cape town",
}


def _tidy(loc: dict) -> dict:
    """Fix place shapes the parser leaves as a bare city string, without changing what's stored:
    "Remote in USA", "Massachusetts - Boston" (Lever's State - City), "SF", "Pune", "United Kingdom - London"."""
    city = _city(loc.get("city"))
    if not city or loc.get("state") or loc.get("country") not in (None, "US"):
        return loc
    loc = dict(loc)
    city = re.sub(r"^in (?:the )?", "", city).strip()
    pieces = [p.strip() for p in re.split(r"\s+[-–]\s+", city) if p.strip()]
    if pieces and pieces[0] in US_NAMES:
        pieces = pieces[1:]
        loc["country"] = "US"
    if len(pieces) >= 2 and pieces[0] in US_STATES:
        loc["state"], loc["country"], pieces = US_STATES[pieces[0]], "US", pieces[1:]
    if any(p in _FOREIGN for p in pieces):
        loc["country"] = "XX"  # somewhere abroad
    city = " - ".join(pieces)
    if city in _CITY_ALIASES:
        city, loc["state"] = _CITY_ALIASES[city]
        loc["country"] = "US"
    loc["city"] = city or None
    return loc


def _city(name: str | None) -> str:
    return _NOISE.sub("", name or "").strip(" -,").lower()


def _places(entries: list[str]) -> tuple[set[str], set[tuple[str, str]], dict[str, str]]:
    """Split 'NJ' (whole state) from 'Jersey City, NJ' (city, state); also city -> state for bare city names."""
    states: set[str] = set()
    cities: set[tuple[str, str]] = set()
    for entry in entries:
        parts = [p.strip() for p in entry.split(",")]
        if len(parts) == 1 and len(parts[0]) == 2:
            states.add(parts[0].upper())
        elif len(parts) >= 2:
            cities.add((parts[0].lower(), parts[1].upper()))
    return states, cities, {city: state for city, state in cities}


def classify(locations: list[dict], preferred: list[str], secondary: list[str]) -> str:
    """Best class among a job's locations (a job listing NYC and Austin counts as preferred)."""
    pref_states, pref_cities, _ = _places(preferred)
    _, sec_cities, sec_city_state = _places(secondary)
    best = "other" if not locations else "foreign"
    for loc in map(_tidy, locations):
        country, state, city = loc.get("country"), loc.get("state"), _city(loc.get("city"))
        # "New York - New York City", "Remote - Jersey City": look at each piece.
        pieces = {p.strip() for p in re.split(r"\s+-\s+|\s*\(\s*|\s*\)\s*", city) if p.strip()}
        if pieces & _NYC and state in (None, "NY"):
            city = "new york"
        elif "new jersey" in pieces:
            state = "NJ"
        if country not in (None, "US"):
            cls = "foreign"
        elif state in pref_states or (city, state) in pref_cities or (city in _NYC and state in (None, "NY")):
            cls = "preferred"
        elif loc.get("remote") and not city:
            cls = "remote" if country in (None, "US") else "foreign"
        elif (city, state) in sec_cities or (state is None and city in sec_city_state):
            cls = "secondary"
        elif state or country == "US":
            cls = "other"
        else:
            cls = "other"  # unclear (e.g. a bare city name we don't know)
        if RANK[cls] > RANK[best]:
            best = cls
    return best


def all_excluded(locations: list[dict], excluded: list[str]) -> bool:
    """True when every one of a job's locations is a place in Settings: excluded_locations ('NJ' or 'City, ST')."""
    if not locations or not excluded:
        return False
    states, cities, city_state = _places(excluded)

    def hit(loc: dict) -> bool:
        city, state = _city(loc.get("city")), loc.get("state")
        return state in states or (city, state) in cities or (state is None and city in city_state)

    return all(hit(loc) for loc in locations)
