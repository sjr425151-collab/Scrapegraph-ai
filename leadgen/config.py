"""Static configuration for the Michigan contractor lead engine."""

import os
import re

DAILY_TARGET = int(os.getenv("LEADGEN_DAILY_TARGET", "50"))
# Max Google Places Text Search requests per run (1,000/month are free on the
# Enterprise SKU; 30/day keeps a daily schedule inside that allowance).
GOOGLE_MAX_CALLS = int(os.getenv("LEADGEN_GOOGLE_MAX_CALLS", "30"))
# Seconds between search-engine queries (politeness / rate limiting).
SEARCH_INTERVAL = float(os.getenv("LEADGEN_SEARCH_INTERVAL", "4"))
# Rejected candidates are re-checked after this many days.
RECHECK_DAYS = int(os.getenv("LEADGEN_RECHECK_DAYS", "60"))
# "MI" (default) or "US" for nationwide discovery.
REGION = os.getenv("LEADGEN_REGION", "MI").upper()
# Strict = every "no website" claim cross-checked by web search and some
# independent presence evidence required. Volume (LEADGEN_STRICT=0) accepts
# unconfirmed/uncheckable website statuses but requires recent activity.
STRICT = os.getenv("LEADGEN_STRICT", "1") not in ("0", "false", "no")
# 0 = skip website audits entirely and export every listing that passes the
# phone / recency / review / category rules (status "... (not checked)").
VERIFY = os.getenv("LEADGEN_VERIFY", "1") not in ("0", "false", "no")
# Leads with this many Google reviews or more are skipped (when known).
MAX_REVIEWS = int(os.getenv("LEADGEN_MAX_REVIEWS", "300"))
# "Recent activity" window in months.
RECENT_MONTHS = int(os.getenv("LEADGEN_RECENT_MONTHS", "24"))
# Reuse the nationwide OpenStreetMap pull for this many days.
OSM_CACHE_DAYS = int(os.getenv("LEADGEN_OSM_CACHE_DAYS", "7"))
# Max reverse-geocoding lookups (Nominatim, 1/s) per run in volume mode.
GEOCODE_MAX = int(os.getenv("LEADGEN_GEOCODE_MAX", "600"))
# Discovery sources to use (comma-separated): google, overture, osm.
SOURCES = set(os.getenv("LEADGEN_SOURCES", "google,overture,osm").split(","))
DATA_DIR = os.getenv("LEADGEN_DATA_DIR", "leadgen_data")
OUTPUT_DIR = os.getenv("LEADGEN_OUTPUT_DIR", "leadgen_output")

MI_AREA_CODES = {
    "231", "248", "269", "313", "517", "586", "616", "679",
    "734", "810", "906", "947", "989",
}  # fmt: skip
# Michigan bounding box (S, W, N, E); the state filter below removes spill-over.
MI_BBOX = (41.69, -90.42, 48.31, -82.12)
OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]

# (category, weight, pattern). First match wins, so order matters.
CATEGORIES = [
    ("Roofing Contractor", 15, r"roof"),
    ("Siding & Exterior Contractor", 13, r"siding|exterior|gutter|seamless"),
    ("Remodeling Contractor", 12, r"remodel|renovat|kitchen|bath|basement"),
    ("Home Improvement Company", 10, r"home improvement|handyman|home repair"),
    ("Commercial Construction Company", 10, r"commercial|industrial"),
    (
        "Residential Construction Company",
        11,
        r"\bhomes\b|home ?builder|residential|custom home",
    ),
    ("General Contractor", 11, r"construct|contract|builder|building|carpent"),
]
CATEGORY_WEIGHT = {c: w for c, w, _ in CATEGORIES}

OSM_CRAFT_CATEGORY = {
    "roofer": "Roofing Contractor",
    "gutters": "Siding & Exterior Contractor",
    "window_construction": "Siding & Exterior Contractor",
    "insulation": "Home Improvement Company",
    "builder": "General Contractor",
    "carpenter": "Remodeling Contractor",
}

# Google Places text queries (one per category) used with "in <city>, MI".
GOOGLE_QUERIES = [
    "roofing contractor",
    "general contractor",
    "home builder",
    "commercial construction company",
    "remodeling contractor",
    "siding contractor",
    "home improvement contractor",
]

