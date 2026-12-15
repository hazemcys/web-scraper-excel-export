#!/usr/bin/env python3
"""Dynamic e-commerce scraper (Playwright, sync API).

Handles four cases that plain HTTP scrapers struggle with:
  load_more        click a "Load more" button until every product is shown
  infinite_scroll  scroll until no new products appear
  ajax             AJAX pagination: pages change, the URL does not
  details          open every product page and collect its full details

Usage:
  python scrape.py --case all
  python scrape.py --case ajax --record     # visible browser + .webm video

URLs, selectors and delays are in config.toml.
"""
from __future__ import annotations

import argparse
import logging
import random
import re
import shutil
import sys
import time
import tomllib
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

import pandas as pd
from playwright.sync_api import Page, TimeoutError as PWTimeout, sync_playwright

CASES = ["load_more", "infinite_scroll", "ajax", "details"]
SHEET_NAMES = {
    "load_more": "Load more",
    "infinite_scroll": "Infinite scroll",
    "ajax": "AJAX pagination",
    "details": "Product details",
}
ROOT = Path(__file__).resolve().parent
log = logging.getLogger("scraper")


# --------------------------------------------------------------------------- helpers

def load_config(path: Path) -> dict:
    with open(path, "rb") as fh:
        return tomllib.load(fh)


