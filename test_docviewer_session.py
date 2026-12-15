#!/usr/bin/env python3
"""
Test Charleston County docviewer with session continuity
"""
import requests
from datetime import datetime, timedelta

# Create a session to maintain cookies
session = requests.Session()
session.headers.update({
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
})

# Step 1: Load the search page first to get cookies
print("Step 1: Loading search page to get session cookies...")
search_page_url = "https://www.charlestoncounty.gov/departments/rod/ds-DMNameandDateSearch.php"
search_page = session.get(search_page_url, timeout=30)
print(f"  Status: {search_page.status_code}")
print(f"  Cookies: {len(session.cookies)} cookies set")

# Step 2: Submit search form
print("\nStep 2: Submitting search form...")
end_date = datetime.now()
start_date = end_date - timedelta(days=90)

form_data = {
    "test": "1",
    "recordtype": "DM4",
    "type": "DM10",
    "lastname": "",
    "firstname": "",
    "rmcfrom": start_date.strftime("%Y-%m-%d"),
    "rmcto": end_date.strftime("%Y-%m-%d"),
    "agreelegal": "agreelegal",
}

session.headers.update({
    "X-Requested-With": "XMLHttpRequest",
    "Referer": search_page_url,
})

search_response = session.post(search_page_url, data=form_data, timeout=30)
print(f"  Status: {search_response.status_code}")
print(f"  Response length: {len(search_response.text)} bytes")

# Extract docviewer URL
import re
docviewer_match = re.search(r"window\.open\('([^']+)'", search_response.text)
if not docviewer_match:
    print("  ❌ No docviewer URL found in response")
    print(f"  Response: {search_response.text[:500]}")
    exit(1)

docviewer_url = docviewer_match.group(1)
print(f"  ✓ Found docviewer URL: {docviewer_url[:100]}...")

# Step 3: Access docviewer with same session
print("\nStep 3: Accessing docviewer with session...")
try:
    # Use longer timeout for docviewer
    docviewer_response = session.get(docviewer_url, timeout=60)
    
    print(f"  Status: {docviewer_response.status_code}")
    print(f"  Final URL: {docviewer_response.url}")
    print(f"  Response length: {len(docviewer_response.text)} bytes")
    
    # Analyze response
    response_lower = docviewer_response.text.lower()
    
    if "recaptcha" in response_lower:
        print("\n⚠️  reCAPTCHA detected!")
        if "enterprise" in response_lower:
            print("   - reCAPTCHA Enterprise")
        if "grecaptcha.enterprise" in response_lower:
            print("   - Using grecaptcha.enterprise.* API")
        
        # Find site key
        site_key_match = re.search(r'["\']?sitekey["\']?\s*[:=]\s*["\']([^"\']+)["\']', docviewer_response.text, re.IGNORECASE)
        if site_key_match:
            print(f"   - Site key: {site_key_match.group(1)}")
    
    if "login" in response_lower and "password" in response_lower:
        print("\n🔐 Login form detected")
    
    if "<table" in response_lower or "records" in response_lower:
        print("\n📊 Data table/records found")
    
    # Save response
    with open("/tmp/docviewer_full.html", "w") as f:
        f.write(docviewer_response.text)
    print(f"\nFull response saved to /tmp/docviewer_full.html ({len(docviewer_response.text)} bytes)")
    
    print(f"\nFirst 2000 chars:")
    print(docviewer_response.text[:2000])
    
except requests.exceptions.Timeout:
    print(f"  ❌ Timeout after 60 seconds")
except Exception as e:
    print(f"  ❌ Error: {e}")
