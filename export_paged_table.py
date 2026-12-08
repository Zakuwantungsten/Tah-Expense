"""Log in by hand, then export every page of a filtered HTML table to Excel.

Edit the settings below, then run:

    pip install playwright pandas openpyxl
    playwright install chromium
    python export_paged_table.py

A browser window opens. Log in yourself and open the report. Come back to
the terminal and press Enter. The script applies FILTERS, reads the table,
clicks Next, and repeats until the last page.
"""

from __future__ import annotations

import sys

import pandas as pd
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

# Page that shows the table after you are logged in.
REPORT_URL = "https://example.com/report"

# One entry per filter. "select" is for <select> dropdowns; leave it off
# for text boxes and date boxes. Date boxes want YYYY-MM-DD.
FILTERS = [
    # {"selector": "#fromDate", "value": "2026-01-01"},
    # {"selector": "#toDate", "value": "2026-12-01"},
    # {"selector": "select[name='status']", "value": "Approved", "kind": "select"},
]

# Button that applies the filters. The first visible match is clicked.
APPLY_SELECTOR = "button:has-text('Search'), button:has-text('Apply'), button:has-text('Filter')"

TABLE_SELECTOR = "table"
NEXT_SELECTOR = (
    "a:has-text('Next'), button:has-text('Next'), "
    "[aria-label='Next'], .pagination .next a"
)

OUTPUT_PATH = "table.xlsx"
MAX_PAGES = 500


def apply_filters(page) -> None:
    if not FILTERS:
        print("No filters configured. Reading the table that is already on screen.")
        return

    for item in FILTERS:
        selector = item["selector"]
        value = item["value"]
        field = page.locator(selector).first
        field.wait_for(state="visible")
        kind = item.get("kind")
        if kind is None:
            kind = field.evaluate("el => el.tagName.toLowerCase()")
        if kind == "select":
            field.select_option(label=value)
        else:
            field.fill(str(value))
        print(f"Set {selector} = {value}")

    apply = page.locator(APPLY_SELECTOR)
    if apply.count() == 0:
        raise SystemExit(
            "Filters were filled in, but no Apply/Search button matched APPLY_SELECTOR."
        )
    apply.first.click()
    page.wait_for_load_state("networkidle")


def table_body_text(page) -> str:
    table = page.locator(TABLE_SELECTOR).first
    body = table.locator("tbody")
    if body.count() > 0:
        return body.first.inner_text()
    return table.inner_text()


def next_button(page):
    locator = page.locator(NEXT_SELECTOR)
    for i in range(locator.count()):
        button = locator.nth(i)
        if not button.is_visible():
            continue
        if button.get_attribute("aria-disabled") == "true":
            continue
        if button.get_attribute("disabled") is not None:
            continue
        classes = (button.get_attribute("class") or "").lower()
        parent_classes = button.evaluate(
            "el => ((el.parentElement && el.parentElement.className) || '').toString().toLowerCase()"
        )
        if "disabled" in classes or "disabled" in parent_classes:
            continue
        return button
    return None


def read_page(page) -> tuple[list[str], list[list[str]]]:
    table = page.locator(TABLE_SELECTOR).first
    headers = [cell.strip() for cell in table.locator("thead th").all_inner_texts()]
    headers = [cell for cell in headers if cell]

    rows_locator = table.locator("tbody tr")
    if rows_locator.count() == 0:
        rows_locator = table.locator("tr")

    rows: list[list[str]] = []
    for i in range(rows_locator.count()):
        cells = [
            cell.strip()
            for cell in rows_locator.nth(i).locator("th, td").all_inner_texts()
        ]
        if not any(cells):
            continue
        # Skip a header row when the table has no <thead>.
        if headers and cells == headers:
            continue
        rows.append(cells)
    return headers, rows


def scrape(page) -> tuple[list[str], list[list[str]]]:
    page.wait_for_selector(TABLE_SELECTOR)
    headers: list[str] = []
    all_rows: list[list[str]] = []
    seen_pages: set[str] = set()

    for page_no in range(1, MAX_PAGES + 1):
        signature = table_body_text(page)
        if signature in seen_pages:
            print("This page repeated the previous one. Stopping.")
            break
        seen_pages.add(signature)

        page_headers, rows = read_page(page)
        if page_headers and not headers:
            headers = page_headers
        all_rows.extend(rows)
        print(f"Page {page_no}: {len(rows)} rows (total {len(all_rows)})")

        button = next_button(page)
        if button is None:
            print("No Next button left. Finished.")
            break

        before = signature
        button.scroll_into_view_if_needed()
        button.click()
        try:
            page.wait_for_function(
                """prev => {
                    const table = document.querySelector('table');
                    if (!table) return false;
                    const body = table.querySelector('tbody');
                    const text = (body || table).innerText;
                    return text !== prev;
                }""",
                arg=before,
                timeout=15000,
            )
        except PlaywrightTimeout:
            print("The table did not change after Next. Stopping.")
            break

    return headers, all_rows


def write_excel(headers: list[str], rows: list[list[str]]) -> None:
    width = len(headers)
    if width == 0 and rows:
        width = max(len(row) for row in rows)
    if width == 0:
        raise SystemExit("The table was empty, so no file was written.")

    normalized = [(row + [""] * width)[:width] for row in rows]
    columns = headers if len(headers) == width else [f"Column {i + 1}" for i in range(width)]
    pd.DataFrame(normalized, columns=columns).to_excel(OUTPUT_PATH, index=False)
    print(f"Wrote {len(normalized)} rows to {OUTPUT_PATH}")


def main() -> None:
    if "example.com" in REPORT_URL:
        raise SystemExit("Edit REPORT_URL at the top of export_paged_table.py first.")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        page = browser.new_page()
        page.goto(REPORT_URL)
        print("Log in in the browser and open the report page.")
        print("Then come back here and press Enter.")
        try:
            input()
        except EOFError:
            browser.close()
            raise SystemExit("Run this from a terminal so you can press Enter after login.")

        apply_filters(page)
        headers, rows = scrape(page)
        browser.close()

    write_excel(headers, rows)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Stopped.")