class Scraper:
    """Holds the page, the config and the polite/robust primitives every case uses."""

    def __init__(self, page: Page, cfg: dict, record: bool):
        self.page = page
        self.cfg = cfg
        self.record = record
        self.base = cfg["base_url"]
        self.sel = cfg["selectors"]["listing"]
        self.delays = cfg["delays"]
        self.expected: dict[str, int] = {}  # category -> total the site says it has

    def note_expected(self, cat: str) -> None:
        """Read the site's own "N items" badge so the row count can be checked."""
        badge = self.page.locator(self.sel["item_count"])
        if badge.count():
            n = to_number(badge.first.inner_text())
            if n is not None:
                self.expected[cat] = int(n)

    def check_count(self, case: str, cat: str, got: int) -> None:
        want = self.expected.get(cat)
        if want is None:
            log.info("[%s] %s: %d products (site shows no total)", case, cat, got)
        elif got == want:
            log.info("[%s] %s: %d products, matches the site's %d items", case, cat, got, want)
        else:
            log.warning("[%s] %s: %d products but the site says %d items", case, cat, got, want)

    # -- politeness and robustness ------------------------------------------------
    def pause(self) -> None:
        time.sleep(random.uniform(self.delays["min_s"], self.delays["max_s"]))

    def retry(self, action, what: str):
        """Run action(); on a timeout wait and try again (config: retry.attempts)."""
        attempts = 1 + self.cfg["retry"]["attempts"]
        for n in range(1, attempts + 1):
            try:
                return action()
            except PWTimeout:
                if n == attempts:
                    log.error("Timed out %s (gave up after %d attempts)", what, attempts)
                    raise
                log.warning("Timed out %s, retrying (%d/%d)", what, n, attempts - 1)
                time.sleep(self.cfg["retry"]["backoff_s"])

    def goto(self, url: str) -> None:
        self.retry(lambda: self.page.goto(url, wait_until="domcontentloaded"), f"loading {url}")
        self.pause()

    def url(self, path: str) -> str:
        return urljoin(self.base, path)

    def categories(self) -> list[str]:
        cats = self.cfg["categories"]
        cap = self.cfg["record"]["max_categories"] if self.record else 0
        return cats[:cap] if cap else cats

    # -- extraction ----------------------------------------------------------------
    def card_count(self) -> int:
        return self.page.locator(self.sel["card"]).count()

    def extract_cards(self, category: str) -> list[dict]:
        """Read every product card on the page in one browser round-trip."""
        s = self.sel
        rows = self.page.eval_on_selector_all(
            s["card"],
            """(cards, s) => cards.map(c => {
                const q = sel => c.querySelector(sel);
                const a = q(s.title);
                return {
                    title: a ? (a.getAttribute('title') || a.textContent) : null,
                    price: q(s.price)?.textContent ?? null,
                    description: q(s.description)?.textContent ?? null,
                    review_count: q(s.review_count)?.textContent ?? null,
                    rating: c.querySelectorAll(s.rating_star).length,
                    product_url: a ? a.href : null,
                };
            })""",
            s,
        )
        for r in rows:
            r["category"] = category
        return rows

    def wait_for_more_cards(self, previous: int, timeout_ms: int | None = None) -> bool:
        """True if the card count grows past `previous` within the configured wait."""
        try:
            self.page.wait_for_function(
                "([sel, n]) => document.querySelectorAll(sel).length > n",
                arg=[self.sel["card"], previous],
                timeout=timeout_ms or self.delays["wait_new_items_ms"],
            )
            return True
        except PWTimeout:
            return False

    # ----------------------------------------------------------------- case 1
    def case_load_more(self) -> list[dict]:
        c = self.cfg["cases"]["load_more"]
        rows: list[dict] = []
        for cat in self.categories():
            self.goto(self.url(c["start_path"] + cat))
            self.note_expected(cat)
            button = self.page.locator(c["load_more_button"])
            clicks = 0
            while True:
                before = self.card_count()
                if not button.is_visible():
                    log.info("[load_more] %s: button gone after %d clicks", cat, clicks)
                    break
                self.retry(lambda: button.click(), "clicking 'More'")
                clicks += 1
                if not self.wait_for_more_cards(before):
                    # One more chance: the click may have been swallowed.
                    if button.is_visible():
                        log.warning("[load_more] %s: no new items after click %d, retrying", cat, clicks)
                        button.click()
                        if not self.wait_for_more_cards(before):
                            log.info("[load_more] %s: still no new items, stopping", cat)
                            break
                    else:
                        break
                log.info("[load_more] %s: click %d -> %d products", cat, clicks, self.card_count())
                self.pause()
            found = self.extract_cards(cat)
            self.check_count("load_more", cat, len(found))
            rows += found
        return rows

    # ----------------------------------------------------------------- case 2
    def case_infinite_scroll(self) -> list[dict]:
        c = self.cfg["cases"]["infinite_scroll"]
        rows: list[dict] = []
        for cat in self.categories():
            self.goto(self.url(c["start_path"] + cat))
            self.note_expected(cat)
            idle, scrolls = 0, 0
            while idle < self.delays["scroll_idle_rounds"]:
                before = self.card_count()
                # A real wheel scroll (shows up in the video), then jump to the bottom.
                self.page.mouse.wheel(0, 2500)
                self.page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                scrolls += 1
                if self.wait_for_more_cards(before, self.delays["scroll_wait_ms"]):
                    idle = 0
                    log.info("[infinite_scroll] %s: scroll %d -> %d products", cat, scrolls, self.card_count())
                    self.pause()
                else:
                    idle += 1
                    log.info("[infinite_scroll] %s: scroll %d loaded nothing (%d/%d)",
                             cat, scrolls, idle, self.delays["scroll_idle_rounds"])
            found = self.extract_cards(cat)
            self.check_count("infinite_scroll", cat, len(found))
            rows += found
        return rows

    # ----------------------------------------------------------------- case 3
    def case_ajax(self) -> list[dict]:
        c = self.cfg["cases"]["ajax"]
        rows: list[dict] = []
        for cat in self.categories():
            start = self.url(c["start_path"] + cat)
            self.goto(start)
            self.note_expected(cat)
            page_no = 1
            cat_rows = 0
            while True:
                found = self.extract_cards(cat)
                active = self.page.locator(c["active_page"]).first.inner_text().strip()
                log.info("[ajax] %s: page %s, %d products, url=%s", cat, active, len(found), self.page.url)
                rows += found
                cat_rows += len(found)
                nxt = self.page.locator(c["next_button"])
                if nxt.count() == 0 or nxt.is_disabled():
                    break
                first_href = found[0]["product_url"] if found else None
                self.retry(lambda: nxt.click(), "clicking 'Next'")
                # The URL does not change, so wait for the content itself to change.
                self.retry(
                    lambda: self.page.wait_for_function(
                        "([sel, old]) => { const a = document.querySelector(sel); return a && a.href !== old; }",
                        arg=[f'{self.sel["card"]} {self.sel["title"]}', first_href],
                        timeout=self.delays["wait_new_items_ms"],
                    ),
                    f"waiting for AJAX page {page_no + 1}",
                )
                page_no += 1
                self.pause()
            if self.page.url != start:
                log.warning("[ajax] URL changed during pagination: %s", self.page.url)
            self.check_count("ajax", cat, cat_rows)
        return rows

    # ----------------------------------------------------------------- case 4
    def collect_detail_links(self) -> list[tuple[str, str]]:
        c = self.cfg["cases"]["details"]
        cap = self.cfg["record"]["max_detail_products"] if self.record else c["max_products"]
        links: list[tuple[str, str]] = []
        for cat in self.categories():
            self.goto(self.url(c["start_path"] + cat))
            self.note_expected(cat)
            pages = 1
            while True:
                hrefs = self.page.eval_on_selector_all(
                    f'{self.sel["card"]} {self.sel["title"]}', "els => els.map(e => e.href)")
                links += [(cat, h) for h in hrefs]
                nxt = self.page.locator(c["next_page_link"])
                if nxt.count() == 0 or (cap and len(links) >= cap):
                    break
                self.goto(self.url(nxt.first.get_attribute("href")))
                pages += 1
            log.info("[details] %s: %d product links on %d listing pages", cat, sum(1 for l in links if l[0] == cat), pages)
            if cap and len(links) >= cap:
                log.info("[details] stopping at %d products (cap from config)", cap)
                return links[:cap]
        return links

    def case_details(self) -> list[dict]:
        d = self.cfg["selectors"]["detail"]
        links = self.collect_detail_links()
        rows: list[dict] = []
        failed = 0
        for i, (cat, href) in enumerate(links, 1):
            try:
                rows.append(self.scrape_detail_page(cat, href, d))
            except PWTimeout:
                failed += 1
                log.error("[details] skipped %s after retry (timeout)", href)
            if i % 10 == 0 or i == len(links):
                log.info("[details] %d/%d product pages done", i, len(links))
        if failed:
            log.warning("[details] %d product pages could not be scraped", failed)
        if len(links) == sum(self.expected.values()):
            for cat in self.expected:
                self.check_count("details", cat, sum(1 for r in rows if r["category"] == cat))
        return rows

    def scrape_detail_page(self, cat: str, href: str, d: dict) -> dict:
        self.goto(href)
        p = self.page

        def text(sel: str):
            loc = p.locator(sel)
            return loc.first.inner_text() if loc.count() else None

        row = {
            "title": text(d["title"]),
            "price": text(d["price"]),
            "description": text(d["description"]),
            "review_count": text(d["review_count"]),
            "rating": p.locator(d["rating_star"]).count(),
            "product_url": href,
            "category": cat,
        }
        # Extra fields shown on the detail page.
        cur = p.locator(d["currency"])
        row["currency"] = cur.first.get_attribute("content") if cur.count() else None
        img = p.locator(d["image"])
        row["image_url"] = urljoin(self.base, img.first.get_attribute("src")) if img.count() else None
        colors = p.locator(f'{d["color_select"]} option')
        row["color_options"] = ", ".join(
            v for v in (colors.nth(k).get_attribute("value") for k in range(colors.count())) if v) or None

        swatches = p.locator(d["swatch_button"])
        if swatches.count():
            label = (text(d["swatch_label"]) or "Option").strip().rstrip(":")
            available, unavailable, prices = [], [], []
            for k in range(swatches.count()):
                btn = swatches.nth(k)
                value = btn.get_attribute("value")
                if btn.is_disabled():
                    unavailable.append(value)
                    continue
                available.append(value)
                # Price depends on the selected option: click it and read the price.
                btn.click()
                p.wait_for_timeout(150)
                prices.append(f"{value}: {(text(d['option_price']) or '').strip()}")
            row["option_name"] = label
            row["options_available"] = ", ".join(available)
            row["options_unavailable"] = ", ".join(unavailable) or None
            row["price_by_option"] = "; ".join(prices)
        return row


