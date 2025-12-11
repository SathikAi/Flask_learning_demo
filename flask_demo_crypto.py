"""
flask_demo_crypto_app.py

Flask wrapper for the async CoinMarketCap scraper (single-file).
- Endpoints:
  GET /            -> simple index/help
  GET /scrape      -> run scraper and return JSON with results + download links
  GET /download/<filename> -> download saved file
  GET /debug_registry -> (dev) list saved files

Notes:
- Install dependencies in the same Python environment you run this file:
    pip install flask pandas openpyxl playwright
    python -m playwright install
- This implementation uses asyncio.run(...) inside the Flask route (blocking request)
  which is fine for testing and single-user local usage. For production, consider
  converting to an async ASGI server or running the scraping job in a background worker.
"""

import os
import re
import csv
import logging
import tempfile
import asyncio
from typing import List, Dict, Optional

from flask import Flask, request, jsonify, url_for, send_file, abort

# Try imports that may fail (friendly message if missing)
try:
    import pandas as pd
except Exception:
    pd = None

try:
    from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError
except Exception:
    async_playwright = None
    PlaywrightTimeoutError = Exception  # fallback

# ---------------------------
# Config & logging
# ---------------------------
app = Flask(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger("cmc_flask")

START_URL = "https://coinmarketcap.com/"

# ---------------------------
# Utility helpers
# ---------------------------
def clean_text(s: Optional[str]) -> str:
    if s is None:
        return ""
    return re.sub(r"\s+", " ", s).strip()

def likely_money(s: str) -> bool:
    return bool(s and "$" in s)

def likely_percent(s: str) -> bool:
    return bool(s and "%" in s)

# ---------------------------
# Improved helpers & extractor
# ---------------------------
def parse_money(s: str) -> str:
    """
    Normalize money-like strings: keep $ + human readable (no trailing junk).
    Return original string if it doesn't look like a dollar amount.
    Examples:
      "$1,234.56" -> "$1,234.56"
      "$6.54M$6,542,700" -> "$6.54M"  (choose short version if both present)
    """
    if not s:
        return ""
    s = s.strip()
    # find all $xxx patterns (optionally with suffix)
    parts = re.findall(r"\$[\d\.,]+(?:[KMBTkmB]|bn|m|b)?", s)
    if parts:
        # prefer one with suffix if available (human-friendly)
        with_suffix = [p for p in parts if re.search(r"[KMBTkmB]$", p) or re.search(r"(bn|m|b)$", p, re.IGNORECASE)]
        if with_suffix:
            return with_suffix[0]
        # else choose the shortest (likely price)
        parts.sort(key=len)
        return parts[0]
    return s

async def safe_text(locator, timeout=500) -> str:
    try:
        txt = await locator.text_content(timeout=timeout)
        return clean_text(txt)
    except Exception:
        return ""

async def extract_from_row(row) -> Dict[str, str]:
    """
    Improved extraction: use a mix of precise selectors and safer fallbacks.
    Returns dict with keys: rank,name,symbol,price,change_24h,market_cap,volume_24h,circulating_supply
    """
    data = {k: "" for k in ("rank","name","symbol","price","change_24h","market_cap","volume_24h","circulating_supply")}

    # 1) Try precise selectors first (if page structure matches)
    try:
        # rank: usually first cell or a cell with plain number
        try:
            rank_el = row.locator("td").nth(0)
            rank_txt = await safe_text(rank_el)
            m = re.match(r"^\s*(\d{1,5})\b", rank_txt)
            if m:
                data["rank"] = m.group(1)
        except Exception:
            pass

        # NAME & SYMBOL: coin name cell usually contains an anchor with a text for name,
        # and a sibling small/span for symbol. Try a few common patterns.
        try:
            a = row.locator("a[href*='/currencies/']").first
            if await a.count() > 0:
                # Prefer header-like element inside a for name
                name_el = a.locator("h3, h2, p").first
                if await name_el.count() > 0:
                    data["name"] = clean_text(await name_el.text_content())
                # symbol often in a small, span, or second p
                possible_sym = []
                for sel in ["small", "span", "p"]:
                    try:
                        s = a.locator(sel).nth(1)
                        if await s.count() > 0:
                            possible_sym.append(clean_text(await s.text_content()))
                    except Exception:
                        pass
                if possible_sym:
                    sym_text = re.sub(r"[\(\)]", "", possible_sym[0])
                    if 1 < len(sym_text) <= 10:
                        data["symbol"] = sym_text
        except Exception:
            pass

        # PRICE: look for first short $ string in the row (precise selector fallback)
        try:
            price_sel = row.locator("td >> a[href*='/price/'], td >> span:has-text('$')")
            if await price_sel.count() > 0:
                price_txt = clean_text(await price_sel.first.text_content())
                data["price"] = parse_money(price_txt)
        except Exception:
            pass

        # 24H change: prefer an element containing '%' inside the row
        try:
            change_el = row.locator("td:has-text('%'), span:has-text('%')").first
            if await change_el.count() > 0:
                data["change_24h"] = clean_text(await change_el.text_content())
        except Exception:
            pass

        # market cap & volume: pick $-values from the row and choose heuristically
        try:
            full_text = clean_text(await row.text_content())
            dollars = re.findall(r"\$[\d,\.]+(?:[KMBTkmB]|bn|m|b)?", full_text)
            if dollars:
                market = None
                volume = None
                suffixed = [d for d in dollars if re.search(r"[KMBTkmB]$", d) or re.search(r"(bn|m|b)$", d, re.IGNORECASE)]
                if suffixed:
                    suffixed.sort(key=len, reverse=True)
                    market = suffixed[0]
                    remaining = [d for d in dollars if d != market]
                    if remaining:
                        volume = remaining[0]
                else:
                    sorted_d = sorted(dollars, key=len, reverse=True)
                    market = sorted_d[0]
                    volume = sorted_d[1] if len(sorted_d) > 1 else ""
                data["market_cap"] = parse_money(market) if market else ""
                data["volume_24h"] = parse_money(volume) if volume else ""
        except Exception:
            pass

        # circulating supply: find token-like pattern (numbers + symbol, not $)
        try:
            text = await row.text_content()
            circ_match = re.search(r"(\d[\d,\.]*\s*[A-Za-z]{1,6})", text)
            if circ_match:
                circ = clean_text(circ_match.group(1))
                if "$" not in circ:
                    data["circulating_supply"] = circ
        except Exception:
            pass

    except Exception as e:
        logger.exception("extract_from_row (improved) unexpected error: %s", e)

    # 2) Final fallback: if some fields still missing, scan tds heuristically
    try:
        if not data["name"] or not data["symbol"] or not data["price"]:
            tds = []
            try:
                td_count = await row.locator("td").count()
                for i in range(td_count):
                    tds.append(clean_text(await row.locator("td").nth(i).text_content()))
            except Exception:
                tds = []

            # Heuristics: name+symbol often present in one of the first three tds
            if not data["name"] or not data["symbol"]:
                for t in tds[:3]:
                    parts = re.split(r"\s{2,}|\n", t)
                    for p in parts:
                        p = p.strip()
                        m = re.match(r"^(.+?)\s+([A-Z0-9]{2,6})$", p)
                        if m:
                            if not data["name"]:
                                data["name"] = m.group(1).strip()
                            if not data["symbol"]:
                                data["symbol"] = m.group(2).strip()
                            break
                        if not data["name"] and len(p.split()) <= 4 and re.search(r"[A-Za-z]", p):
                            data["name"] = p

            # pick first $ short string if price missing
            if not data["price"]:
                for t in tds:
                    if "$" in t and len(t) < 30:
                        data["price"] = parse_money(t)
                        break

            # final pass for market/volume if not set above
            if not data["market_cap"]:
                dollar_vals = [t for t in tds if "$" in t]
                if dollar_vals:
                    sorted_d = sorted(dollar_vals, key=len, reverse=True)
                    data["market_cap"] = parse_money(sorted_d[0])
                    if len(sorted_d) > 1:
                        data["volume_24h"] = parse_money(sorted_d[1])
    except Exception:
        pass

    # Cleanup: trim
    for k in data:
        if isinstance(data[k], str):
            data[k] = clean_text(data[k])
    return data

# ---------------------------
# Async scraper
# ---------------------------
async def scrape_top_n(target_count=20, headless=True, wait_timeout=15000, max_page_nav=5) -> List[Dict[str,str]]:
    if async_playwright is None:
        raise RuntimeError("Playwright is not available. Install it with: pip install playwright && python -m playwright install")

    results: List[Dict[str,str]] = []
    navigations = 0

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=headless)
        context = await browser.new_context()
        page = await context.new_page()
        logger.info("Opening %s", START_URL)
        try:
            await page.goto(START_URL, timeout=wait_timeout)
            await page.wait_for_selector("tbody tr", timeout=wait_timeout)
        except PlaywrightTimeoutError:
            logger.warning("Timed out waiting for table rows. The site may be slow or layout may have changed.")
        except Exception as e:
            logger.exception("Error loading page: %s", e)
            await browser.close()
            return results

        await asyncio.sleep(1.0)

        while len(results) < target_count and navigations < max_page_nav:
            navigations += 1
            logger.info("Scanning page (nav=%d). Collected so far: %d", navigations, len(results))

            try:
                rows = page.locator("tbody tr")
                row_count = await rows.count()
            except Exception as e:
                logger.exception("Failed to locate rows: %s", e)
                row_count = 0

            logger.info("Found %d rows on page", row_count)

            for i in range(row_count):
                if len(results) >= target_count:
                    break
                try:
                    row = rows.nth(i)
                    try:
                        await row.wait_for(state="visible", timeout=2000)
                    except Exception:
                        pass

                    data = await extract_from_row(row)
                    if not data["name"] and not data["price"] and not data["rank"]:
                        continue

                    if data["rank"] and any(r.get("rank") == data["rank"] for r in results):
                        continue
                    if data["name"] and any(r.get("name") == data["name"] for r in results):
                        continue

                    logger.info("Collected: %s | %s | %s | %s", data.get("rank"), data.get("name"), data.get("symbol"), data.get("price"))
                    results.append(data)
                except Exception as e:
                    logger.exception("Error processing row %d: %s", i, e)
                    continue

            if len(results) < target_count:
                try:
                    next_btn = page.locator("button[aria-label='Next'], a[aria-label='Next']")
                    if await next_btn.count() > 0 and await next_btn.is_enabled():
                        logger.info("Clicking Next to paginate...")
                        await next_btn.first.click()
                        await page.wait_for_selector("tbody tr", timeout=wait_timeout)
                        await asyncio.sleep(1.0)
                        continue
                    else:
                        logger.info("No Next button found or it's disabled. Stopping.")
                        break
                except Exception as e:
                    logger.warning("Pagination attempt failed: %s", e)
                    break

        await browser.close()

    return results[:target_count]

