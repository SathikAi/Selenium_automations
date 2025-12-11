#!/usr/bin/env python3
"""
sel_scraper_demo_v2.py — improved Selenium scraper

Features / improvements:
- Robust product detection and pagination (works with webscraper.io demo site by default)
- Optional filtering: if --query supplied the script filters titles; if omitted, scrapes all products
- Configurable visual wait: --visual-wait SECONDS (0 disables). Set to 7 to observe process.
- Uses WebDriverWait + expected_conditions for element waits (no plain sleeps for element detection)
- Polite small random delays between network actions (0.3–1.2s)
- Downloads images, saves CSV with timestamp, saves partial CSV on error
- Uses webdriver-manager for Chrome driver; supports headless Chrome
- Clear console logging and defensive error handling
- Minimal dependencies: selenium, webdriver-manager, requests
"""

from __future__ import annotations

import argparse
import csv
import os
import random
import re
import sys
import time
from datetime import datetime
from typing import Dict, List, Optional
from urllib.parse import urljoin, urlparse

import requests
from selenium import webdriver
from selenium.common.exceptions import (
    NoSuchElementException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

# ---------------- Configuration ----------------
DEFAULT_BASE_URL = "https://webscraper.io/test-sites/e-commerce/static"
DEFAULT_QUERY = ""  # empty -> scrape all
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
)

# Product selectors (CSS) tuned to webscraper.io demo site but conservative
PRODUCT_ITEM_SELECTOR = ".thumbnail"  # each product card
PRODUCT_TITLE_SELECTOR = ".title"
PRODUCT_PRICE_SELECTOR = ".price"
PRODUCT_IMAGE_SELECTOR = "img"
PRODUCT_RATING_SELECTOR = ".ratings .glyphicon-star"

# ---------------- Utilities ----------------
def sanitize_filename(text: str) -> str:
    """Return a filesystem-safe string."""
    text = text.strip().replace(" ", "_")
    return re.sub(r"(?u)[^-\w.]", "", text)


def polite_delay(min_s: float = 0.3, max_s: float = 1.2):
    """Small randomized polite delay between requests/actions."""
    time.sleep(random.uniform(min_s, max_s))


def visual_wait(seconds: float):
    """User-observable wait (for watching the browser)."""
    if seconds and seconds > 0:
        print(f"[~] Visual wait: sleeping {seconds} seconds to observe the browser...")
        time.sleep(seconds)


def ensure_dir(path: str):
    os.makedirs(path, exist_ok=True)


# ---------------- WebDriver Setup ----------------
def setup_driver(headless: bool = False, user_agent: str = USER_AGENT):
    options = webdriver.ChromeOptions()
    options.add_argument(f"user-agent={user_agent}")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--disable-infobars")
    options.add_argument("--disable-extensions")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    if headless:
        options.add_argument("--headless=new")
    service = ChromeService(ChromeDriverManager().install())
    driver = webdriver.Chrome(service=service, options=options)
    driver.set_page_load_timeout(30)
    return driver


# ---------------- Parsing Helpers ----------------
def absolutize_url(url: str, base: str) -> str:
    """Make relative or protocol-relative URL absolute using base."""
    if not url:
        return ""
    url = url.strip()
    if url.startswith("//"):
        parsed = urlparse(base)
        return f"{parsed.scheme}:{url}"
    if bool(urlparse(url).netloc):
        return url
    return urljoin(base, url)


