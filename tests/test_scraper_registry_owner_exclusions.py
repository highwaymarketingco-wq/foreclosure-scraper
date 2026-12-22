"""discover() must never return a class from an owner-excluded module (2026-12-22:
HUD permanently excluded -- docs/DPA_LEAD_RULES.md section 0.4)."""
from foreclosure_scraper.scrapers import _registry


def test_owner_excluded_modules_are_the_three_hud_scrapers():
    assert _registry.OWNER_EXCLUDED_MODULES == {
        "foreclosure_scraper.scrapers.national.hud_homestore",
        "foreclosure_scraper.scrapers.national.hud_reac_inspection",
        "foreclosure_scraper.scrapers.national.hud_section8_contracts",
    }


def test_module_names_skips_owner_excluded_modules():
    names = set(_registry._module_names("foreclosure_scraper.scrapers.national"))
    assert names & _registry.OWNER_EXCLUDED_MODULES == set()
    # sanity: the package is non-empty and other national scrapers still show up
    assert "foreclosure_scraper.scrapers.national.homepath_json" in names


def test_discover_never_returns_a_hud_scraper_class():
    found = _registry.discover()
    excluded_module_names = {cls.__module__ for cls in found} & _registry.OWNER_EXCLUDED_MODULES
    assert excluded_module_names == set()


def test_all_scrapers_never_instantiates_a_hud_scraper():
    instances = _registry.all_scrapers()
    assert not any(type(inst).__module__ in _registry.OWNER_EXCLUDED_MODULES for inst in instances)


def test_excluded_module_logs_once_not_per_call():
    _registry._logged_exclusions.clear()
    list(_registry._module_names("foreclosure_scraper.scrapers.national"))
    first_pass = set(_registry._logged_exclusions)
    assert first_pass == _registry.OWNER_EXCLUDED_MODULES
    list(_registry._module_names("foreclosure_scraper.scrapers.national"))
    assert _registry._logged_exclusions == first_pass  # unchanged, no duplicate growth
