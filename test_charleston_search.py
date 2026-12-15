#!/usr/bin/env python3
"""
Test Charleston County SC ROD search form
"""
import requests
from datetime import datetime, timedelta

# Test simple search submission
url = "https://www.charlestoncounty.gov/departments/rod/ds-DMNameandDateSearch.php"

# Calculate date range (last 90 days)
end_date = datetime.now()
start_date = end_date - timedelta(days=90)

# Form data based on the HTML analysis
form_data = {
    "test": "1",
    "recordtype": "DM4",  # All Types
    "type": "DM10",  # Both (Individual and Firms)
    "lastname": "",  # Empty for broader search
    "firstname": "",
    "rmcfrom": start_date.strftime("%Y-%m-%d"),
    "rmcto": end_date.strftime("%Y-%m-%d"),
    "agreelegal": "agreelegal",  # Required disclaimer checkbox
}

print(f"Testing Charleston County ROD search")
print(f"Date range: {form_data['rmcfrom']} to {form_data['rmcto']}")
print(f"Submitting to: {url}")

headers = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Content-Type": "application/x-www-form-urlencoded",
    "X-Requested-With": "XMLHttpRequest",  # AJAX request
    "Referer": "https://www.charlestoncounty.gov/departments/rod/ds-DMNameandDateSearch.php",
}

response = requests.post(url, data=form_data, headers=headers, timeout=30)

print(f"\nResponse status: {response.status_code}")
print(f"Response length: {len(response.text)} bytes")
print(f"\nFirst 2000 chars of response:")
print(response.text[:2000])

# Check for reCAPTCHA indicators
if "recaptcha" in response.text.lower():
    print("\n⚠️  reCAPTCHA detected in response!")
elif "docviewer" in response.text.lower():
    print("\n📄 docviewer link found in response")
elif "<table" in response.text.lower() or "<tr" in response.text.lower():
    print("\n✓ Table structure found - likely results returned")
else:
    print("\n? Unknown response format")

# Save response for analysis
with open("/tmp/charleston_search_response.html", "w") as f:
    f.write(response.text)
print(f"\nFull response saved to /tmp/charleston_search_response.html")
