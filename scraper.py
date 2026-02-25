#!/usr/bin/env python3
"""
Public Storage unit availability scraper.

Scrapes unit data from Public Storage facility pages using the embedded
GTM (Google Tag Manager) data in the HTML, which contains the actual
prices displayed on the website. Supports searching a single facility
or all facilities in a city.

Usage:
    # Single facility (default: 611 2nd St, San Francisco)
    python scraper.py

    # All San Francisco locations
    python scraper.py --city ca/san-francisco

    # All SF locations, ground floor only, no lockers
    python scraper.py --city ca/san-francisco --floor ground --lockers exclude

    # Specific facility with filters
    python scraper.py --url https://www.publicstorage.com/self-storage-ca-san-francisco/202.html --max-price 200
"""

import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from html import unescape
from html.parser import HTMLParser
from urllib.request import Request, urlopen


BASE_URL = "https://www.publicstorage.com"


class JsonLdExtractor(HTMLParser):
    """Extract JSON-LD script blocks from HTML."""

    def __init__(self):
        super().__init__()
        self._in_jsonld = False
        self._data_parts = []
        self.json_ld_blocks = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            attr_dict = dict(attrs)
            if attr_dict.get("type") == "application/ld+json":
                self._in_jsonld = True
                self._data_parts = []

    def handle_data(self, data):
        if self._in_jsonld:
            self._data_parts.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._in_jsonld:
            self._in_jsonld = False
            raw = "".join(self._data_parts)
            try:
                self.json_ld_blocks.append(json.loads(raw))
            except json.JSONDecodeError:
                pass


