import datetime as dt
import json
import sys
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from core import config, exporter, portal_sources, queue_store
from scrapers import opportunitygenie, portal_feeds, scholarshipscorner


def test_portal_sources_defaults_when_files_absent(tmp_path):
    portals = portal_sources.load_portals(str(tmp_path / "missing_portals.json"))
    expected_keys = {
        "fullyscholarships",
        "globalgleaning",
        "brightscholarship",
        "scholarshipscorner",
        "opportunitiescorners",
        "premium_essay_writers",
        "euromag",
    }
    assert expected_keys <= set(portals.keys())
    assert portals["premium_essay_writers"]["mode"] == "sitemap_xml"
    assert portals["globalgleaning"]["exclude_categories"] == "44,43,45"

    seeds = portal_sources.load_seed_links(str(tmp_path / "missing_seeds.txt"))
    assert len(seeds) == 8
    assert any("opportunitygenie.org/s/" in s for s in seeds)
    assert any("tinyurl.com/commonwealth-shared-awards" in s for s in seeds)


def test_wp_rest_parsing_and_official_link_preservation(tmp_path, monkeypatch):
    db_path = tmp_path / "processed.db"
    monkeypatch.setattr(config, "PROCESSED_SQLITE_DB", str(db_path))
    queue_store.init_db(str(db_path))
    queue_store.mark_processed(["https://wp.example.com/already-seen/"], db_path=str(db_path))

    wp_posts = [
        {
            "link": "https://wp.example.com/already-seen/",
            "date": "2026-11-28T10:00:00",
            "title": {"rendered": "Already Seen Award"},
            "content": {"rendered": "<p>Already seen scholarship details in theoretical physics.</p>" * 5},
        },
        {
            "link": "https://wp.example.com/expired-grant/",
            "date": "2026-10-01T10:00:00",
            "title": {"rendered": "Expired Grant"},
            "content": {
                "rendered": (
                    "<p>Fully funded physics grant. Application Deadline: 2026-10-15. "
                    "Open to all international students worldwide.</p>"
                )
            },
        },
        {
            "link": "https://wp.example.com/utwente-2027/",
            "date": "2026-11-30T12:00:00",
            "title": {"rendered": "University of Twente &amp; Physics Scholarship 2027"},
            "content": {
                "rendered": (
                    "<p>The University of Twente Scholarship is open for MSc Physics and Applied Mathematics "
                    "applicants for the 2027 intake with full tuition and living stipend.</p>"
                    "<p>Application Deadline: 2027-02-01</p>"
                    '<a href="https://wa.me/12345">WhatsApp</a>'
                    '<a href="https://www.utwente.nl/en/education/scholarship-finder/uts/">Apply on Official Portal</a>'
                )
            },
        },
    ]

    called_urls = []

    def fake_fetch_url(url, timeout=20.0, headers=None):
        called_urls.append(url)
        if "/wp-json/wp/v2/posts" in url and "page=1" in url:
            return url, json.dumps(wp_posts), 200
        return url, "[]", 200

    monkeypatch.setattr(portal_feeds.http_client, "fetch_url", fake_fetch_url)

    portal = {
        "key": "wp_test",
        "name": "WP Test Portal",
        "base_url": "https://wp.example.com",
        "mode": "wp_rest",
        "categories": "10,20",
        "exclude_categories": "99",
        "rss": "https://wp.example.com/feed/",
    }
    items = portal_feeds.harvest_wp_rest_portal(portal, pages=2, per_page=10, seen_urls=set())
    assert any("categories=10,20" in u and "categories_exclude=99" in u for u in called_urls)
    assert len(items) == 1
    item = items[0]
    assert item["source"] == "WP Test Portal"
    assert item["title"] == "University of Twente & Physics Scholarship 2027"
    assert item["link"] == "https://wp.example.com/utwente-2027"
    assert item["official_link"] == "https://www.utwente.nl/en/education/scholarship-finder/uts"
    assert "https://www.utwente.nl/en/education/scholarship-finder/uts" in item["text"]
    assert "wa.me" not in item["text"]


