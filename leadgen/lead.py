"""Lead record and normalisation helpers."""

import re
from dataclasses import dataclass, field
from typing import Optional

from . import config

_SUFFIX = re.compile(
    r"\b(llc|l\.l\.c|inc|incorporated|co|company|corp|corporation|ltd|the|"
    r"and|of|mi|michigan)\b\.?",
    re.I,
)


def phone_digits(raw: str) -> str:
    """Return the 10-digit US number in ``raw`` or ''."""
    d = re.sub(r"\D", "", raw or "")
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    if len(d) != 10 or d[3:6] == "555" or d[0] in "01":
        return ""  # not a dialable US number (555 numbers are fictional)
    return d


def phone_display(digits: str) -> str:
    return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}" if digits else ""


def name_key(name: str) -> str:
    """Normalised business name used for matching and deduplication."""
    n = name.lower().replace("&", " ")
    n = _SUFFIX.sub(" ", n)
    return re.sub(r"[^a-z0-9]", "", n)


def off_target(name: str) -> bool:
    """Excluded names: non-contractors and out-of-scope specialty trades."""
    if config.EXCLUDE_NAME.search(name):
        return True
    return bool(config.SPECIALTY.search(name)) and not config.CORE_TRADE.search(name)


def classify(text: str) -> Optional[str]:
    """Map free text (name / types) to a target category, or None."""
    for cat, _w, pat in config.CATEGORIES:
        if re.search(pat, text, re.I):
            return cat
    return None


@dataclass
class Lead:
    name: str
    phone: str  # 10 digits
    category: str
    source: str
    source_id: str
    city: str = ""
    zip: str = ""
    state: str = "MI"
    address: str = ""
    email: str = ""
    owner: str = ""
    listed_website: str = ""
    gbp_url: str = ""
    rating: Optional[float] = None
    reviews: Optional[int] = None
    business_status: str = ""
    last_activity: str = ""  # ISO date of the newest activity signal
    permits: int = 0  # building permits in the growth window (leadgen.growth)
    new_business: bool = False  # first registered inside the growth window
    growth: str = ""  # human-readable growth signals
    industry: str = ""  # the requested industry (export), for tags
    batch: str = ""  # "<industry> | <region> | <date>" for CRM filtering
    lat: Optional[float] = None
    lon: Optional[float] = None
    socials: dict = field(default_factory=dict)
    datasets: list = field(default_factory=list)  # sources with a dated update
    extra: dict = field(
        default_factory=dict
    )  # optional extra CSV columns (e.g. Tier B)
    source_urls: list = field(default_factory=list)
    evidence: list = field(default_factory=list)  # activity / presence facts
    # filled by verification
    website_status: str = ""  # see verify.QUALIFYING
    website_url: str = ""
    website_detail: str = ""
    score: int = 0
    opener: str = ""
    discovered: str = ""

    @property
    def keys(self) -> list[str]:
        keys = [
            f"phone:{self.phone}",
            f"name:{name_key(self.name)}|{self.city.lower()}",
        ]
        if self.source_id:
            keys.append(f"id:{self.source_id}")
        return keys

    def add_source(self, url: str) -> None:
        if url and url not in self.source_urls:
            self.source_urls.append(url)

    def add_social(self, url: str) -> None:
        from .net import registrable_domain

        label = config.SOCIAL_DOMAINS.get(registrable_domain(url))
        if label and label not in self.socials:
            self.socials[label] = url
