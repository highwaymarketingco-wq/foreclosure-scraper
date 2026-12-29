"""Mitchell County NC delinquent (UNPAID) tax bills via webtaxpay.com.

Same BT/webtaxpay platform and Cloudflare Turnstile as Columbus County; reuses the
human-like bezier-mouse Turnstile pass and the bill parser/aggregator from
nc_columbus_tax. Slug: counties_nc.nc_mitchell_tax. ListingType: TAX_LIEN.
"""
from __future__ import annotations

from . import nc_columbus_tax as _col


class NCMitchellTax(_col.NCColumbusTax):
    slug = "counties_nc.nc_mitchell_tax"
    name = "Mitchell County NC Delinquent Tax"
    expected_min_count = 100
    ENTRY_URL = "https://secure.webtaxpay.com/?county=mitchell&state=NC"
    SEARCH_TERMS = ["BUCHANAN", "HUGHES", "PEARSON", "SILVER", "WISEMAN", "BURLESON",
                    "LEDFORD", "YOUNG", "SMITH", "BAILEY"]
    COUNTY = "Mitchell"
    RAW_KEY = "nc_mitchell_tax"