# --------------------------------------------------------------------------- cleaning

def to_number(value):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    m = re.search(r"-?\d[\d,]*\.?\d*", str(value))
    return float(m.group().replace(",", "")) if m else None


def clean(rows: list[dict]) -> tuple[pd.DataFrame, int]:
    df = pd.DataFrame(rows)
    if df.empty:
        return df, 0
    for col in df.columns:
        # object in pandas 2, the "str" dtype in pandas 3
        if df[col].dtype == object or pd.api.types.is_string_dtype(df[col]):
            df[col] = df[col].map(lambda v: re.sub(r"\s+", " ", v).strip() if isinstance(v, str) else v)
            df[col] = df[col].replace("", None)
    df["price"] = df["price"].map(to_number)
    df["review_count"] = df["review_count"].map(to_number).astype("Int64")
    df["rating"] = df["rating"].astype("Int64")
    before = len(df)
    df = df.dropna(subset=["product_url"]).drop_duplicates(subset="product_url", keep="first")
    first = ["title", "price", "description", "review_count", "rating", "product_url", "category"]
    df = df[first + [c for c in df.columns if c not in first]].reset_index(drop=True)
    return df, before - len(df)


# --------------------------------------------------------------------------- output

def write_outputs(results: dict, summary: list[dict], out_dir: Path, excel_name: str, suffix: str = "") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    for case, df in results.items():
        df.to_csv(out_dir / f"{case}{suffix}.csv", index=False, encoding="utf-8")
    xlsx = out_dir / excel_name.replace(".xlsx", f"{suffix}.xlsx")
    with pd.ExcelWriter(xlsx, engine="openpyxl") as xw:
        pd.DataFrame(summary).to_excel(xw, sheet_name="Summary", index=False)
        for case, df in results.items():
            df.to_excel(xw, sheet_name=SHEET_NAMES[case], index=False)
        for ws in xw.book.worksheets:
            style_sheet(ws)
    return xlsx