def parse_product_element(elem, base_url: str) -> Dict:
    """Extract product info from the product element; handle missing fields gracefully."""
    rec = {"title": "", "price": "", "rating": "", "product_url": "", "image_url": ""}
    try:
        try:
            title_elem = elem.find_element(By.CSS_SELECTOR, PRODUCT_TITLE_SELECTOR)
            rec["title"] = title_elem.text.strip()
            href = title_elem.get_attribute("href") or ""
            rec["product_url"] = absolutize_url(href, base_url)
        except NoSuchElementException:
            pass

        try:
            price_elem = elem.find_element(By.CSS_SELECTOR, PRODUCT_PRICE_SELECTOR)
            rec["price"] = price_elem.text.strip()
        except NoSuchElementException:
            rec["price"] = ""

        try:
            img_elem = elem.find_element(By.CSS_SELECTOR, PRODUCT_IMAGE_SELECTOR)
            src = img_elem.get_attribute("src") or img_elem.get_attribute("data-src") or ""
            rec["image_url"] = absolutize_url(src, base_url)
        except NoSuchElementException:
            rec["image_url"] = ""

        try:
            stars = elem.find_elements(By.CSS_SELECTOR, PRODUCT_RATING_SELECTOR)
            rec["rating"] = str(len(stars))
        except Exception:
            rec["rating"] = ""
    except Exception:
        # If anything unexpected occurs, return whatever we managed to fetch
        pass
    return rec


# ---------------- CSV & Images ----------------
def save_csv(records: List[Dict], query: str, ts: str) -> str:
    fname = f"results_{sanitize_filename(query or 'all')}_{ts}.csv"
    headers = ["index", "title", "price", "rating", "product_url", "image_url"]
    with open(fname, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers)
        writer.writeheader()
        for i, r in enumerate(records, start=1):
            writer.writerow(
                {
                    "index": i,
                    "title": r.get("title", ""),
                    "price": r.get("price", ""),
                    "rating": r.get("rating", ""),
                    "product_url": r.get("product_url", ""),
                    "image_url": r.get("image_url", ""),
                }
            )
    print(f"[+] CSV saved: {fname}")
    return fname


def download_image(url: str, dest: str, timeout: int = 15) -> bool:
    headers = {"User-Agent": USER_AGENT}
    try:
        resp = requests.get(url, headers=headers, timeout=timeout)
        resp.raise_for_status()
        with open(dest, "wb") as fh:
            fh.write(resp.content)
        return True
    except Exception as e:
        print(f"    [!] Image download failed ({url}): {e}")
        return False


# ---------------- Pagination Helpers ----------------
def find_and_click_next(driver) -> bool:
    """
    Try multiple strategies to find the 'next page' control and click it.
    Returns True if clicked, False otherwise.
    """
    # Strategy 1: rel="next"
    try:
        el = driver.find_element(By.CSS_SELECTOR, "a[rel='next']")
        el.click()
        return True
    except NoSuchElementException:
        pass
    except Exception:
        pass

    # Strategy 2: pagination arrow symbols (›, >)
    try:
        candidates = driver.find_elements(By.CSS_SELECTOR, "ul.pagination li a")
        for a in candidates:
            txt = (a.text or "").strip()
            if txt in ("›", ">", "Next", "next", "»"):
                try:
                    a.click()
                    return True
                except Exception:
                    continue
    except Exception:
        pass

    # Strategy 3: anchor with class containing 'next'
    try:
        a = driver.find_element(By.CSS_SELECTOR, "a.next, li.next a")
        a.click()
        return True
    except Exception:
        pass

    return False