def test_wp_rest_falls_back_to_rss_and_hydrates_excerpt(tmp_path, monkeypatch):
    db_path = tmp_path / "processed.db"
    monkeypatch.setattr(config, "PROCESSED_SQLITE_DB", str(db_path))
    queue_store.init_db(str(db_path))

    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
      <channel>
        <title>Scholarships Feed</title>
        <item>
          <title>CERN Summer Student Programme 2027</title>
          <link>https://rssportal.example.com/cern-summer-2027/</link>
          <pubDate>Mon, 30 Nov 2026 09:00:00 +0000</pubDate>
          <description><![CDATA[<p>Short excerpt [...]</p>]]></description>
        </item>
      </channel>
    </rss>
    """

    full_html = """
    <html><body><article>
      <h1>CERN Summer Student Programme 2027</h1>
      <div class="entry-content">
        <p>Fully funded summer research internship in particle physics and computing at CERN Geneva for BSc and MSc students.</p>
        <p>Application Deadline: 2027-01-26</p>
        <a href="https://careers.cern/summer">Official Application Portal</a>
      </div>
    </article></body></html>
    """

    def fake_fetch_url(url, timeout=20.0, headers=None):
        if "/wp-json/" in url:
            return url, "Forbidden", 403
        if url.endswith("/feed/"):
            return url, rss_xml, 200
        if "cern-summer-2027" in url:
            return url, full_html, 200
        return url, "", 404

    monkeypatch.setattr(portal_feeds.http_client, "fetch_url", fake_fetch_url)

    portal = {
        "key": "rss_fallback",
        "name": "RSS Fallback Portal",
        "base_url": "https://rssportal.example.com",
        "mode": "wp_rest",
        "rss": "https://rssportal.example.com/feed/",
    }
    items = portal_feeds.harvest_wp_rest_portal(portal, pages=1, per_page=5, seen_urls=set())
    assert len(items) == 1
    assert items[0]["title"] == "CERN Summer Student Programme 2027"
    assert items[0]["official_link"] == "https://careers.cern/summer"
    assert "CERN Geneva" in items[0]["text"]


def test_sitemap_xml_parsing_newest_first_and_pre_fetch_dedup(tmp_path, monkeypatch):
    db_path = tmp_path / "processed.db"
    monkeypatch.setattr(config, "PROCESSED_SQLITE_DB", str(db_path))
    queue_store.init_db(str(db_path))
    queue_store.mark_processed(["https://www.euromag.example.org/scholarships/already-processed"], db_path=str(db_path))

    root_sitemap = """<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap>
        <loc>https://www.euromag.example.org/sitemap-1-pages.xml</loc>
        <lastmod>2026-11-01</lastmod>
      </sitemap>
      <sitemap>
        <loc>https://www.euromag.example.org/sitemap-2-blog-p1.xml</loc>
        <lastmod>2026-11-30</lastmod>
      </sitemap>
    </sitemapindex>
    """

    blog_sitemap = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url>
        <loc>https://www.euromag.example.org/scholarships/older-award</loc>
        <lastmod>2026-10-01</lastmod>
      </url>
      <url>
        <loc>https://www.euromag.example.org/scholarships/already-processed</loc>
        <lastmod>2026-11-30</lastmod>
      </url>
      <url>
        <loc>https://www.euromag.example.org/scholarships/newest-physics-2027</loc>
        <lastmod>2026-11-29</lastmod>
      </url>
      <url>
        <loc>https://www.euromag.example.org/about-us</loc>
        <lastmod>2026-11-30</lastmod>
      </url>
    </urlset>
    """

    pages_sitemap = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://www.euromag.example.org/contact</loc><lastmod>2026-11-01</lastmod></url>
    </urlset>
    """

    fetched_articles = []

    def fake_fetch_url(url, timeout=20.0, headers=None):
        if url.endswith("/sitemap.xml"):
            return url, root_sitemap, 200
        if url.endswith("sitemap-2-blog-p1.xml"):
            return url, blog_sitemap, 200
        if url.endswith("sitemap-1-pages.xml"):
            return url, pages_sitemap, 200
        if url.endswith("/scholarships"):
            return (
                url,
                '<html><body><main><a href="/scholarships/section-internship-2027">Section</a></main></body></html>',
                200,
            )
        fetched_articles.append(url)
        html = (
            "<html><body><main><h1>OsloMet Research Stay 2027</h1>"
            "<p>Fully funded physics and computational science research fellowship in Norway for 2027.</p>"
            '<a href="https://www.oslomet.no/en/research">Apply Official</a></main></body></html>'
        )
        return url, html, 200

    monkeypatch.setattr(portal_feeds.http_client, "fetch_url", fake_fetch_url)

    portal = {
        "key": "euromag_test",
        "name": "EuroMag Test",
        "base_url": "https://www.euromag.example.org",
        "mode": "sitemap_xml",
        "sitemap": "https://www.euromag.example.org/sitemap.xml",
        "section_paths": ["/scholarships"],
        "url_filter": ["/scholarships/", "/internships/"],
    }
    items = portal_feeds.harvest_sitemap_portal(portal, max_sitemap_urls=1, seen_urls=set())
    assert len(items) == 1
    assert fetched_articles == ["https://www.euromag.example.org/scholarships/newest-physics-2027"]
    assert "https://www.euromag.example.org/scholarships/already-processed" not in fetched_articles
    assert "https://www.euromag.example.org/about-us" not in fetched_articles
    assert items[0]["official_link"] == "https://www.oslomet.no/en/research"


def test_harvest_seed_url_listicle_fanout_shortlink_and_genie(tmp_path, monkeypatch):
    db_path = tmp_path / "processed.db"
    monkeypatch.setattr(config, "PROCESSED_SQLITE_DB", str(db_path))
    queue_store.init_db(str(db_path))

    roundup_html = """
    <html><body><article>
      <h1>Top 10 Scholarships in France 2027</h1>
      <div class="entry-content">
        <p>Explore the top 10 fully funded scholarships in France for international students in 2027.</p>
        <a href="https://bright.example.com/eiffel-excellence-2027/">Eiffel Excellence</a>
        <a href="https://bright.example.com/emile-boutmy-2027/">Emile Boutmy</a>
        <a href="https://bright.example.com/ens-paris-2027/">ENS Paris Physics</a>
        <a href="https://bright.example.com/category/france/">Category France</a>
      </div>
    </article></body></html>
    """

    child_pages = {
        "https://bright.example.com/eiffel-excellence-2027": (
            "<html><body><article><h1>Eiffel Excellence Scholarship 2027</h1>"
            "<div class='entry-content'><p>Fully funded Masters scholarship in France for Science and Physics.</p>"
            "<a href='https://www.campusfrance.org/en/eiffel'>Official CampusFrance</a></div></article></body></html>"
        ),
        "https://bright.example.com/emile-boutmy-2027": (
            "<html><body><article><h1>Emile Boutmy Scholarship 2027</h1>"
            "<div class='entry-content'><p>Scholarship at Sciences Po for international graduate applicants.</p>"
            "<a href='https://www.sciencespo.fr/students/en/fees-funding/financial-aid'>Official Portal</a></div></article></body></html>"
        ),
        "https://bright.example.com/ens-paris-2027": (
            "<html><body><article><h1>ENS Paris International Selection 2027</h1>"
            "<div class='entry-content'><p>Fully funded MSc in Theoretical Physics at ENS Paris.</p>"
            "<a href='https://www.ens.psl.eu/en/academics/admissions'>Official ENS</a></div></article></body></html>"
        ),
    }

    shortlink_target = "https://commonwealth.example.org/2024-stamps-slug-commonwealth-2027"
    shortlink_html = (
        "<html><body><article><h1>Commonwealth Shared Scholarships 2027</h1>"
        "<div class='entry-content'><p>Fully funded UK Master scholarships for 2027-2028 entry in Physics and STEM.</p>"
        "<p>Deadline: 2027-01-20</p>"
        "<a href='https://cscuk.fcdo.gov.uk/scholarships/commonwealth-shared-scholarships/'>Apply Official</a>"
        "</div></article></body></html>"
    )

    genie_uid = "2fddba08-fd4f-487e-b91e-b2c06527843d"
    monkeypatch.setattr(opportunitygenie, "_CATALOG_CACHE", None)

    def fake_fetch_json(url, timeout=25.0, headers=None):
        if "opportunitygenie.org/scholarships" in url:
            return url, [
                {
                    "id": genie_uid,
                    "name": "OIST Research Internship 2027",
                    "official_link": "https://admissions.oist.jp/research-internship",
                    "country": "Japan",
                    "level": "Internship / Research",
                    "field": "Physics, Quantum Information",
                    "funding": "Fully Funded",
                    "deadline_window": "2027-04-15",
                    "description": "Paid research stay at OIST in Japan.",
                }
            ]
        raise RuntimeError("Unexpected JSON URL")

    def fake_fetch_url(url, timeout=20.0, headers=None):
        canon = portal_feeds.http_client.canonicalize_url(url)
        if "tinyurl.com/commonwealth-shared-awards" in url:
            return shortlink_target, shortlink_html, 200
        if "top-10-scholarships-in-france" in url:
            return "https://bright.example.com/top-10-scholarships-in-france", roundup_html, 200
        if canon in child_pages:
            return canon, child_pages[canon], 200
        return url, "", 404

    monkeypatch.setattr(portal_feeds.http_client, "fetch_url", fake_fetch_url)
    monkeypatch.setattr(opportunitygenie.http_client, "fetch_json", fake_fetch_json)

    roundup_items = portal_feeds.harvest_seed_url(
        "https://bright.example.com/top-10-scholarships-in-france/",
        max_fanout=2,
        seen_urls=set(),
    )
    assert len(roundup_items) == 2
    assert all("top-10-scholarships-in-france" not in it["link"] for it in roundup_items)
    assert roundup_items[0]["official_link"] == "https://www.campusfrance.org/en/eiffel"

    short_items = portal_feeds.harvest_seed_url(
        "https://tinyurl.com/commonwealth-shared-awards",
        max_fanout=5,
        seen_urls=set(),
    )
    assert len(short_items) == 1
    assert short_items[0]["link"] == shortlink_target
    assert "https://tinyurl.com/commonwealth-shared-awards" in short_items[0]["extra_hashes"]
    assert short_items[0]["official_link"] == "https://cscuk.fcdo.gov.uk/scholarships/commonwealth-shared-scholarships"

    genie_items = portal_feeds.harvest_seed_url(
        f"https://opportunitygenie.org/s/{genie_uid}",
        seen_urls=set(),
    )
    assert len(genie_items) == 1
    assert genie_items[0]["title"] == "OIST Research Internship 2027"
    assert genie_items[0]["link"] == "https://admissions.oist.jp/research-internship"
    assert f"https://opportunitygenie.org/s/{genie_uid}" in genie_items[0]["extra_hashes"]


def test_opportunitygenie_filtering_scoring_and_export_gating(tmp_path, monkeypatch):
    db_path = tmp_path / "processed.db"
    excel_path = tmp_path / "scholarships_tracker.xlsx"
    backlog_path = tmp_path / "scraped_backlog.json"

    monkeypatch.setattr(config, "PROCESSED_SQLITE_DB", str(db_path))
    monkeypatch.setattr(config, "OUTPUT_EXCEL_FILE", str(excel_path))
    monkeypatch.setattr(config, "BACKLOG_FILE", str(backlog_path))
    queue_store.init_db(str(db_path))
    monkeypatch.setattr(opportunitygenie, "_CATALOG_CACHE", None)

    sample_catalog = [
        {
            "id": "11111111-1111-1111-1111-111111111111",
            "name": "ETH Theoretical Physics MSc Fellowship",
            "official_link": "https://ethz.ch/physics-fellowship",
            "country": "Switzerland",
            "level": "Master's",
            "field": "Theoretical Physics, Cosmology",
            "funding": "Fully Funded",
            "deadline_window": "2027-02-15",
        },
        {
            "id": "22222222-2222-2222-2222-222222222222",
            "name": "Gates Cambridge Scholarship",
            "official_link": "https://www.gatescambridge.org/",
            "country": "United Kingdom",
            "level": "Master's / PhD",
            "field": "All fields",
            "funding": "Fully Funded",
            "deadline_window": "2027-01-10",
        },
        {
            "id": "33333333-3333-3333-3333-333333333333",
            "name": "STEM Partial Tuition Grant",
            "official_link": "https://example.edu/stem-partial",
            "country": "Germany",
            "level": "Master's",
            "field": "Applied Mathematics",
            "funding": "Partial Tuition Waiver",
            "deadline_window": "2027-03-01",
        },
        {
            "id": "44444444-4444-4444-4444-444444444444",
            "name": "Global Nursing Bursary",
            "official_link": "https://example.org/nursing",
            "country": "UK",
            "level": "Master's",
            "field": "Nursing",
            "funding": "Fully Funded",
            "deadline_window": "2027-05-01",
        },
        {
            "id": "55555555-5555-5555-5555-555555555555",
            "name": "High School Science Camp",
            "official_link": "https://example.org/hs",
            "country": "USA",
            "level": "Undergraduate / High School",
            "field": "Physics",
            "funding": "Fully Funded",
            "deadline_window": "2027-05-01",
        },
        {
            "id": "66666666-6666-6666-6666-666666666666",
            "name": "Expired Quantum Fellowship",
            "official_link": "https://example.org/expired-q",
            "country": "Japan",
            "level": "Master's",
            "field": "Quantum Physics",
            "funding": "Fully Funded",
            "deadline_window": "2025-01-01",
        },
    ]

    monkeypatch.setattr(opportunitygenie, "fetch_catalog", lambda force_refresh=False: sample_catalog)

    with monkeypatch.context() as m:
        m.setattr(exporter, "export_to_excel", lambda *a, **kw: False)
        rc_fail = opportunitygenie.run(["--mode", "direct", "--no-eval"])
        assert rc_fail == 1
        assert queue_store.is_processed_or_suppressed(["https://ethz.ch/physics-fellowship"], db_path=str(db_path)) is False

    rc_ok = opportunitygenie.run(["--mode", "direct", "--no-eval"])
    assert rc_ok == 0

    df = pd.read_excel(excel_path, sheet_name=0, keep_default_na=False)
    by_title = {r["Title"]: r for r in df.to_dict("records")}
    assert set(by_title.keys()) == {
        "ETH Theoretical Physics MSc Fellowship",
        "Gates Cambridge Scholarship",
        "STEM Partial Tuition Grant",
    }
    assert by_title["ETH Theoretical Physics MSc Fellowship"]["Match Score"] == 88
    assert by_title["ETH Theoretical Physics MSc Fellowship"]["Category"] == "Green"
    assert by_title["Gates Cambridge Scholarship"]["Match Score"] == 78
    assert by_title["Gates Cambridge Scholarship"]["Category"] == "Green"
    assert by_title["STEM Partial Tuition Grant"]["Match Score"] == 62
    assert by_title["STEM Partial Tuition Grant"]["Category"] == "Yellow"
    assert queue_store.is_processed_or_suppressed(["https://ethz.ch/physics-fellowship"], db_path=str(db_path)) is True
    assert queue_store.is_processed_or_suppressed(["https://example.org/nursing"], db_path=str(db_path)) is False


def test_scholarshipscorner_delegates_to_portal_feeds(monkeypatch):
    captured = {}

    def fake_portal_run(argv=None):
        captured["argv"] = list(argv or [])
        return 0

    monkeypatch.setattr(portal_feeds, "run", fake_portal_run)
    rc = scholarshipscorner.run(["--pages", "3", "--per-page", "40", "--no-eval"])
    assert rc == 0
    assert captured["argv"] == ["--portal", "scholarshipscorner", "--pages", "3", "--per-page", "40", "--no-eval"]