MI_CITIES = [
    "Detroit", "Grand Rapids", "Warren", "Sterling Heights", "Ann Arbor",
    "Lansing", "Flint", "Dearborn", "Livonia", "Troy", "Westland",
    "Farmington Hills", "Kalamazoo", "Wyoming", "Southfield", "Rochester Hills",
    "Taylor", "Pontiac", "St. Clair Shores", "Royal Oak", "Novi", "Dearborn Heights",
    "Battle Creek", "Saginaw", "Kentwood", "East Lansing", "Roseville", "Portage",
    "Midland", "Lincoln Park", "Muskegon", "Bay City", "Jackson", "Holland",
    "Port Huron", "Monroe", "Traverse City", "Marquette", "Mount Pleasant",
    "Clinton Township", "Macomb", "Canton", "Shelby Township", "Waterford",
    "Brighton", "Howell", "Fenton", "Grand Blanc", "Owosso", "Adrian",
    "Niles", "Benton Harbor", "St. Joseph", "Grand Haven", "Allendale",
    "Big Rapids", "Cadillac", "Alpena", "Petoskey", "Gaylord", "Escanaba",
    "Sault Ste. Marie", "Houghton", "Ludington", "Coldwater", "Hillsdale",
    "Sturgis", "Three Rivers", "Hastings", "Ionia", "Greenville", "Lapeer",
    "Romeo", "Chesterfield", "New Baltimore", "Ypsilanti", "Saline", "Chelsea",
    "Tecumseh", "Charlotte", "Mason", "St. Johns", "Alma", "Clare", "West Branch",
    "Tawas City", "Bad Axe", "Caro", "Sandusky", "Marine City", "Zeeland",
    "Hudsonville", "Rockford", "Lowell", "Sparta", "Fremont", "Manistee",
]  # fmt: skip

# Names that are not contractors even though they contain trade words.
EXCLUDE_NAME = re.compile(
    r"supply|supplies|lumber|hardware|association|rooftop|pizza|\bbar\b|grill|"
    r"church|school|rental|equipment|architect|engineering|realty|real estate|"
    r"insurance|bank|staffing|\bunion\b|local \d+|apartment|museum|park\b|"
    r"distribut|wholesale|store|outlet|academy|college|university|estates|"
    r"subdivision|condo|container|storage|rentals|homeowners assoc|\bhoa\b",
    re.I,
)
# Specialty trades outside the target list, unless the name also claims a
# target trade (e.g. "Olson Cement Work & Construction" stays).
SPECIALTY = re.compile(
    r"glass|garage door|excavat|cement|ready mix|concrete|weld|millwork|masonry|"
    r"paving|asphalt|plumb|electric|hvac|heating|septic|landscap|tree service|"
    r"fence|blind|drapery|dressers|cabinet|flooring|carpet|pool|demolition|"
    r"parking lot|sealcoat|striping|drywall|^villages? of",
    re.I,
)
CORE_TRADE = re.compile(
    r"roof|construct|builder|remodel|contracting|home improvement|exterior|siding",
    re.I,
)
# National chains / franchises (independent businesses only).
CHAINS = re.compile(
    r"home depot|lowe'?s|menards|power home remodeling|window nation|"
    r"renewal by andersen|leaffilter|leafguard|bath fitter|re-bath|"
    r"five star bath|kitchen tune-up|window world|pella|sears home|erie home|"
    r"champion windows|zen windows|n-hance|mr\.? handyman|ace handyman|"
    r"handyman connection|paul davis|servpro|belfor|rainbow restoration|"
    r"1-800 water damage|dreammaker|abc supply|beacon|long roofing|"
    r"west shore home|bath planet|luxury bath|gutterglove|englert|"
    r"american home shield|mighty dog roofing|roof maxx|owens corning|"
    r"basement systems inc|groundworks|everdry|b-dry|rhino shield|"
    r"kitchen solvers|kitchen saver|granite transformations|miracle method|"
    r"surface specialists|cabinet ?it|closets by design|california closets",
    re.I,
)

