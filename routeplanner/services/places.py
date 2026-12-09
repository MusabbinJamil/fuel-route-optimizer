"""Place-name normalisation shared by the data loaders and the geocoder.

The Census Gazetteer names places as "Big Cabin town" or "Boise City city",
while the fuel price file and API callers write "Big Cabin" or "Boise City".
Both sides go through ``normalize_place_name`` so they meet in the middle.
"""

from __future__ import annotations

import re
import unicodedata

US_STATES: dict[str, str] = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii",
    "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa",
    "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine",
    "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska",
    "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
    "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio",
    "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island",
    "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas",
    "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
_STATE_BY_NAME = {name.lower(): code for code, name in US_STATES.items()}

# The legal/statistical description the Gazetteer appends to each place
# name, keyed by its LSAD code ("Big Cabin town" has LSAD 43).
_LSAD_SUFFIX = {
    "21": " borough",
    "25": " city",
    "37": " municipality",
    "43": " town",
    "47": " village",
    "53": " city and borough",
    "55": " comunidad",
    "57": " CDP",
    "62": " zona urbana",
}
_GOVERNMENT_SUFFIX = re.compile(
    r"\s+(?:unified government|consolidated government|metropolitan government|metro government)$", re.IGNORECASE
)


def state_code(value: str) -> str | None:
    """Return the two-letter code for "TX", "tx" or "Texas"; None otherwise."""
    value = value.strip().rstrip(".")
    if value.upper() in US_STATES:
        return value.upper()
    return _STATE_BY_NAME.get(value.lower())


def gazetteer_names(name: str, lsad: str) -> list[str]:
    """Plain names for a Gazetteer place: the primary name, then aliases.

    "Big Cabin town" (LSAD 43) -> ["Big Cabin"]; "Carson City" (LSAD 00)
    keeps its name; a consolidated government such as "Athens-Clarke County
    unified government (balance)" also answers to "Athens".
    """
    name = name.strip()
    suffix = _LSAD_SUFFIX.get(lsad)
    if suffix and name.lower().endswith(suffix.lower()):
        return [name[: -len(suffix)].strip()]

    had_balance = name.endswith("(balance)")
    name = name.removesuffix("(balance)").strip()
    name = _GOVERNMENT_SUFFIX.sub("", name)
    if had_balance:
        name = re.sub(r"\s+city$", "", name, flags=re.IGNORECASE)
    names = [name]
    short = re.split(r"[-/]", name, maxsplit=1)[0].strip()
    if short and short != name:
        names.append(short)
    return names


def normalize_place_name(name: str) -> str:
    """A matching key: lower-case letters and digits only, abbreviations unified.

    "St. Louis", "Saint Louis" and "ST LOUIS" all become "stlouis";
    "DeForest" and "De Forest" both become "deforest"; "Cañon City"
    becomes "canoncity".
    """
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"\(.*?\)", " ", s)
    s = s.replace("&", " and ")
    s = re.sub(r"\bsaint\b", "st", s)
    s = re.sub(r"\bsainte\b", "ste", s)
    s = re.sub(r"\bfort\b", "ft", s)
    s = re.sub(r"\bmount\b", "mt", s)
    s = re.sub(r"^urban\s+", "", s)  # "Urban Honolulu CDP"
    return re.sub(r"[^a-z0-9]", "", s)


def split_city_state(query: str) -> tuple[str, str] | None:
    """Split "Dallas, TX" or "Dallas, Texas" into ("Dallas", "TX").

    Returns None when the text does not end in a recognisable US state, in
    which case the caller falls back to a full geocoder.
    """
    parts = [p.strip() for p in query.split(",") if p.strip()]
    # Tolerate a trailing country: "Dallas, TX, USA".
    if len(parts) >= 3 and parts[-1].lower() in {"usa", "us", "united states", "united states of america"}:
        parts = parts[:-1]
    if len(parts) != 2:
        return None
    code = state_code(parts[1])
    if code is None:
        return None
    return parts[0], code
