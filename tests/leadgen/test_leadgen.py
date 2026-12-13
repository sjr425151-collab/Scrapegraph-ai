"""Offline tests for the Michigan lead engine (no network: I/O is stubbed).

Run: pytest --noconftest -o addopts="" tests/leadgen
"""

import csv
import datetime as dt

import pytest

from leadgen import net, pipeline, sources, verify
from leadgen.lead import Lead, classify, name_key, off_target, phone_digits
from leadgen.net import Page

MODERN = (
    '<html><head><meta name="viewport" content="width=device-width">'
    "<title>Acme Roofing | Lansing MI</title></head><body>"
    + "Roof replacement and repair in Lansing. " * 100
    + "Call (517) 321-0100. &copy; 2026 Acme Roofing</body></html>"
)
OLD = (
    "<html><head><title>Acme Roofing</title></head><body><font>Welcome</font>"
    + "Quality roofing since 1990. " * 50
    + "Copyright 2014 Acme Roofing <a href='mailto:acme@gmail.com'>email</a>"
    "<a href='https://www.facebook.com/acmeroofingmi'>fb</a></body></html>"
)


def make_lead(**kw):
    base = {
        "name": "Acme Roofing LLC",
        "phone": "5173210100",
        "category": "Roofing Contractor",
        "source": "test",
        "source_id": "osm:node/1",
        "city": "Lansing",
    }
    base.update(kw)
    return Lead(**base)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Default: DNS resolves, every fetch 404s, no search provider."""
    net._cache.clear()
    net.missed_queries.clear()
    monkeypatch.setattr(verify, "dns_status", lambda host: "ok")
    monkeypatch.setattr(verify, "plain_http_available", lambda: True)
    monkeypatch.setattr(verify, "behind_proxy", lambda: False)
    monkeypatch.setattr(verify.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        verify, "fetch", lambda url, timeout=12: Page(url, url, 404, None, "")
    )
    monkeypatch.delenv("SERPER_API_KEY", raising=False)
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)


def serve(monkeypatch, pages: dict):
    """Serve fixed HTML by host substring; anything else is a dead connection."""

    def fake(url, timeout=12):
        for key, (status, html) in pages.items():
            if key in url:
                return Page(url, url, status, None, html)
        return Page(url, url, None, "ConnectionError")

    monkeypatch.setattr(verify, "fetch", fake)


# ---------------------------------------------------------------- normalising


def test_phone_and_names():
    assert phone_digits("+1 (517) 321-0100") == "5173210100"
    assert phone_digits("321-0100") == ""
    assert phone_digits("(956) 555-1234") == ""  # fictional 555 number
    assert name_key("The Acme Roofing, LLC") == name_key("acme roofing")
    assert classify("Smith Roofing & Siding") == "Roofing Contractor"
    assert classify("Lakeshore Exteriors") == "Siding & Exterior Contractor"
    assert classify("Joe's Pizza") is None
    assert off_target("Superior Glass Company") is True
    assert off_target("Olson Cement Work & Construction") is False
    assert off_target("Builders Supply Co") is True


def test_osm_michigan_filter():
    el = {
        "type": "node",
        "id": 7,
        "lat": 42.7,
        "lon": -84.5,
        "tags": {"name": "Acme Roofing", "craft": "roofer", "phone": "+1 517 321 0100"},
    }
    lead = sources._from_osm(el, "osm:node/7")
    assert lead and lead.category == "Roofing Contractor"
    el["tags"]["addr:state"] = "OH"
    assert sources._from_osm(el, "osm:node/7") is None
    el["tags"].update(
        {"addr:state": "", "phone": "+1 419 321 0100"}
    )  # Toledo area code
    assert sources._from_osm(el, "osm:node/7") is None


# ---------------------------------------------------------------- site checks


def test_check_site_statuses(monkeypatch):
    assert verify.check_site("https://facebook.com/acme")[0] == verify.SOCIAL_ONLY
    monkeypatch.setattr(verify, "dns_status", lambda h: "nxdomain")
    status, detail, _ = verify.check_site("http://acmeroofing.com")
    assert status == verify.BROKEN and "no longer resolves" in detail
    monkeypatch.setattr(verify, "dns_status", lambda h: "ok")
    assert verify.check_site("acme.com")[0] == verify.BROKEN  # fixture 404
    serve(monkeypatch, {"acme.com": (503, "")})
    assert verify.check_site("acme.com")[0] == verify.UNCHECKABLE  # never proof
    serve(
        monkeypatch,
        {"acme.com": (200, "<p>This domain is for sale! Buy this domain.</p>")},
    )
    assert verify.check_site("acme.com")[0] == verify.PARKED
    serve(monkeypatch, {"acme.com": (403, "")})
    assert verify.check_site("acme.com")[0] == verify.UNVERIFIED  # never claim broken
    serve(monkeypatch, {"acme.com": (200, MODERN)})
    assert verify.check_site("acme.com")[0] == verify.ACTIVE


def test_outdated_site_and_contact_extraction(monkeypatch):
    serve(monkeypatch, {"acme.com": (200, OLD)})
    lead = make_lead()
    status, detail, _ = verify.check_site("https://acme.com", lead)
    assert status == verify.OUTDATED
    assert "mobile" in detail and "2014" in detail
    assert lead.email == "acme@gmail.com"
    assert lead.socials["Facebook"].startswith("https://www.facebook.com/acme")


def test_unreachable_is_unverified_when_http_cannot_be_tested(monkeypatch):
    monkeypatch.setattr(verify, "plain_http_available", lambda: False)
    serve(monkeypatch, {})
    assert verify.check_site("acme.com")[0] == verify.UNVERIFIED


# ---------------------------------------------------------------- cross-reference


def test_no_search_means_unverified():
    lead = verify.verify(make_lead())
    assert lead.website_status == verify.UNCONFIRMED
    assert net.missed_queries == [verify.name_query(lead)]


def test_search_finds_existing_site(monkeypatch):
    lead = make_lead()
    net._cache[verify.name_query(lead).lower()] = [
        {
            "url": "https://www.acmeroofs.net/",
            "title": "Acme Roofing - Lansing",
            "snippet": "",
        }
    ]
    serve(monkeypatch, {"acmeroofs.net": (200, MODERN)})
    verify.verify(lead)
    assert lead.website_status == verify.ACTIVE
    assert lead.website_url.startswith("https://www.acmeroofs.net")


def test_search_social_only(monkeypatch):
    lead = make_lead()
    net._cache[verify.name_query(lead).lower()] = [
        {
            "url": "https://www.facebook.com/acmeroofingmi",
            "title": "Acme Roofing | Lansing MI",
            "snippet": "",
        },
        {
            "url": "https://www.yelp.com/biz/acme-roofing-lansing",
            "title": "ACME ROOFING - Lansing MI - Yelp",
            "snippet": "",
        },
        {"url": "https://otherroofing.com", "title": "Other Roofing Co", "snippet": ""},
    ]
    verify.verify(lead)
    assert lead.website_status == verify.SOCIAL_ONLY
    assert "Facebook" in lead.socials
    assert any("yelp.com" in u for u in lead.source_urls)
    assert pipeline.has_activity(lead)


def test_guessed_domain_must_belong_to_business(monkeypatch):
    lead = make_lead(name="Kowalski Roofing")
    net._cache[verify.name_query(lead).lower()] = []
    other = MODERN.replace("Acme", "Kowalski").replace("517) 321-0100", "616) 321-0199")
    other = other.replace("Lansing", "Holland")
    serve(monkeypatch, {"kowalski.com": (200, other)})
    verify.verify(lead)  # namesake in another city with another phone
    assert lead.website_status == verify.NO_WEBSITE


# ---------------------------------------------------------------- scoring & export


def test_score_and_opener_use_only_verified_facts():
    lead = make_lead(website_status=verify.NO_WEBSITE, reviews=None, rating=None)
    lead.score = pipeline.score(lead)
    assert 0 <= lead.score <= 100
    text = pipeline.opener(lead)
    assert "star" not in text and "Acme Roofing LLC" in text
    rich = make_lead(
        website_status=verify.BROKEN,
        website_detail="acme.com returns HTTP 404 (page not found)",
        listed_website="https://acme.com",
        reviews=42,
        rating=4.8,
    )
    assert pipeline.score(rich) > lead.score
    assert "4.8-star" in pipeline.opener(rich) and "acme.com" in pipeline.opener(rich)


def test_dedup_and_ghl_csv(tmp_path):
    today = dt.date(2026, 1, 1)
    state = {"seen": {}}
    lead = make_lead(website_status=verify.NO_WEBSITE, discovered="2026-01-01")
    assert not pipeline.is_seen(state, lead, today)
    pipeline.mark(state, lead, "delivered", today)
    same_phone = make_lead(name="Acme Roof Co", source_id="gplace:x")
    assert pipeline.is_seen(state, same_phone, today + dt.timedelta(days=400))
    rejected = make_lead(
        phone="2483210000", source_id="osm:node/9", name="Zed Builders"
    )
    pipeline.mark(state, rejected, "rejected", today)
    assert pipeline.is_seen(state, rejected, today + dt.timedelta(days=5))
    assert not pipeline.is_seen(state, rejected, today + dt.timedelta(days=90))

    path = tmp_path / "out.csv"
    pipeline.write_csv(str(path), [lead])
    row = next(csv.DictReader(open(path, encoding="utf-8")))
    assert row["Phone"] == "+15173210100"
    assert row["Company Name"] == "Acme Roofing LLC" and row["State"] == "MI"
    assert list(row) == pipeline.GHL_COLUMNS


def test_third_party_pages_are_mentions_not_websites(monkeypatch):
    lead = make_lead(name="Northstarr Builders LLC", city="Flint", phone="8103330069")
    net._cache[verify.name_query(lead).lower()] = [
        {
            "url": "https://patch.com/michigan/flint/business/listing/1/northstarr-builders-llc",
            "title": "northstarr builders llc",
            "snippet": "",
        },
        {
            "url": "https://www.google.com/",
            "title": "Northstarr Builders",
            "snippet": "",
        },
    ]
    serve(
        monkeypatch,
        {"patch.com": (200, "<title>Northstarr Builders LLC Flint</title>")},
    )
    verify.verify(lead)
    assert lead.website_status == verify.NO_WEBSITE
    assert "listed on patch.com" in lead.evidence
    assert not any("google.com" in u for u in lead.source_urls)


def test_generic_words_do_not_match_category_pages():
    assert not verify.name_matches(
        "Mr. Repair Roofing", "Compare Quotes from Roof Repair & Replacement Pros"
    )
    assert verify.distinctive_tokens(
        "Roof Giant Sterling Heights", "Sterling Heights"
    ) == ["giant"]


def test_redirect_to_search_engine_is_broken(monkeypatch):
    monkeypatch.setattr(
        verify,
        "fetch",
        lambda url, timeout=12: Page(url, "https://www.google.com/", 200, None, MODERN),
    )
    status, detail, _ = verify.check_site("https://debuckconstruction.com/")
    assert status == verify.BROKEN and "google.com" in detail


def test_location_suffix_dropped_for_domain_probes():
    assert "roofgiant.com" in verify.guess_domains(
        "Roof Giant Sterling Heights", "Sterling Heights"
    )


def test_nationwide_state_detection():
    from leadgen import config

    assert config.state_from_zip("48105") == "MI"
    assert config.state_from_zip("75201") == "TX"
    assert config.state_from_zip("abc") == ""
    assert sources._state_of({"addr:state": "Ohio"}, "4193210100") == "OH"
    assert sources._state_of({}, "4163210100") == "XX"  # Toronto area code
    assert sources._state_of({"addr:postcode": "M5V 2T6"}, "2123210100") == ""


def test_volume_mode_rules(monkeypatch):
    from leadgen import config

    today = dt.date(2026, 11, 30)
    monkeypatch.setattr(config, "STRICT", False)
    lead = make_lead(website_status=verify.UNCONFIRMED, last_activity="2025-06-01")
    assert pipeline.qualifies(lead, today)
    lead.last_activity = "2023-01-01"  # older than 24 months
    assert not pipeline.qualifies(lead, today)
    lead.last_activity = "2026-01-01"
    lead.reviews = 300
    assert not pipeline.qualifies(lead, today)
    lead.reviews = 12
    lead.evidence.append("CLOSED: reported closed on yelp.com")
    assert not pipeline.qualifies(lead, today)
    monkeypatch.setattr(config, "STRICT", True)
    fresh = make_lead(website_status=verify.UNCONFIRMED, last_activity="2026-01-01")
    assert not pipeline.qualifies(fresh, today)  # strict never accepts unconfirmed


def test_overture_row_mapping():
    row = (
        "abc", "Lakeside Roofing LLC", "contractor", ["+1 616-321-0100"], None,
        ["https://www.facebook.com/lakesideroofing"], ["info@lakesideroof.com"],
        "12 Main St", "Holland", "49423", "MI", 42.78, -86.1, "2026-03-01T00:00:00Z",
        ["Microsoft"],
    )  # fmt: skip
    lead = sources._from_overture(row, "2026-11-18.0")
    assert lead.category == "Roofing Contractor" and lead.state == "MI"
    assert lead.last_activity == "2026-03-01" and "Facebook" in lead.socials
    assert "Microsoft" in lead.evidence[0]
    fake = row[:3] + (["+1 956-555-1234"],) + row[4:]
    assert sources._from_overture(fake, "x") is None


def test_seo_style_names_and_generic_categories():
    assert verify.seo_style_name("Roofing Contractor Phoenix AZ", "Phoenix", "AZ")
    assert verify.seo_style_name(
        "North Richland Hills Roofing Contractors", "North Richland Hills", "TX"
    )
    assert not verify.seo_style_name("Kowalski Roofing Phoenix", "Phoenix", "AZ")
    assert verify.seo_style_name("Roofing Contractor Phoenix", "Queen Creek", "AZ")
    assert not verify.seo_style_name("MidWest Construction Inc.", "Westland", "MI")
    row = (
        "x", "Logics Software", "contractor", ["+1 616-321-0100"], None, [], [],
        "", "Holland", "49423", "MI", 42.7, -86.1, "2026-03-01", ["Microsoft"],
    )  # fmt: skip
    assert sources._from_overture(row, "r") is None


def test_listed_directory_page_without_search_is_unconfirmed():
    lead = make_lead(listed_website="https://www.homeadvisor.com/rated.Acme.1.html")
    verify.verify(lead)
    assert lead.website_status == verify.UNCONFIRMED


def test_unrelated_listed_domain_is_not_attributed(monkeypatch):
    monkeypatch.setattr(verify, "dns_status", lambda h: "nxdomain")
    lead = make_lead(name="Hargraves Siding", listed_website="http://www.idfpr.com")
    verify.verify(lead)
    assert lead.website_status == verify.UNCONFIRMED
    assert "does not look like" in lead.website_detail
    own = make_lead(
        name="Hargraves Siding", listed_website="http://hargravessiding.com"
    )
    verify.verify(own)
    assert own.website_status == verify.BROKEN


def test_export_category_matching_and_regions():
    from leadgen import export

    cat = [
        {"primary": "dental_clinic", "hierarchy": ["health_care", "outpatient", "dental_clinic"], "n": 9},
        {"primary": "general_dentistry", "hierarchy": ["health_care", "outpatient", "dental_clinic", "general_dentistry"], "n": 5},
        {"primary": "pediatric_dentistry", "hierarchy": ["health_care", "outpatient", "dental_clinic", "pediatric_dentistry"], "n": 3},
        {"primary": "dentistry_school", "hierarchy": ["education", "dentistry_school"], "n": 1},
        {"primary": "roofing", "hierarchy": ["services", "home_service", "roofing"], "n": 8},
        {"primary": "waterproofing", "hierarchy": ["services", "home_service", "waterproofing"], "n": 2},
    ]  # fmt: skip
    got = [c["primary"] for c in export.match_categories("dentist", cat)]
    assert set(got) == {"dental_clinic", "general_dentistry", "pediatric_dentistry"}
    assert [c["primary"] for c in export.match_categories("roofing", cat)] == [
        "roofing"
    ]
    sql, label = export.parse_region("MI", 25)
    assert "'US-MI'" in sql and label == "mi"
    assert export.parse_region("US", 25) == ("", "us")
    assert "'TX'" in export.parse_region("Texas", 25)[0]


def test_export_row_normalises_state():
    from leadgen import export

    row = (
        "id1", "Smile Dental", "general_dentistry", ["+1 616-321-0100"], None, [],
        [], "1 Main", "Michigan", "49423", "US-MI", 42.7, -86.1, "2026-02-01",
        ["Foursquare"],
    )  # fmt: skip
    lead = export.to_lead(row, "r")
    assert (
        lead.state == "MI" and lead.city == "" and lead.category == "General Dentistry"
    )


def test_light_check_grades(monkeypatch):
    serve(
        monkeypatch,
        {
            "acmeroofing.com": (
                200,
                MODERN.replace("Call (517)", "Call <a href='tel:5173210100'>(517)"),
            )
        },
    )
    lead = make_lead(listed_website="https://acmeroofing.com")
    verify.light_check(lead)
    assert lead.website_status == verify.ACTIVE
    assert "tap-to-call" not in lead.website_detail
    serve(monkeypatch, {"acmeroofing.com": (200, MODERN)})
    lead = make_lead(listed_website="https://acmeroofing.com")
    verify.light_check(lead)
    assert "no tap-to-call" in lead.website_detail
    assert "tap-to-call button" in pipeline.opener(lead)
    monkeypatch.setattr(verify, "dns_status", lambda h: "nxdomain")
    other = make_lead(listed_website="http://idfpr.com")
    verify.light_check(other)
    assert other.website_status == verify.NO_SITE_UNCHECKED


def test_export_ladder_loosens_until_enough_leads():
    from leadgen import export

    today = dt.date(2026, 12, 2)
    leads = [
        make_lead(phone=f"61632101{i:02d}", last_activity=d, reviews=r)
        for i, (d, r) in enumerate(
            [("2026-01-01", 50), ("2026-01-01", 250), ("2024-06-01", 400), ("", None)]
        )
    ]
    step, kept, counts = export.choose_tier(leads, export.LADDER, 3, today)
    assert step == 2 and len(kept) == 3 and counts == [1, 2, 3]
    step, kept, counts = export.choose_tier(leads, export.LADDER, 10, today)
    assert step == len(export.LADDER) - 1 and len(kept) == 4
    step, kept, _ = export.choose_tier(leads, [(24, 300)], 100, today)
    assert step == 0 and len(kept) == 2  # fixed rule: no loosening


def test_growth_matching_and_new_leads(monkeypatch):
    from leadgen import growth

    today = dt.date(2026, 12, 3)
    src = growth.SOURCES[0]
    recs = [
        growth.Record("ACME ROOFING LLC", "5173210100", "TX", src, permits=7,
                      last="2026-11-20", owner="Jesse Gomez"),
        growth.Record("Lone Star Roof Co", "5123210199", "TX", src, permits=3,
                      last="2026-10-01", city="Austin", zip="78745"),
    ]  # fmt: skip
    monkeypatch.setattr(
        growth, "fetch_source", lambda s, st, t: recs if s is src else []
    )
    monkeypatch.setattr(growth, "_enrich_owners", lambda leads, srcs: None)
    known = make_lead(state="TX", last_activity="2023-01-01")
    new = growth.apply([known], {"TX"}, ["roof"], "Roofing", today)
    assert known.permits == 7 and known.last_activity == "2026-11-20"
    assert known.owner == "Jesse Gomez" and "7 permits" in known.growth
    assert len(new) == 1 and new[0].city == "Austin" and new[0].permits == 3
    assert pipeline.score(known) > pipeline.score(
        make_lead(website_status=known.website_status)
    )
    known.website_status = verify.NO_SITE_UNCHECKED
    assert "pulled 7 permits" in pipeline.opener(known)


def test_growth_helpers():
    from leadgen import growth

    assert growth._clean_owner("MAYER, ZACHARY JOHN") == "Zachary Mayer"
    assert growth._clean_owner("ACME ROOFING LLC") == ""
    assert growth._iso("09/24/2025", True) == "2025-09-24"
    f = growth._trade_filter(growth.SOURCES[0], ["roof", "contract"])
    assert "ROOF" in f and "CONTRACT" not in f
    assert growth._trade_filter(growth.SOURCES[0], ["contract"]) == ""


def test_growth_record_state_and_word_filter(monkeypatch):
    from leadgen import growth

    src = next(x for x in growth.SOURCES if x.key == "oregon")
    rows = [
        {"full_name": "TIMOHA ROOFING LLC", "phone_number": "3608397345",
         "orig_regis_date": "03/09/2026", "zip_code": "98604", "endorsement_text": "RSC"},
        {"full_name": "OREGON WATERPROOFING LLC", "phone_number": "5037044092",
         "orig_regis_date": "06/04/2026", "zip_code": "97005", "endorsement_text": "RSC"},
    ]  # fmt: skip
    monkeypatch.setattr(growth, "_get", lambda url, params: rows)
    recs = growth.fetch_source(src, ["roof"], dt.date(2026, 12, 3))
    assert [r.name for r in recs] == ["TIMOHA ROOFING LLC"]
    assert recs[0].state == "WA"  # registered in Oregon, based in Washington


def test_ghl_schema_matches_csv_and_tags():
    from leadgen import ghl

    standard = {
        "Company Name", "First Name", "Last Name", "Phone", "Email", "Address",
        "City", "State", "Postal Code", "Country", "Website", "Tags", "Source",
    }  # fmt: skip
    fields = {name for name, _ in ghl.CUSTOM_FIELDS}
    assert set(pipeline.GHL_COLUMNS) - standard <= fields
    lead = make_lead(website_status=verify.BROKEN, email="a@b.com", owner="Jo Smith")
    lead.permits, lead.industry, lead.score = 4, "Roofing", 70
    tags = ghl.tags_for(lead)
    known = {name for name, _, _ in ghl.TAGS}
    assert set(tags) - {"sl-ind-roofing"} <= known
    assert {"sl-priority-a", "sl-site-broken", "sl-growth-permits"} <= set(tags)
    row = pipeline.to_ghl(lead)
    assert row["Lead Priority"] == "A" and "sl-has-owner" in row["Tags"]


def test_export_drops_chains():
    from leadgen import export

    row = (
        "id9", "Owens Corning Basement Finishing System", "contractor",
        ["+1 614-754-4102"], None, [], [], "", "Columbus", "43215", "US-OH",
        40.0, -83.0, "2026-02-01", ["Microsoft"],
    )  # fmt: skip
    assert export.to_lead(row, "r") is None


def test_unreachable_behind_proxy_is_not_called_broken(monkeypatch):
    serve(monkeypatch, {})  # every connection fails
    assert verify.check_site("acme.com")[0] == verify.BROKEN
    monkeypatch.setattr(verify, "behind_proxy", lambda: True)
    assert verify.check_site("acme.com")[0] == verify.UNCHECKABLE


def test_transient_and_bot_responses_are_not_claimed(monkeypatch):
    monkeypatch.setattr(verify.time, "sleep", lambda s: None)
    calls = []

    def flaky(url, timeout=12):
        calls.append(url)
        if len(calls) == 1:
            return Page(url, url, 520, None, "", 0.1, "cloudflare")
        return Page(url, url, 200, None, MODERN, 0.1, "cloudflare")

    monkeypatch.setattr(verify, "fetch", flaky)
    assert verify.check_site("https://acme.com")[0] == verify.ACTIVE  # retry succeeded
    monkeypatch.setattr(
        verify,
        "fetch",
        lambda url, timeout=12: Page(url, url, 520, None, "", 0, "cloudflare"),
    )
    assert verify.check_site("https://acme.com")[0] == verify.UNCHECKABLE
    serve(monkeypatch, {"acme.com": (202, "")})
    assert verify.check_site("http://acme.com")[0] == verify.UNCHECKABLE
    serve(monkeypatch, {"acme.com": (200, "<html></html>")})
    assert verify.check_site("http://acme.com")[0] == verify.UNCHECKABLE


def test_inner_page_404_falls_back_to_homepage(monkeypatch):
    def fake(url, timeout=12):
        if url.rstrip("/").endswith("/grand-rapids-mi"):
            return Page(url, url, 404, None, "")
        return Page(url, url, 200, None, MODERN)

    monkeypatch.setattr(verify, "fetch", fake)
    assert verify.check_site("https://acme.com/grand-rapids-mi")[0] == verify.ACTIVE


def test_minified_viewport_and_script_stub(monkeypatch):
    minified = MODERN.replace(
        'name="viewport" content="width=device-width"',
        "name=viewport content=width=device-width",
    )
    serve(monkeypatch, {"acme.com": (200, minified)})
    assert verify.check_site("https://acme.com")[0] == verify.ACTIVE
    stub = '<html><head><script>window.location.href="/lander"</script></head></html>'
    serve(monkeypatch, {"acme.com": (200, stub)})
    assert verify.check_site("https://acme.com")[0] == verify.UNCHECKABLE


def test_hosting_error_page_is_broken(monkeypatch):
    err = "<div><h3>Error. Page cannot be displayed. Please contact your service provider for more details.</h3></div>"
    serve(monkeypatch, {"acme.com": (200, err)})
    status, detail, _ = verify.check_site("https://acme.com")
    assert status == verify.BROKEN and "hosting error" in detail


def test_tier_b_assignment_and_extra_columns(tmp_path):
    from leadgen import tierb

    t = tierb.assign_tier
    assert t(verify.BROKEN, None, None, None, False) == "A"
    assert t(verify.OUTDATED, True, True, None, False) == "A"
    assert t(verify.ACTIVE, True, True, None, False) == "B"
    assert t(verify.ACTIVE, False, True, True, False) == "B"
    assert t(verify.ACTIVE, False, True, None, False) == "B-candidate"
    assert t(verify.ACTIVE, False, True, False, False) == ""
    assert t(verify.ACTIVE, True, True, None, True) == ""  # recent agency credit
    lead = make_lead(website_status=verify.ACTIVE)
    lead.extra = {"tier": "B", "https_ok": False, "overflow_px": 624}
    path = tmp_path / "t.csv"
    pipeline.write_csv(str(path), [lead])
    row = next(csv.DictReader(open(path, encoding="utf-8")))
    assert row["tier"] == "B" and row["overflow_px"] == "624"
    assert list(row)[: len(pipeline.GHL_COLUMNS)] == pipeline.GHL_COLUMNS


# ------------------------------------------------------------ QS standard


def _page(**kw):
    base = {
        "page_kind": "ok",
        "status": 200,
        "https": True,
        "tls_error": False,
        "viewport_meta": True,
        "scroll_width": 412,
        "tel_link": True,
        "forms": 1,
        "booking": False,
        "chat": False,
        "copyright_year": 2026,
        "h1": True,
        "img_count": 0,
        "img_missing_alt": 0,
        "load_ms": 2000,
        "name_hit": True,
        "phone_hit": True,
        "title": "Acme Roofing",
        "text_sample": "Acme Roofing - roof repair and replacement in Lansing " * 5,
    }
    base.update(kw)
    return base


def _rec(desktop=None, mobile=None, error_kind=None):
    return {"desktop": desktop, "mobile": mobile, "error_kind": error_kind}


def _qs(lead, dns=None, renders=None, search=None, **gates):
    import datetime as dt

    from leadgen import qualify

    dns = dns or {}
    renders = renders or {}

    def render_fn(jobs):
        return {j["id"]: renders[j["url"]] for j in jobs if j["url"] in renders}

    facts = qualify.gather(lead, lambda h: dns.get(h, "nxdomain"), render_fn, search)
    return qualify.assess(lead, facts, dt.date(2026, 12, 13), gates=gates)


def _qs_lead(**kw):
    base = {
        "address": "1 Main St",
        "last_activity": "2026-06-01",
        "datasets": ["Microsoft", "Foursquare"],
    }
    base.update(kw)
    lead = make_lead(**base)
    lead.extra["identity_sources"] = ["https://example.org/listing"]
    return lead


def test_qs_dead_domain_is_defunct_and_kills_email():
    from leadgen import qualify

    lead = _qs_lead(listed_website="https://acmeroof.com", email="bob@acmeroof.com")
    a = _qs(lead, dns={"acmeroof.com": "nxdomain"})
    assert a.website_class == qualify.DEFUNCT and a.deficiency == 90
    assert "email_domain_unresolvable" in a.flags
    assert a.gate == "PASS", a.failures


def test_qs_inspected_site_scores_only_measured_signals():
    from leadgen import qualify

    lead = _qs_lead(listed_website="https://acmeroofing.com/")
    page = _page(viewport_meta=False, scroll_width=980, copyright_year=None)
    a = _qs(
        lead,
        dns={"acmeroofing.com": "ok"},
        renders={"https://acmeroofing.com/": _rec(page, page)},
    )
    assert a.website_class == qualify.INSPECTED
    # no viewport (25) + overflow (15); a missing copyright year adds nothing
    assert a.deficiency == 40 and a.signals["copyright_year"] is None
    assert any(e["field"] == "identity" and e["status"] == "verified"
               for e in a.evidence)  # fmt: skip


def test_qs_never_scores_without_inspection_evidence():
    from leadgen import qualify

    lead = _qs_lead(listed_website="https://acmeroofing.com/")
    blocked = _page(page_kind="blocked", status=403)
    cases = {
        "blocked": (_rec(error_kind="blocked"), qualify.INACCESSIBLE),
        "partial": (_rec(_page(), None, "tls_or_upstream"), qualify.INSPECTION_FAILED),
        "crash": (None, qualify.INSPECTION_FAILED),
        "not ours": (
            _rec(_page(name_hit=False, phone_hit=False),
                 _page(name_hit=False, phone_hit=False)),
            qualify.UNVERIFIED,
        ),  # fmt: skip
    }
    assert blocked["page_kind"] == "blocked"
    for name, (rec, cls) in cases.items():
        renders = {"https://acmeroofing.com/": rec} if rec else {}
        a = _qs(lead, dns={"acmeroofing.com": "ok"}, renders=renders)
        assert a.website_class == cls, name
        assert a.deficiency is None and a.gate == "HOLD", name
        assert any(f.startswith("G3") for f in a.failures), name


def test_qs_deep_link_404_is_judged_by_homepage():
    from leadgen import qualify

    lead = _qs_lead(listed_website="https://bigbuilder.com/communities/acme")
    nf = _page(page_kind="not_found", status=404)
    home = _page(name_hit=False, phone_hit=False)
    a = _qs(
        lead,
        dns={"bigbuilder.com": "ok"},
        renders={
            "https://bigbuilder.com/communities/acme": _rec(nf, nf),
            "https://bigbuilder.com/": _rec(home, home),
        },
    )
    assert a.website_class == qualify.UNVERIFIED
    assert "listed_deep_link_404" in a.flags and a.deficiency is None


def test_qs_no_listed_site_discovers_own_domain():
    from leadgen import qualify

    lead = _qs_lead(name="Olson Cement Work & Construction", city="Taylor")
    assert "olsoncement.com" in qualify.discovery_domains(lead.name, lead.city)
    page = _page(name_hit=True, phone_hit=True)
    a = _qs(
        lead,
        dns={"olsoncement.com": "ok"},
        renders={"https://olsoncement.com/": _rec(page, page)},
    )
    assert a.website_class == qualify.INSPECTED  # never "no website"


def test_qs_guessed_domain_needs_phone_or_city():
    from leadgen import qualify

    lead = _qs_lead(name="Tilecraft", city="Los Angeles")
    other = _page(phone_hit=False, text_sample="TileCraft LLC flooring in Tucson AZ")
    a = _qs(
        lead,
        dns={"tilecraftllc.com": "ok"},
        renders={"https://tilecraftllc.com/": _rec(other, other)},
    )
    assert a.website_class == qualify.NONE_LIKELY  # someone else's site


def test_qs_no_website_classes_and_gates():
    from leadgen import qualify

    lead = _qs_lead(name="Colleur Contracting", city="Marquette")
    # a candidate domain that cannot be inspected: absence is not established
    a = _qs(
        lead,
        dns={"colleurcontracting.com": "ok"},
        renders={"https://colleurcontracting.com/": _rec(error_kind="blocked")},
    )
    assert a.website_class == qualify.NONE_UNCONFIRMED and a.deficiency is None
    # ...but a bare one-word .com (colleur.com) is not their domain: no block
    a = _qs(
        lead,
        dns={"colleur.com": "ok"},
        renders={"https://colleur.com/": _rec(error_kind="blocked")},
    )
    assert a.website_class == qualify.NONE_LIKELY
    # every candidate checked, no web search: likely, held by default
    a = _qs(lead)
    assert a.website_class == qualify.NONE_LIKELY and a.gate == "HOLD"
    assert _qs(lead, accept_no_website_likely=True).gate == "PASS"
    # discovery + web search found nothing: confirmed
    a = _qs(lead, search=lambda x: ("", True))
    assert a.website_class == qualify.NONE_CONFIRMED and a.gate == "PASS"


def test_qs_identity_and_activity_gates():
    lead = _qs_lead(listed_website="https://acmeroof.com")
    lead.extra.pop("identity_sources")
    a = _qs(lead, dns={"acmeroof.com": "nxdomain"})
    assert any("identity not corroborated" in f for f in a.failures)
    stale = _qs_lead(listed_website="https://acmeroof.com", last_activity="")
    a = _qs(stale, dns={"acmeroof.com": "nxdomain"})
    assert any(f.startswith("G2") for f in a.failures)
    # missing data is recorded as missing, never as a negative finding
    assert any(
        e["field"] == "last_activity" and e["status"] == "missing" for e in a.evidence
    )


def test_ledger_blocks_redelivery(tmp_path):
    import datetime as dt

    from leadgen import qualify
    from leadgen.ledger import Ledger

    path = str(tmp_path / "ledger.jsonl")
    lead = _qs_lead(listed_website="https://acmeroof.com")
    assert Ledger(path).record([lead], "batch-1", "SAE") == 1
    again = Ledger(path)
    twin = _qs_lead(phone="5173219999", listed_website="https://www.acmeroof.com/x")
    assert again.match(twin)["batch"] == "batch-1"  # same domain
    facts = qualify.gather(twin, lambda h: "nxdomain", lambda jobs: {})
    a = qualify.assess(twin, facts, dt.date(2026, 12, 13), again.match(twin))
    assert any(f.startswith("G7") for f in a.failures)


def test_unchecked_sites_get_no_website_points():
    unchecked = make_lead(website_status=verify.NO_SITE_UNCHECKED)
    active = make_lead(website_status=verify.ACTIVE)
    assert pipeline.score(unchecked) == pipeline.score(active)