# ---------------------------
# Save functions
# ---------------------------
def save_to_csv(records: List[Dict[str,str]], path: str):
    if not records:
        logger.warning("No records to save to CSV.")
        return
    keys = ["rank", "name", "symbol", "price", "change_24h", "market_cap", "volume_24h", "circulating_supply"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=keys)
        writer.writeheader()
        for r in records:
            writer.writerow({k: r.get(k, "") for k in keys})
    logger.info("Saved %d records to CSV: %s", len(records), path)

def save_to_text(records: List[Dict[str,str]], path: str):
    if not records:
        logger.warning("No records to save to text.")
        return
    with open(path, "w", encoding="utf-8") as f:
        for idx, r in enumerate(records, start=1):
            f.write(f"{idx}. Rank: {r.get('rank','')}\n")
            f.write(f"   Name: {r.get('name','')} ({r.get('symbol','')})\n")
            f.write(f"   Price: {r.get('price','')}\n")
            f.write(f"   24h Change: {r.get('change_24h','')}\n")
            f.write(f"   Market Cap: {r.get('market_cap','')}\n")
            f.write(f"   24h Volume: {r.get('volume_24h','')}\n")
            f.write(f"   Circulating Supply: {r.get('circulating_supply','')}\n")
            f.write("\n")
    logger.info("Saved %d records to TXT: %s", len(records), path)

