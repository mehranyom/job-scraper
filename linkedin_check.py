"""Diagnose LinkedIn blocks: same search through the proxy with three different clients.

Usage: python linkedin_check.py
"""
import time
from pathlib import Path

import requests
from curl_cffi import requests as cffi

proxy = Path(__file__).with_name("proxies.txt").read_text().split()[0]
proxies = {"http": proxy, "https": proxy}
url = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
params = {"keywords": '"data analyst" OR "business analyst"', "location": "Milan, Italy",
          "start": 0, "f_TPR": "r86400"}
headers = {
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "accept-language": "en-US,en;q=0.9",
    "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
}

tests = {
    "python requests (what jobspy uses)": lambda: requests.get(
        url, params=params, headers=headers, proxies=proxies, timeout=20),
    "python requests, no extra headers": lambda: requests.get(
        url, params=params, proxies=proxies, timeout=20),
    "curl_cffi pretending to be Chrome": lambda: cffi.get(
        url, params=params, proxies=proxies, impersonate="chrome", timeout=20),
}
for name, call in tests.items():
    codes = []
    for _ in range(3):
        try:
            r = call()
            codes.append(f"{r.status_code} ({r.text.count('base-search-card')} jobs)")
        except Exception as exc:
            codes.append(f"error: {type(exc).__name__}")
        time.sleep(2)
    print(f"{name}: {', '.join(codes)}")