DIRECTORY_DOMAINS = {
    "yelp.com", "bbb.org", "yellowpages.com", "superpages.com", "manta.com",
    "mapquest.com", "chamberofcommerce.com", "allbiz.com", "buildzoom.com",
    "houzz.com", "angi.com", "angieslist.com", "homeadvisor.com", "thumbtack.com",
    "porch.com", "bizapedia.com", "opencorporates.com", "dandb.com", "dnb.com",
    "zoominfo.com", "google.com", "bing.com", "foursquare.com", "birdeye.com",
    "n49.com", "cylex.us.com", "hotfrog.com", "merchantcircle.com", "local.com",
    "citysearch.com", "brownbook.net", "ezlocal.com", "showmelocal.com",
    "loc8nearme.com", "buzzfile.com", "corporationwiki.com", "opengovus.com",
    "bisprofiles.com", "alignable.com", "expertise.com", "threebestrated.com",
    "networx.com", "fixr.com", "homeguide.com", "gaf.com", "owenscorning.com",
    "certainteed.com", "wikipedia.org", "indeed.com", "glassdoor.com",
    "apple.com", "michigan.gov", "mi.gov", "prnewswire.com", "linkedin.com",
    "facebook.com", "instagram.com", "twitter.com", "x.com", "youtube.com",
    "tiktok.com", "pinterest.com", "nextdoor.com", "openstreetmap.org",
    "trustpilot.com", "porch.com", "bark.com", "homestars.com", "zillow.com",
    "realtor.com", "dexknows.com", "find-us-here.com", "chamberorganizer.com",
    "mibiz.com", "crainsdetroit.com", "mlive.com", "duckduckgo.com",
    "uslicensedcontractors.com", "contractorsinmichigan.com", "roofingcontractor.com",
    "usarestaurants.info", "waze.com", "quora.com", "reddit.com", "issuu.com",
    "craigslist.org", "kompass.com", "dnb.com", "infobel.com", "yably.com",
    "provenexpert.com", "smartguy.com", "callupcontact.com", "spoke.com",
    "companiesmi.com", "bizstanding.com", "govcb.com", "sam.gov", "zippia.com",
    "rocketreach.co", "signalhire.com", "apollo.io", "seamless.ai", "lusha.com",
    "storeboard.com", "us-business.info", "chamberofcommerce.org",
}  # fmt: skip
# User-generated profile/document hosts: anyone can publish there (SEO spam is
# common), so a mention there is not evidence that a business operates.
LOW_TRUST_DOMAINS = {
    "zotero.org", "issuu.com", "medium.com", "about.me", "linktr.ee",
    "blogspot.com", "tumblr.com", "scribd.com", "slideshare.net", "gravatar.com",
    "pinterest.com", "flickr.com", "soundcloud.com", "wattpad.com",
}  # fmt: skip
SOCIAL_DOMAINS = {
    "facebook.com": "Facebook",
    "instagram.com": "Instagram",
    "linkedin.com": "LinkedIn",
    "twitter.com": "X",
    "x.com": "X",
    "youtube.com": "YouTube",
    "tiktok.com": "TikTok",
    "nextdoor.com": "Nextdoor",
}
# Free builder subdomains: a page exists but not a dedicated domain.
FREE_SITE_HOSTS = (
    "business.site", "sites.google.com", "wixsite.com", "godaddysites.com",
    "weebly.com", "square.site", "wordpress.com", "blogspot.com", "webs.com",
)  # fmt: skip
# Hosting error / default server pages served with HTTP 200.
ERROR_PAGE_MARKERS = re.compile(
    r"page cannot be displayed|contact your (service|hosting) provider|"
    r"web ?site (is )?(temporarily )?unavailable|site not found|no such app|"
    r"welcome to nginx|apache2? (ubuntu |debian )?default page|it works!|"
    r"default web ?site page|index of /|error establishing a database connection",
    re.I,
)
PARKED_MARKERS = re.compile(
    r"domain (is )?for sale|buy this domain|this domain (name )?(has expired|is "
    r"parked|may be for sale)|parked free|sedoparking|hugedomains|dan\.com|"
    r"afternic|domain parking|parkingcrew|bodis\.com|this site can.t be reached|"
    r"account (has been )?suspended|website is (currently )?(under construction|"
    r"coming soon)|future home of",
    re.I,
)


# ------------------------------------------------------------- nationwide
US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii",
    "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island",
    "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas",
    "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}  # fmt: skip
STATE_BY_NAME = {v.lower(): k for k, v in US_STATES.items()}

# First three ZIP digits -> state (inclusive ranges; USPS sectional centers).
_ZIP3 = [
    (10, 27, "MA"), (28, 29, "RI"), (30, 38, "NH"), (39, 49, "ME"), (50, 59, "VT"),
    (60, 69, "CT"), (70, 89, "NJ"), (100, 149, "NY"), (150, 196, "PA"),
    (197, 199, "DE"), (200, 205, "DC"), (206, 219, "MD"), (220, 246, "VA"),
    (247, 268, "WV"), (270, 289, "NC"), (290, 299, "SC"), (300, 319, "GA"),
    (320, 349, "FL"), (350, 369, "AL"), (370, 385, "TN"), (386, 397, "MS"),
    (398, 399, "GA"), (400, 427, "KY"), (430, 459, "OH"), (460, 479, "IN"),
    (480, 499, "MI"), (500, 528, "IA"), (530, 549, "WI"), (550, 567, "MN"),
    (570, 577, "SD"), (580, 588, "ND"), (590, 599, "MT"), (600, 629, "IL"),
    (630, 658, "MO"), (660, 679, "KS"), (680, 693, "NE"), (700, 714, "LA"),
    (716, 729, "AR"), (730, 749, "OK"), (750, 799, "TX"), (800, 816, "CO"),
    (820, 831, "WY"), (832, 838, "ID"), (840, 847, "UT"), (850, 865, "AZ"),
    (870, 884, "NM"), (885, 885, "TX"), (889, 898, "NV"), (900, 961, "CA"),
    (967, 968, "HI"), (970, 979, "OR"), (980, 994, "WA"), (995, 999, "AK"),
]  # fmt: skip


