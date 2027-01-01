from foreclosure_scraper.call_ready import phone_fact


def _row(matched_on):
    return {"raw": {"owner_phone": {"phone": "(919) 555-0100", "source": "ncsbe_voter",
                                    "match": "name+address", "matched_on": matched_on}}}


def test_mailing_address_match_needs_identity_confirmed():
    assert phone_fact(_row("mailing"))["link"] == "name_match_only"


def test_property_address_match_is_tied():
    assert phone_fact(_row("property"))["link"] == "tied"
