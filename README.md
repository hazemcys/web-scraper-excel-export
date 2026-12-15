# Web Scraper to Excel and CSV (Python + Playwright)

A Python scraper for **JavaScript-driven websites** that exports clean, ready-to-use **Excel and CSV** files.
It handles the page types that break simple `requests` + BeautifulSoup scrapers: "Load more" buttons,
infinite scroll, AJAX pagination where the URL never changes, and product detail pages.

![Demo: the scraper working through each page type](docs/demo.gif)

> **Need data from a website?** I take custom web scraping and Excel/CSV data cleaning work on Fiverr.

## What it does

The scraper runs against the public practice shop at [webscraper.io/test-sites](https://webscraper.io/test-sites),
which is built to test exactly these hard cases. It needs no login and collects no personal data.

| Case | What the page does | How the scraper handles it |
|---|---|---|
| `load_more` | Shows 6 products and a **"More"** button | Clicks the button until it disappears, waiting each time for new products to render |
| `infinite_scroll` | Loads more products **as you scroll** | Scrolls until several scrolls in a row load nothing new |
| `ajax` | **AJAX pagination**: page 1, 2, 3 … but the **URL never changes** | Clicks "Next" and waits for the product grid itself to change, until "Next" is disabled |
| `details` | Listing pages link to **product detail pages** | Collects every product link, opens each page and reads the full details, including the price of every configuration option |

![The four page types](docs/cases.png)

## Features

- **Dynamic pages**: "Load more" buttons, infinite scroll, AJAX pagination and detail pages
- **Excel export**: one styled workbook (bold header, filters, frozen header row, `$` price format) with one sheet per case and a **Summary** sheet
- **CSV export**: one CSV per case, UTF-8
- **Clean data**: prices as numbers, ratings and review counts as integers, whitespace trimmed, duplicates removed
- **Checked results**: row counts are compared with the site's own "N items" label, and the log warns on a mismatch
- **Robust**: timeouts are retried, a failed product page is logged and skipped, a failed case does not stop the others
- **Polite**: random 0.4–1.2 s pause between actions; analytics and tracking requests are blocked
- **Configurable**: every URL, CSS selector and delay lives in `config.toml`, not in the code
- **Demo videos**: `--record` runs a visible browser and saves a `.webm` video per case

## Sample output

Full sample results are in [`output/`](output/): the Excel workbook
[`ecommerce_products.xlsx`](output/ecommerce_products.xlsx) and one CSV per case.

![Excel output: product details sheet](docs/excel_products.png)

The Summary sheet shows rows per case, the site's own item count, duplicates removed, run time and status:

![Excel output: summary sheet](docs/excel_summary.png)

A few rows from `output/details.csv`:

| title | price | review_count | rating | category | option_name | price_by_option |
|---|---|---|---|---|---|---|
| Packard 255 G2 | 416.99 | 2 | 2 | computers/laptops | HDD | 128: $416.99; 256: $436.99; 512: $456.99 |
| Aspire E1-510 | 306.99 | 2 | 3 | computers/laptops | HDD | 128: $306.99; 256: $326.99; 512: $346.99 |

### Results from a full run

| Case | Rows | Site's item count | Duplicates removed | Run time |
|---|---|---|---|---|
| load_more | 147 | 147 | 0 | 27 s |
| infinite_scroll | 147 | 147 | 0 | 70 s |
| ajax | 147 | 147 | 0 | 27 s |
| details | 147 | 147 | 0 | 307 s |

Each case covers 117 laptops, 21 tablets and 9 phones: 588 rows in total.

### Fields

All cases: `title`, `price`, `description`, `review_count`, `rating`, `product_url`, `category`

The `details` case adds the fields shown on each product page: `currency`, `image_url`, `color_options`,
`option_name` (e.g. HDD), `options_available`, `options_unavailable` and `price_by_option`
(the scraper clicks each option and records its price).

## How to run

Requires **Python 3.11 or newer**.

```bash
git clone https://github.com/hazemcys/web-scraper-excel-export.git
cd web-scraper-excel-export
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
```

Then run one case or all of them:

```bash
python scrape.py --case all              # all four cases
python scrape.py --case load_more
python scrape.py --case infinite_scroll
python scrape.py --case ajax
python scrape.py --case details
python scrape.py --case ajax --record    # visible browser + video of the run
```

Every run writes to `output/`: `ecommerce_products.xlsx` and one CSV per case. The Excel file holds the cases
from the latest run, so use `--case all` for the complete workbook.

A `--record` run is a short demo: it scrapes one category per case and opens 5 product pages for `details`
(set in `[record]` in `config.toml`). Its files get a `_demo` suffix so they never overwrite a full run, and the
videos go to `output/videos/`. On a Linux server with no screen, run it inside a virtual display:

```bash
xvfb-run -a -s "-screen 0 1366x900x24" python scrape.py --case all --record
```

Sample log:

```
18:45:41 INFO    [load_more] computers/laptops: click 19 -> 117 products
18:45:41 INFO    [load_more] computers/laptops: 117 products, matches the site's 117 items
18:47:19 INFO    [ajax] computers/laptops: page 20, 3 products, url=https://webscraper.io/test-sites/e-commerce/ajax/computers/laptops
18:52:32 INFO    [details] 147/147 product pages done
18:52:33 INFO      TOTAL            rows=588   time=432.4s
```

## Configuration

Everything site-specific is in [`config.toml`](config.toml):

- `base_url`, `categories` and each case's `start_path`
- every CSS selector (product card, price, "More" button, "Next" button, detail-page fields)
- delays: the random pause between actions, how long to wait for new items, how many empty scrolls end infinite scrolling
- retry count and back-off, timeouts, blocked third-party hosts, video size

To point the scraper at a similar shop, change the URLs and selectors there.

### A note on ratings

On the three dynamic listing pages (*Load more*, *Scroll*, *AJAX*), the practice site shows 5 stars on every
product card, and its review counts differ from the product pages. The scraper records what each page shows.
Titles and prices match the product pages exactly. For true ratings and review counts, use the `details` case,
which reads them from each product page.

## Project layout

```
scrape.py          the scraper (single entry point)
config.toml        URLs, selectors, delays, retry and recording settings
requirements.txt   Python dependencies
output/            sample Excel and CSV results from a full run
docs/              screenshots and demo GIF for this README
```

## Use responsibly

Scrape only data you are allowed to collect, respect each site's terms and robots.txt, and keep request rates low.
This project uses a practice site made for scraping tests.

## License

[MIT](LICENSE)