def state_from_zip(zip_code: str) -> str:
    z = re.sub(r"\D", "", zip_code or "")
    if len(z) != 5:
        return ""
    z3 = int(z[:3])
    for lo, hi, st in _ZIP3:
        if lo <= z3 <= hi:
            return st
    return ""


# Canadian area codes share +1 with the US; exclude them nationwide.
CANADA_AREA_CODES = set(
    "204 226 236 249 250 257 263 289 306 343 354 365 367 368 382 387 403 416 418 "
    "428 431 437 438 450 460 468 474 506 514 519 548 579 581 584 587 604 613 639 "
    "647 672 683 705 709 742 753 778 780 782 807 819 825 867 873 879 902 905".split()
)


def us_tiles() -> list[tuple[float, float, float, float]]:
    """(S, W, N, E) tiles covering the 50 states for Overpass queries."""
    tiles = [
        (lat, lon, lat + 3, lon + 4)
        for lat in range(24, 50, 3)
        for lon in range(-125, -66, 4)
    ]
    tiles += [(51, -170, 61, -150), (51, -150, 61, -129), (61, -170, 72, -140)]
    tiles += [(18.5, -161, 22.5, -154)]  # Hawaii
    return tiles


# Google Places discovery cities for nationwide mode (largest metros).
US_CITIES = [
    "New York, NY", "Los Angeles, CA", "Chicago, IL", "Houston, TX", "Phoenix, AZ",
    "Philadelphia, PA", "San Antonio, TX", "San Diego, CA", "Dallas, TX",
    "Jacksonville, FL", "Austin, TX", "Fort Worth, TX", "San Jose, CA",
    "Columbus, OH", "Charlotte, NC", "Indianapolis, IN", "Seattle, WA",
    "Denver, CO", "Washington, DC", "Nashville, TN", "Oklahoma City, OK",
    "El Paso, TX", "Boston, MA", "Portland, OR", "Las Vegas, NV", "Detroit, MI",
    "Memphis, TN", "Louisville, KY", "Baltimore, MD", "Milwaukee, WI",
    "Albuquerque, NM", "Tucson, AZ", "Fresno, CA", "Sacramento, CA", "Mesa, AZ",
    "Kansas City, MO", "Atlanta, GA", "Omaha, NE", "Colorado Springs, CO",
    "Raleigh, NC", "Virginia Beach, VA", "Miami, FL", "Minneapolis, MN",
    "Tulsa, OK", "Tampa, FL", "New Orleans, LA", "Wichita, KS", "Cleveland, OH",
    "Bakersfield, CA", "Aurora, CO", "Honolulu, HI", "Lexington, KY",
    "Corpus Christi, TX", "Riverside, CA", "St. Louis, MO", "Pittsburgh, PA",
    "Cincinnati, OH", "Anchorage, AK", "Greensboro, NC", "Lincoln, NE",
    "Orlando, FL", "Toledo, OH", "Fort Wayne, IN", "St. Petersburg, FL",
    "Buffalo, NY", "Madison, WI", "Lubbock, TX", "Reno, NV", "Boise, ID",
    "Richmond, VA", "Spokane, WA", "Des Moines, IA", "Birmingham, AL",
    "Rochester, NY", "Grand Rapids, MI", "Salt Lake City, UT", "Little Rock, AR",
    "Knoxville, TN", "Chattanooga, TN", "Columbia, SC", "Charleston, SC",
    "Jackson, MS", "Baton Rouge, LA", "Shreveport, LA", "Savannah, GA",
    "Tallahassee, FL", "Huntsville, AL", "Providence, RI", "Hartford, CT",
    "Manchester, NH", "Portland, ME", "Burlington, VT", "Wilmington, DE",
    "Charleston, WV", "Sioux Falls, SD", "Fargo, ND", "Billings, MT",
    "Cheyenne, WY", "Springfield, MO", "Akron, OH", "Dayton, OH", "Syracuse, NY",
    "Allentown, PA", "Fayetteville, AR", "Pensacola, FL", "Mobile, AL",
]  # fmt: skip
