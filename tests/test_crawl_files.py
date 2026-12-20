"""robots.txt and sitemap.xml of the two static sites. Both builds copy their source folder into the deploy as it is."""

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.robotparser import RobotFileParser

import pytest

ROOT = Path(__file__).resolve().parents[1]
LOC = "{http://www.sitemaps.org/schemas/sitemap/0.9}loc"


@pytest.mark.parametrize(
    ("folder", "paths"),
    [("arena/src", ["/"]), ("site", ["/", "/docs/"])],  # /docs/ is rendered by scripts/build_static.py
)
def test_crawlers_are_allowed_and_the_sitemap_lists_the_sites_own_pages(folder: str, paths: list[str]) -> None:
    src = ROOT / folder
    home = re.search(r'<link rel="canonical" href="([^"]+)"', (src / "index.html").read_text()).group(1)
    robots = RobotFileParser()
    robots.parse((src / "robots.txt").read_text().splitlines())
    assert robots.site_maps() == [f"{home}sitemap.xml"]
    urls = [e.text for e in ET.parse(src / "sitemap.xml").iter(LOC)]
    assert urls == [home.rstrip("/") + p for p in paths]
    assert all(robots.can_fetch("Googlebot", u) for u in urls)
