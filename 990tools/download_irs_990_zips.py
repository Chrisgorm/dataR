import argparse
import datetime
import os
import sys
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from download_utils import download_zip

IRS_DOWNLOADS_PAGE = "https://www.irs.gov/charities-non-profits/form-990-series-downloads"


def find_zip_links(start_year, end_year):
    response = requests.get(IRS_DOWNLOADS_PAGE, timeout=60)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, 'html.parser')
    links = {}
    for year in range(start_year, end_year + 1):
        links[year] = [a['href'] for a in soup.find_all('a', href=True)
                       if str(year) in a['href'] and a['href'].endswith('.zip') and 'TEOS_XML' in a['href']]
    return links


def download_990_zips(start_year, end_year, dest_folder):
    """Returns the number of files that could not be downloaded."""
    dest = Path(dest_folder)
    dest.mkdir(parents=True, exist_ok=True)
    failed = 0
    for year, zip_links in find_zip_links(start_year, end_year).items():
        if not zip_links:
            print(f"No ZIP files found for {year}")
            continue
        for link in zip_links:
            full_url = f"https://www.irs.gov{link}" if link.startswith('/') else link
            if not download_zip(full_url, dest / full_url.split('/')[-1]):
                print(f"FAILED: {full_url}", file=sys.stderr)
                failed += 1
    return failed


def valid_year(year):
    latest = datetime.date.today().year
    try:
        year = int(year)
    except ValueError:
        raise argparse.ArgumentTypeError("Year must be an integer.")
    if 2015 <= year <= latest:
        return year
    raise argparse.ArgumentTypeError(f"Year must be between 2015 and {latest}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Download IRS 990 ZIP files.")
    parser.add_argument("start_year", type=valid_year, help="Start year (e.g., 2022)")
    parser.add_argument("end_year", type=valid_year, help="End year (e.g., 2024)")
    parser.add_argument("--dest", type=str, default="irs_zips", help="Destination folder (default: irs_zips)")

    args = parser.parse_args()
    if args.start_year > args.end_year:
        parser.error("Start year must be less than or equal to end year.")

    failed = download_990_zips(args.start_year, args.end_year, args.dest)
    if failed:
        sys.exit(f"{failed} file(s) failed to download. Run again to retry them.")