def save_to_excel(records: List[Dict[str,str]], path: str):
    if not records:
        logger.warning("No records to save to Excel.")
        return
    if pd is None:
        raise RuntimeError("pandas is required to save Excel files. Install with: pip install pandas openpyxl")
    df = pd.DataFrame(records)
    cols = ["rank", "name", "symbol", "price", "change_24h", "market_cap", "volume_24h", "circulating_supply"]
    df = df.reindex(columns=cols)
    df.to_excel(path, index=False)
    logger.info("Saved %d records to Excel: %s", len(records), path)

# In-memory registry mapping filename -> absolute path
if not hasattr(app, "file_registry"):
    app.file_registry = {}

# ---------------------------
# Flask routes
# ---------------------------
@app.route("/", methods=["GET"])
def index():
    return (
        "<h1>CoinMarketCap Flask Scraper</h1>"
        "<p>Use <code>/scrape</code> to run the scraper. Example: <a href='/scrape?count=5'>/scrape?count=5</a></p>"
        "<p>Debug: <a href='/debug_registry'>/debug_registry</a></p>"
    ), 200

@app.route("/scrape", methods=["GET"])
def route_scrape():
    # quick dependency checks
    if async_playwright is None:
        return jsonify({"error": "Playwright not installed", "hint": "pip install playwright && python -m playwright install"}), 500
    if pd is None:
        return jsonify({"error": "pandas not installed", "hint": "pip install pandas openpyxl"}), 500

    try:
        count = int(request.args.get("count", 20))
    except Exception:
        count = 20
    headless_arg = request.args.get("headless", "true").lower()
    headless = headless_arg not in ("0", "false", "no")
    try:
        wait_timeout = int(request.args.get("wait_timeout", 15000))
    except Exception:
        wait_timeout = 15000

    logger.info("Scrape request: count=%s headless=%s wait_timeout=%s", count, headless, wait_timeout)

    try:
        # Block until the scraper finishes (tests / local usage)
        records = asyncio.run(scrape_top_n(target_count=count, headless=headless, wait_timeout=wait_timeout))
    except Exception as e:
        logger.exception("Scraper execution failed: %s", e)
        return jsonify({"error": "Scraper execution failed", "detail": str(e)}), 500

    if not records:
        return jsonify({"error": "No records scraped."}), 500

    # Save results into a temp dir and register files
    tmpdir = tempfile.mkdtemp(prefix="cmc_")
    csv_name = f"coinmarketcap_top{count}.csv"
    txt_name = f"coinmarketcap_top{count}.txt"
    xlsx_name = f"coinmarketcap_top{count}.xlsx"
    csv_path = os.path.join(tmpdir, csv_name)
    txt_path = os.path.join(tmpdir, txt_name)
    xlsx_path = os.path.join(tmpdir, xlsx_name)

    try:
        save_to_csv(records, csv_path)
        save_to_text(records, txt_path)
        save_to_excel(records, xlsx_path)
    except Exception as e:
        logger.exception("Saving files failed: %s", e)
        return jsonify({"error": "Saving files failed", "detail": str(e)}), 500

    # register files so /download can serve them
    app.file_registry[csv_name] = csv_path
    app.file_registry[txt_name] = txt_path
    app.file_registry[xlsx_name] = xlsx_path

    # construct download links
    csv_link = url_for("download_file", filename=csv_name, _external=True)
    txt_link = url_for("download_file", filename=txt_name, _external=True)
    xlsx_link = url_for("download_file", filename=xlsx_name, _external=True)

    return jsonify({
        "count_requested": count,
        "collected": len(records),
        "records": records,
        "downloads": {
            "csv": csv_link,
            "txt": txt_link,
            "xlsx": xlsx_link
        },
        "tmp_dir": tmpdir
    }), 200

@app.route("/download/<path:filename>", methods=["GET"])
def download_file(filename):
    path = app.file_registry.get(filename)
    if not path or not os.path.isfile(path):
        logger.warning("Requested file not found: %s", filename)
        abort(404)
    return send_file(path, as_attachment=True)

@app.route("/debug_registry", methods=["GET"])
def debug_registry():
    # For dev only — list registered files and their sizes
    out = {}
    for name, path in app.file_registry.items():
        try:
            out[name] = {"path": path, "size_bytes": os.path.getsize(path)}
        except Exception:
            out[name] = {"path": path, "size_bytes": None}
    return jsonify(out)

# ---------------------------
# Run (dev only)
# ---------------------------
if __name__ == "__main__":
    # NOTE: development only - for production use gunicorn/uvicorn + proper worker strategy
    app.run(host="127.0.0.1", port=5000, debug=False)