# ---------------- Main Scraper ----------------
def run_scraper(
    base_url: str,
    query: Optional[str],
    limit: int,
    headless: bool,
    visual_wait_seconds: float,
):
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    records: List[Dict] = []
    images_dir = os.path.join("images", sanitize_filename(query or "all"))
    ensure_dir(images_dir)

    driver = None
    try:
        print(f"[+] Launching Chrome (headless={headless})")
        driver = setup_driver(headless=headless)
        wait = WebDriverWait(driver, 15)

        print(f"[+] Opening base URL: {base_url}")
        driver.get(base_url)
        visual_wait(visual_wait_seconds)

        collected = 0
        page_num = 1

        # Main pagination loop
        while collected < limit:
            # Wait for product cards to appear
            try:
                wait.until(EC.presence_of_all_elements_located((By.CSS_SELECTOR, PRODUCT_ITEM_SELECTOR)))
            except TimeoutException:
                print("[!] Timeout waiting for product elements. Breaking out.")
                break

            visual_wait(visual_wait_seconds)

            elems = driver.find_elements(By.CSS_SELECTOR, PRODUCT_ITEM_SELECTOR)
            print(f"[+] Page {page_num}: {len(elems)} product elements found.")

            for elem in elems:
                if collected >= limit:
                    break
                data = parse_product_element(elem, base_url)

                # If a query provided, filter titles, otherwise accept all
                if query:
                    title = (data.get("title") or "").lower()
                    if query.lower() not in title:
                        # not a match -> skip
                        continue

                # Skip empty records with no title and no url
                if not (data.get("title") or data.get("product_url")):
                    continue

                records.append(data)
                collected += 1
                print(f"[+] Collected #{collected}: {data.get('title')[:80]} | {data.get('price')}")
                # small per-product polite delay
                polite_delay()
                # visual wait after each product (user requested)
                visual_wait(visual_wait_seconds)

            if collected >= limit:
                print("[+] Reached requested limit.")
                break

            # polite delay before trying to move to next page
            polite_delay()

            # Try to click next page
            clicked = False
            try:
                clicked = find_and_click_next(driver)
            except Exception as e:
                print(f"[!] Error while trying to click next: {e}")
                clicked = False

            if clicked:
                page_num += 1
                print(f"[+] Navigated to page {page_num}.")
                visual_wait(visual_wait_seconds)
                polite_delay(0.3, 0.9)
                continue
            else:
                print("[+] No next page found. Ending pagination.")
                break

        # Trim records to requested limit
        records = records[:limit]

        # Download images (sequentially)
        print(f"[+] Downloading {len(records)} images into: {images_dir}")
        for idx, rec in enumerate(records, start=1):
            img_url = rec.get("image_url") or ""
            if not img_url:
                print(f"    [-] #{idx}: no image URL; skipping.")
                continue

            # sanitize extension
            pathpart = urlparse(img_url).path
            ext = os.path.splitext(pathpart)[1] or ".jpg"
            if len(ext) > 6 or not re.match(r"^\.\w{1,6}$", ext):
                ext = ".jpg"

            dest = os.path.join(images_dir, f"{idx}{ext}")
            ok = download_image(img_url, dest)
            if ok:
                print(f"    [+] #{idx} image saved -> {dest}")
            else:
                print(f"    [!] #{idx} image failed.")
            # visual wait after each image if requested
            visual_wait(visual_wait_seconds)

        # Save CSV
        csv_path = save_csv(records, query or "all", ts)
        print(f"[+] Done. Collected {len(records)} records. CSV: {csv_path}")

    except Exception as exc:
        print(f"[!] Fatal error: {exc}")
        if records:
            safe_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            print("[+] Attempting to save partial results before exiting...")
            try:
                save_csv(records, (query or "partial"), safe_ts)
            except Exception as e2:
                print(f"[!] Failed to save partial CSV: {e2}")
        raise
    finally:
        if driver:
            try:
                driver.quit()
            except WebDriverException:
                pass
        print("[+] Driver quit; exiting.")


# ---------------- CLI ----------------
def parse_args():
    p = argparse.ArgumentParser(description="Improved Selenium scraper (sel_scraper_demo_v2.py)")
    p.add_argument("--query", "-q", default=DEFAULT_QUERY, help="Search/filter query (leave empty to scrape all).")
    p.add_argument("--limit", "-n", type=int, default=10, help="Number of products to collect.")
    p.add_argument("--headless", action="store_true", help="Run Chrome in headless mode.")
    p.add_argument("--base-url", default=DEFAULT_BASE_URL, help="Base URL to start scraping from.")
    p.add_argument(
        "--visual-wait",
        type=float,
        default=0.0,
        help="Seconds to visually wait after major steps and per product (0 disables). Set 7 to watch everything.",
    )
    return p.parse_args()


def main():
    args = parse_args()
    print(f"[+] Starting with query='{args.query}', limit={args.limit}, headless={args.headless}, visual_wait={args.visual_wait}s")
    try:
        run_scraper(
            base_url=args.base_url,
            query=args.query.strip() or "",
            limit=args.limit,
            headless=args.headless,
            visual_wait_seconds=args.visual_wait,
        )
    except Exception as e:
        print(f"[x] Exited with error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
