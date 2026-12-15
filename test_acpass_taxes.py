#!/usr/bin/env python3
"""Test Anderson ACPASS - explore taxes.htm in detail."""
import asyncio
import os
import sys
from pathlib import Path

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
    """Login and explore taxes.htm structure."""
    email = os.environ.get("ACPASS_EMAIL")
    password = os.environ.get("ACPASS_PASSWORD")
    
    base = "https://acpass.andersoncountysc.org"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 "
            "(KHTML, like Gecko) Version/17.5 Safari/605.1.15"
        ),
    }
    
    async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=30.0) as client:
        # Login
        print(f"🔐 Logging in...")
        await client.post(
            f"{base}/loginreg3/login.php",
            data={"email": email, "password": password, "login": "Login"},
        )
        
        # Fetch taxes.htm
        print("\n📄 Fetching taxes.htm...")
        resp = await client.get(f"{base}/taxes.htm")
        soup = BeautifulSoup(resp.text, "html.parser")
        
        # Save to file for inspection
        with open("/tmp/acpass_taxes.html", "w") as f:
            f.write(resp.text)
        print("Saved to /tmp/acpass_taxes.html")
        
        # Look for forms, links, and navigation
        print("\n📋 Forms on page:")
        for form in soup.find_all("form"):
            action = form.get("action", "")
            method = form.get("method", "")
            print(f"  - {method.upper()} {action}")
            
            # List inputs
            for inp in form.find_all(["input", "select", "textarea"]):
                name = inp.get("name", "")
                type_ = inp.get("type", inp.name)
                print(f"    • {type_}: {name}")
        
        print("\n🔗 Links with 'tax', 'delinquent', 'search', 'list' in text or href:")
        for link in soup.find_all("a", href=True):
            href = link["href"]
            text = link.get_text(strip=True).lower()
            
            if any(kw in text or kw in href.lower() 
                   for kw in ["tax", "delinquent", "search", "list", "query", "report"]):
                print(f"  - {text[:60]}: {href}")
        
        # Look for tables with actual data
        print("\n📊 Tables analysis:")
        tables = soup.find_all("table")
        for i, table in enumerate(tables):
            rows = table.find_all("tr")
            if len(rows) > 1:
                print(f"\nTable {i+1}: {len(rows)} rows")
                
                # Check first few rows for content
                for j, row in enumerate(rows[:3]):
                    cells = row.find_all(["td", "th"])
                    cell_texts = [c.get_text(strip=True) for c in cells]
                    non_empty = [t for t in cell_texts if t]
                    if non_empty:
                        print(f"  Row {j+1}: {non_empty[:5]}")


if __name__ == "__main__":
    asyncio.run(main())