def style_sheet(ws) -> None:
    from openpyxl.styles import Font, PatternFill

    header_fill = PatternFill("solid", fgColor="1F4E78")
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = header_fill
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for col in ws.columns:
        header = col[0].value
        width = max(len(str(c.value)) if c.value is not None else 0 for c in col[1:]) if len(col) > 1 else 0
        # +4 leaves room for the filter arrow next to the header text
        width = max(width + 2, len(str(header)) + 4, 10)
        ws.column_dimensions[col[0].column_letter].width = min(width, 55)
        if header == "price":
            for c in col[1:]:
                c.number_format = '"$"#,##0.00'


# --------------------------------------------------------------------------- main

def run_case(pw, cfg: dict, case: str, record: bool) -> tuple[pd.DataFrame, dict]:
    b = cfg["browser"]
    launch = {"headless": b["headless"] and not record}
    if record:
        launch["slow_mo"] = cfg["record"]["slow_mo_ms"]
    browser = pw.chromium.launch(**launch)
    video_dir = ROOT / cfg["output"]["dir"] / cfg["output"]["video_dir"]
    ctx_args = {"viewport": b["viewport"], "user_agent": b["user_agent"]}
    if record:
        tmp = video_dir / f".tmp_{case}"
        ctx_args |= {"record_video_dir": str(tmp), "record_video_size": cfg["record"]["video_size"],
                     "viewport": cfg["record"]["video_size"]}
    context = browser.new_context(**ctx_args)
    context.set_default_navigation_timeout(b["navigation_timeout_ms"])
    context.set_default_timeout(b["action_timeout_ms"])
    blocked = b["block_url_substrings"]
    context.route("**/*", lambda r: r.abort() if any(s in r.request.url for s in blocked) else r.continue_())
    page = context.new_page()

    started = time.perf_counter()
    status, rows = "ok", []
    scraper = Scraper(page, cfg, record)
    try:
        rows = getattr(scraper, f"case_{case}")()
    except Exception as exc:  # keep going with the other cases, report in the summary
        log.exception("[%s] failed", case)
        status = f"failed: {type(exc).__name__}: {str(exc).splitlines()[0][:150]}"
    finally:
        video = page.video
        context.close()
        browser.close()
    elapsed = time.perf_counter() - started

    if record and video:
        target = video_dir / f"{case}.webm"
        shutil.move(video.path(), target)
        shutil.rmtree(video_dir / f".tmp_{case}", ignore_errors=True)
        log.info("[%s] video saved: %s", case, target.relative_to(ROOT))

    df, dupes = clean(rows)
    if status == "ok" and df.empty:
        status = "failed: no products found"
    elif status == "ok" and scraper.expected and len(df) != sum(scraper.expected.values()) and not record:
        status = f"warning: {len(df)} rows, site shows {sum(scraper.expected.values())}"
    log.info("[%s] %d rows (%d duplicates removed) in %.1fs", case, len(df), dupes, elapsed)
    summary = {
        "case": case,
        "sheet": SHEET_NAMES[case],
        "start_url": urljoin(cfg["base_url"], cfg["cases"][case]["start_path"]),
        "rows": len(df),
        "site_item_count": sum(scraper.expected.values()) or None,
        "duplicates_removed": dupes,
        "run_time_s": round(elapsed, 1),
        "status": status,
        "scraped_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    return df, summary


def main() -> int:
    ap = argparse.ArgumentParser(description="Scrape dynamic e-commerce pages with Playwright.")
    ap.add_argument("--case", choices=CASES + ["all"], default="all", help="which case to run")
    ap.add_argument("--record", action="store_true",
                    help="run the browser visibly and save a .webm video per case")
    ap.add_argument("--config", default=str(ROOT / "config.toml"), help="path to config.toml")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s",
                        datefmt="%H:%M:%S")
    cfg = load_config(Path(args.config))
    cases = CASES if args.case == "all" else [args.case]
    out_dir = ROOT / cfg["output"]["dir"]

    results, summary = {}, []
    total_start = time.perf_counter()
    with sync_playwright() as pw:
        for case in cases:
            log.info("=== %s ===", case)
            df, info = run_case(pw, cfg, case, args.record)
            results[case] = df
            summary.append(info)

    summary.append({"case": "TOTAL", "rows": sum(s["rows"] for s in summary),
                    "site_item_count": sum(s["site_item_count"] or 0 for s in summary) or None,
                    "duplicates_removed": sum(s["duplicates_removed"] for s in summary),
                    "run_time_s": round(time.perf_counter() - total_start, 1)})
    # Demo runs are capped, so they get their own files and never overwrite a full run.
    suffix = "_demo" if args.record else ""
    xlsx = write_outputs(results, summary, out_dir, cfg["output"]["excel_file"], suffix)
    log.info("Excel: %s | CSV: %s", xlsx.relative_to(ROOT),
             ", ".join(f"{c}{suffix}.csv" for c in results))
    for s in summary:
        log.info("  %-16s rows=%-5s time=%ss %s", s["case"], s["rows"], s["run_time_s"], s.get("status", ""))
    return 0 if all(s.get("status", "ok") == "ok" for s in summary) else 1


if __name__ == "__main__":
    sys.exit(main())
