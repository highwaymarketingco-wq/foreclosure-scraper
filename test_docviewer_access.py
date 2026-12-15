#!/usr/bin/env python3
"""
Test Charleston County docviewer access to check for reCAPTCHA
"""
import requests

# URL from the actual search response
docviewer_url = "https://docviewer.charlestoncounty.gov/ROD/Index?postData=7BQa0btstnHdh16zsgXytsAwdvJiLB4HXXXBBBXXXufnqMugUNEq9ipQ9qTC1qltiRW7iINIuOVaftGxCRTRxKjjDVomDTadjsvsMuSPQeI26abzALhWMKdNEMfr64Ky7dXXXBBBXXXvzm6OjPq0XXXBBBXXXcbLTPU8baj1p4FuAmplLUcPt8TtoWybUyL9vMzl4Yh6mIuYparNaMQPTAnCE4xBN3GFz3l4QFpuremmdPnltA9Lv09RK3kfmypsE6LdT2I5BkOcQXXXHHHXXXXhiHqYi5ilqs1oxA9MCcITjEE3cYXPeXhAWm6t6aZ0XXXHHHXXXeW0D0uXXXBBBXXXT1HBYAvBe8UzgD91vtK2XXXBBBXXXy1PjXXXBBBXXX3Ukkmqk81SfiZ7SkxUAdypXXXHHHXXXP1rUh8sLilfryUQOzBBrmyBzgkSOfXJcD3XT3IsMQfDRmABBoLYPMNOwDcxCH07N9ZXXXBBBXXX1augLXC3SBsFHhaCvmzdTvHgXWGXXXBBBXXXk2z5B0dw6FoqhPYXXXHHHXXXrEAsJi7dIDfzUTXXXHHHXXXID3XXXHHHXXX4J8m8HQWg8w3P6AmMHnqCdD7iyE3OtXXXHHHXXXSEiUvaOf6dXXXBBBXXXYZiTOJ6hIOvRXXXBBBXXXdFGEGubIHOCRI5yiFpdXXXHHHXXXkZ0B3WOXXXBBBXXXFPygc1XvAWC4Xgt0HszVqAk1XiL1MM4RqNXoenWXXXHHHXXXmirflFC4hB6F0FggXXXHHHXXX81bHcOrEoH3Gnt4DXANXXXBBBXXXjWuMiFLJt6tHS5qfpoq35RQuIQehdBYIPvNWx3DqxKB9xp7eA1wDf41rjItcrXXXHHHXXXbYAzPYKwm7XXXHHHXXXPQ2E2DbVcBgZitRcgpLQn0fWt8pu7qVtqbmuqlXcOrEoH3Gnt4DXANXXXBBBXXXjWuMi7gT32Y9koGHniARhCgRYtYS8PDw6rQsRFkmAY5E7NZYKNkmh2sdknijG9FADRlfXXXBBBXXXzovvp7LpB4t0XXXBBBXXXL4lVNWAz4h7DSAFUImIXXXBBBXXXXXXBBBXXXVqrpna1F4PhTm8Lkh4IL5PGLkl2gIXolGhEef2XXXBBBXXX1IXXXGGGXXX"

print(f"Testing docviewer access")
print(f"URL: {docviewer_url[:100]}...")

headers = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Referer": "https://www.charlestoncounty.gov/departments/rod/ds-DMNameandDateSearch.php",
}

try:
    response = requests.get(docviewer_url, headers=headers, timeout=30, allow_redirects=True)
    
    print(f"\nResponse status: {response.status_code}")
    print(f"Response URL: {response.url}")
    print(f"Response length: {len(response.text)} bytes")
    
    # Check for reCAPTCHA indicators
    has_recaptcha_v3 = False
    has_recaptcha_v2 = False
    has_login_form = False
    
    if "recaptcha" in response.text.lower():
        print("\n⚠️  reCAPTCHA detected in response!")
        
        # Check which version
        if "enterprise" in response.text.lower():
            print("   Type: reCAPTCHA Enterprise")
            has_recaptcha_v3 = True
        if "g-recaptcha" in response.text:
            has_recaptcha_v2 = True
            print("   Type: reCAPTCHA v2 (checkbox/invisible)")
        if "grecaptcha.enterprise" in response.text:
            has_recaptcha_v3 = True
            print("   Type: reCAPTCHA Enterprise v3")
        
        # Extract site key
        import re
        site_key_match = re.search(r'["\']?sitekey["\']?\s*[:=]\s*["\']([^"\']+)["\']', response.text, re.IGNORECASE)
        if site_key_match:
            print(f"   Site key: {site_key_match.group(1)}")
    
    if "login" in response.text.lower() and "password" in response.text.lower():
        has_login_form = True
        print("\n🔐 Login form detected")
    
    if "<table" in response.text.lower() or "results" in response.text.lower():
        print("\n📊 Results/data structure found")
    
    # Save response
    with open("/tmp/docviewer_response.html", "w") as f:
        f.write(response.text)
    print(f"\nFull response saved to /tmp/docviewer_response.html")
    
    print(f"\nFirst 1500 chars:")
    print(response.text[:1500])
    
except Exception as e:
    print(f"\n❌ Error: {e}")