def fetch_page(url: str) -> str:
    """Fetch the HTML content of a Public Storage page."""
    req = Request(url, headers={
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    with urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8")


def parse_json_ld(html: str) -> list[dict]:
    """Extract all JSON-LD blocks from HTML."""
    extractor = JsonLdExtractor()
    extractor.feed(html)
    return extractor.json_ld_blocks


def extract_facility_info(html: str) -> dict:
    """Extract facility name and address from JSON-LD on a facility page."""
    blocks = parse_json_ld(html)
    for block in blocks:
        items = block if isinstance(block, list) else [block]
        for obj in items:
            if obj.get("@type") == "SelfStorage":
                address = obj.get("address", {})
                return {
                    "facility": obj.get("name", "Public Storage"),
                    "address": format_address(address),
                    "street": address.get("streetAddress", ""),
                }
    return {"facility": "Public Storage", "address": "", "street": ""}


def extract_facility_urls(html: str) -> list[dict]:
    """Extract facility URLs and addresses from a city listing page."""
    blocks = parse_json_ld(html)
    facilities = []
    seen_urls = set()

    for block in blocks:
        items = block if isinstance(block, list) else [block]
        for obj in items:
            if obj.get("@type") == "SelfStorage" and "url" in obj:
                url = obj["url"]
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                address = obj.get("address", {})
                facilities.append({
                    "url": url,
                    "address": format_address(address),
                    "street": address.get("streetAddress", ""),
                })

    return facilities


def extract_units(html: str) -> list[dict]:
    """Extract unit data from embedded GTM data attributes in the HTML.

    This parses the data-gtmData JSON objects on unit card elements,
    which contain the actual prices shown on the website (sale price,
    list price) rather than the approximate ranges in the JSON-LD.
    """
    facility_info = extract_facility_info(html)

    seen_ids = set()
    units = []

    for match in re.finditer(r'data-gtmData="([^"]+)"', html):
        raw = unescape(match.group(1))
        try:
            gtm = json.loads(raw)
        except json.JSONDecodeError:
            continue

        unit_id = gtm.get("id", "")
        if not unit_id or unit_id in seen_ids:
            continue
        seen_ids.add(unit_id)

        units.append(parse_gtm_unit(gtm, facility_info))

    return units


def parse_gtm_unit(gtm: dict, facility_info: dict) -> dict:
    """Parse a GTM data object into a clean unit dict."""
    features = gtm.get("features", [])
    features_lower = " ".join(features).lower()

    # Determine floor from features
    if "ground floor" in features_lower:
        floor = "Ground Floor"
    elif "upper floor" in features_lower:
        floor = "Upper Floor"
    elif "elevator access" in features_lower:
        floor = "Elevator Access (multi-story)"
    else:
        floor = "Unknown"

    # Parse door type from features
    door_type = "Unknown"
    for feat in features:
        if "rollup door" in feat.lower():
            door_type = "Rollup"
            break
        elif "swing door" in feat.lower():
            door_type = "Swing"
            break

    climate = "climate controlled" in features_lower
    inside = "inside unit" in features_lower
    drive_up = "drive up" in features_lower
    near_door_elevator = "near door or elevator" in features_lower
    is_locker = "locker" in features_lower

    sale_price = gtm.get("saleprice")
    list_price = gtm.get("listprice")

    # Format sale price for display (drop .0 for whole numbers)
    if sale_price is not None:
        sale_price = float(sale_price)
        if sale_price == int(sale_price):
            sale_display = f"${int(sale_price)}"
        else:
            sale_display = f"${sale_price:.2f}"
    else:
        sale_display = "N/A"

    if list_price is not None:
        list_price = float(list_price)
        if list_price == int(list_price):
            list_display = f"${int(list_price)}"
        else:
            list_display = f"${list_price:.2f}"
    else:
        list_display = "N/A"

    return {
        "sku": gtm.get("id", ""),
        "name": gtm.get("name", ""),
        "dimension": gtm.get("dimension", ""),
        "unit_size": gtm.get("unitSize", ""),
        "sale_price": sale_price,
        "list_price": list_price,
        "sale_display": sale_display,
        "list_display": list_display,
        "floor": floor,
        "door_type": door_type,
        "climate_controlled": climate,
        "inside_unit": inside,
        "drive_up": drive_up,
        "near_door_elevator": near_door_elevator,
        "is_locker": is_locker,
        "features": features,
        "count": gtm.get("count", 0),
        "promotion": gtm.get("promotionName", ""),
        "facility": facility_info.get("facility", ""),
        "address": facility_info.get("address", ""),
        "street": facility_info.get("street", ""),
    }


def format_address(addr: dict) -> str:
    """Format a schema.org PostalAddress into a string."""
    parts = [
        addr.get("streetAddress", ""),
        addr.get("addressLocality", ""),
        addr.get("addressRegion", ""),
        addr.get("postalCode", ""),
    ]
    return ", ".join(p for p in parts if p)


def scrape_facility(url: str, log=None) -> list[dict]:
    """Fetch and extract units from a single facility URL."""
    if log:
        print(f"  Fetching: {url}", file=log)
    try:
        html = fetch_page(url)
        return extract_units(html)
    except Exception as e:
        if log:
            print(f"  Error fetching {url}: {e}", file=log)
        return []


def scrape_city(city_slug: str, log=None) -> list[dict]:
    """Scrape all facilities in a city.

    Args:
        city_slug: e.g. "ca/san-francisco" -> URL path "self-storage-ca-san-francisco"
    """
    city_path = f"self-storage-{city_slug.replace('/', '-')}"
    city_url = f"{BASE_URL}/{city_path}"

    if log:
        print(f"Fetching facility list from: {city_url}", file=log)

    html = fetch_page(city_url)
    facilities = extract_facility_urls(html)

    if not facilities:
        if log:
            print("No facilities found on city page.", file=log)
        return []

    if log:
        print(f"Found {len(facilities)} facilities:", file=log)
        for f in facilities:
            print(f"  - {f['street']} ({f['url']})", file=log)
        print(file=log)

    # Fetch all facilities concurrently
    all_units = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        future_to_url = {
            pool.submit(scrape_facility, f["url"], log): f
            for f in facilities
        }
        for future in as_completed(future_to_url):
            facility = future_to_url[future]
            units = future.result()
            all_units.extend(units)
            if log:
                print(f"  Got {len(units)} unit types from {facility['street']}", file=log)

    return all_units


def filter_by_floor(units: list[dict], floor_filter: str) -> list[dict]:
    """Filter units by floor keyword (case-insensitive partial match)."""
    floor_filter = floor_filter.lower()
    return [u for u in units if floor_filter in u["floor"].lower()]


def print_units(units: list[dict], title: str = "Available Units", group_by_facility: bool = False):
    """Pretty-print a list of units, optionally grouped by facility."""
    if not units:
        print(f"\n{title}: None found.")
        return

    print(f"\n{'=' * 70}")
    print(f" {title} ({len(units)} units)")
    print(f"{'=' * 70}")

    if group_by_facility:
        grouped: dict[str, list[dict]] = {}
        for u in units:
            key = u["address"]
            grouped.setdefault(key, []).append(u)

        counter = 1
        for address, facility_units in sorted(grouped.items()):
            print(f"\n  --- {address} ({len(facility_units)} units) ---")
            for u in facility_units:
                print_single_unit(u, counter)
                counter += 1
    else:
        if units:
            print(f" Facility: {units[0]['facility']}")
            print(f" Address:  {units[0]['address']}")
        print(f"{'=' * 70}")
        for i, u in enumerate(units, 1):
            print_single_unit(u, i)

    print(f"\n{'=' * 70}\n")


def print_single_unit(u: dict, index: int):
    """Print a single unit entry."""
    promo_tag = f"  [{u['promotion']}]" if u["promotion"] else ""
    print(f"\n  [{index}] {u['name']} ({u['dimension']})")
    print(f"      Price:   {u['sale_display']}/mo  (reg {u['list_display']}){promo_tag}")
    print(f"      SKU:     {u['sku']}")
    print(f"      Floor:   {u['floor']}")
    print(f"      Door:    {u['door_type']}")
    print(f"      Avail:   {u['count']}")
    flags = []
    if u["climate_controlled"]:
        flags.append("Climate Controlled")
    if u["inside_unit"]:
        flags.append("Inside")
    if u["drive_up"]:
        flags.append("Drive-Up")
    if u["near_door_elevator"]:
        flags.append("Near Door/Elevator")
    if u["is_locker"]:
        flags.append("Locker")
    if flags:
        print(f"      Extras:  {', '.join(flags)}")


def main():
    parser = argparse.ArgumentParser(
        description="Scrape Public Storage unit availability"
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--url",
        default=None,
        help="Public Storage facility page URL",
    )
    source.add_argument(
        "--city",
        default=None,
        help=(
            "Search all facilities in a city. Format: STATE/CITY "
            "(e.g., 'ca/san-francisco', 'ny/new-york'). "
            "Maps to publicstorage.com/self-storage-STATE-CITY"
        ),
    )
    parser.add_argument(
        "--floor",
        default=None,
        help="Filter by floor (e.g., 'ground', 'upper', 'elevator'). Default: show all.",
    )
    parser.add_argument(
        "--max-price",
        type=float,
        default=None,
        help="Filter by max monthly price (uses the sale/online price)",
    )
    parser.add_argument(
        "--size",
        default=None,
        help="Filter by unit size category (e.g., 'small', 'medium', 'large')",
    )
    parser.add_argument(
        "--lockers",
        choices=["include", "exclude", "only"],
        default="include",
        help="Locker handling: 'include' (default), 'exclude', or 'only'.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output results as JSON",
    )
    args = parser.parse_args()

    log = sys.stderr if args.json else sys.stdout

    # Determine mode: city-wide search vs single facility
    if args.city:
        units = scrape_city(args.city, log=log)
        group = True
    else:
        url = args.url or "https://www.publicstorage.com/self-storage-ca-san-francisco/202.html"
        print(f"Fetching units from: {url}", file=log)
        try:
            html = fetch_page(url)
        except Exception as e:
            print(f"Error fetching page: {e}", file=sys.stderr)
            sys.exit(1)
        units = extract_units(html)
        group = False

    if not units:
        print("No units found. The page structure may have changed.", file=sys.stderr)
        sys.exit(1)

    print(f"\nTotal: {len(units)} unit types across all locations.", file=log)

    # Apply filters
    filtered = units
    if args.lockers == "exclude":
        filtered = [u for u in filtered if not u["is_locker"]]
    elif args.lockers == "only":
        filtered = [u for u in filtered if u["is_locker"]]
    if args.floor:
        filtered = filter_by_floor(filtered, args.floor)
    if args.max_price is not None:
        filtered = [u for u in filtered if u["sale_price"] is not None and u["sale_price"] <= args.max_price]
    if args.size:
        filtered = [u for u in filtered if u["unit_size"].lower() == args.size.lower()]

    has_filters = any([args.floor, args.max_price, args.size, args.lockers != "include"])
    if args.json:
        print(json.dumps(filtered, indent=2))
    else:
        title = "Filtered Units" if has_filters else "All Available Units"
        print_units(filtered, title, group_by_facility=group)


if __name__ == "__main__":
    main()
