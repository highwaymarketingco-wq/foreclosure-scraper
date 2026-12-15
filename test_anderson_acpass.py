#!/usr/bin/env python3
"""Test Anderson ACPASS login and explore the site structure."""
import asyncio
import os
import sys
from pathlib import Path

# Add parent to path so we can import
sys.path.insert(0, str(Path(__file__).parent / "src"))

import httpx
from bs4 import BeautifulSoup

# Load .env manually
env_file = Path(__file__).parent / ".env"
if env_file.exists():
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ[key.strip()] = value.strip()


async def main():
    """Login and explore ACPASS structure."""
    email = os.environ.get("ACPASS_EMAIL")
    password = os.environ.get("ACPASS_PASSWORD")
    
    if not email or not password:
        print("❌ ACPASS credentials not found in .env")
        return
    
    base = "https://acpass.andersoncountysc.org"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 "
            "(KHTML, like Gecko) Version/17.5 Safari/605.1.15"
        ),
    }
    
    async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=30.0) as client:
        # Login
        print(f"🔐 Logging in as {email}...")
        resp = await client.post(
            f"{base}/loginreg3/login.php",
            data={"email": email, "password": password, "login": "Login"},
        )
        
        print(f"Status: {resp.status_code}")
        print(f"Final URL: {resp.url}")
        
        # Check for login success
        if "login" in str(resp.url).lower() and "welcome" not in resp.text.lower():
            print("❌ Login failed - still on login page")
            # Look for error message
            soup = BeautifulSoup(resp.text, "html.parser")
            for alert in soup.find_all(class_=["alert", "error", "danger"]):
                print(f"Error: {alert.get_text(strip=True)}")
            return
        
        print("✅ Login successful")
        
        # Now explore the welcome/main page
        resp = await client.get(f"{base}/welcome.htm")
        soup = BeautifulSoup(resp.text, "html.parser")
        
        print("\n📋 Available links:")
        for link in soup.find_all("a", href=True):
            href = link["href"]
            text = link.get_text(strip=True)
            if text and len(text) < 100:  # Skip empty or very long links
                print(f"  - {text}: {href}")
        
        # Look specifically for delinquent tax links
        print("\n🔍 Searching for delinquent tax links...")
        delinquent_links = []
        for link in soup.find_all("a", href=True):
            href = link["href"]
            text = link.get_text(strip=True).lower()
            
            if any(keyword in text or keyword in href.lower() 
                   for keyword in ["delinquent", "tax", "unpaid", "default"]):
                delinquent_links.append((text, href))
                print(f"  ✓ Found: {text} → {href}")
        
        # Try to fetch the first delinquent link
        if delinquent_links:
            print(f"\n📄 Fetching first delinquent link...")
            text, href = delinquent_links[0]
            
            # Normalize URL
            if href.startswith("/"):
                url = f"{base}{href}"
            elif href.startswith("http"):
                url = href
            else:
                url = f"{base}/{href}"
            
            resp = await client.get(url)
            print(f"Status: {resp.status_code}, Length: {len(resp.text)} bytes")
            
            # Look for tables
            soup = BeautifulSoup(resp.text, "html.parser")
            tables = soup.find_all("table")
            print(f"Found {len(tables)} tables")
            
            if tables:
                table = tables[0]
                rows = table.find_all("tr")
                print(f"First table has {len(rows)} rows")
                
                if rows:
                    # Print first row (headers)
                    first_row = rows[0]
                    headers = [cell.get_text(strip=True) for cell in first_row.find_all(["th", "td"])]
                    print(f"Headers: {headers}")
                    
                    # Print a sample data row
                    if len(rows) > 1:
                        sample_row = rows[1]
                        cells = [cell.get_text(strip=True) for cell in sample_row.find_all("td")]
                        print(f"Sample row: {cells}")
        else:
            print("❌ No delinquent links found")


if __name__ == "__main__":
    asyncio.run(main())
