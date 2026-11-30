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
    r"distribut|wholesale|store|outlet|academy|college|university",
    re.I,
)
# Specialty trades outside the target list, unless the name also claims a
# target trade (e.g. "Olson Cement Work & Construction" stays).
SPECIALTY = re.compile(
    r"glass|garage door|excavat|cement|ready mix|concrete|weld|millwork|masonry|"
    r"paving|asphalt|plumb|electric|hvac|heating|septic|landscap|tree service|"
    r"fence|blind|drapery|dressers|cabinet|flooring|carpet|pool|demolition",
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
    r"american home shield|mighty dog roofing|roof maxx",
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
PARKED_MARKERS = re.compile(
    r"domain (is )?for sale|buy this domain|this domain (name )?(has expired|is "
    r"parked|may be for sale)|parked free|sedoparking|hugedomains|dan\.com|"
    r"afternic|domain parking|parkingcrew|bodis\.com|this site can.t be reached|"
    r"account (has been )?suspended|website is (currently )?(under construction|"
    r"coming soon)|future home of",
    re.I,
)
