"""Turning each city's police records into one format."""
import json
from datetime import datetime, timedelta

import pytest

import city_crimes as CC
from cities import OAKLAND, SAN_FRANCISCO
from report_classifier import CRIME_CATEGORIES
from routing import SEVERITY, crimes_from_records
from sj_addresses import AddressBook, street_key

NOW = datetime(2026, 12, 15, 12, 0)


def sf_row(**changes):
    return {
        "row_id": "1", "incident_id": "100", "incident_datetime": "2026-12-10T21:30:00.000",
        "report_type_description": "Initial", "incident_category": "Robbery",
        "incident_subcategory": "Robbery - Street", "incident_description": "Robbery, Street",
        "resolution": "Open or Active", "latitude": "37.7650", "longitude": "-122.4205", **changes,
    }


def test_every_mapped_type_is_one_the_scoring_knows():
    for kind in {*(k for _, k in CC.OAKLAND_OTHER), *CC.OAKLAND_RENAMED.values(), *CC.SF_SUBCATEGORIES.values(), *CC.SJ_CALL_TYPES.values()}:
        assert kind in SEVERITY, kind
        assert kind in CRIME_CATEGORIES, kind


def test_a_san_francisco_report_reads_like_an_oakland_one():
    crimes = CC.sf_crimes([sf_row()])
    assert crimes == [{"CRIMETYPE": "ROBBERY", "DATETIME": "12/10/2026 09:30:00 PM",
                       "Location": "POINT (-122.420500 37.765000)"}]
    lons, lats, types, times = crimes_from_records(crimes, [])
    assert (lons, lats, types) == ([-122.4205], [37.765], ["ROBBERY"])
    assert times == [datetime(2026, 12, 10, 21, 30)]


def test_an_incident_counts_once_as_its_most_serious_offence():
    crimes = CC.sf_crimes([
        sf_row(row_id="1", incident_category="Malicious Mischief", incident_subcategory="Vandalism"),
        sf_row(row_id="2"),
        sf_row(row_id="3", incident_category="Drug Offense", incident_subcategory="Drug Violation"),
    ])
    assert [c["CRIMETYPE"] for c in crimes] == ["ROBBERY"]


@pytest.mark.parametrize("changes", [
    {"report_type_description": "Initial Supplement"},
    {"resolution": "Unfounded"},
    {"latitude": None},
    {"latitude": "37.8044", "longitude": "-122.2711"},  # Oakland
    {"incident_category": "Lost Property", "incident_subcategory": "Lost Property"},
    {"incident_category": "Warrant", "incident_subcategory": "Warrant"},
    {"incident_datetime": "soon"},
])
def test_rows_that_are_not_a_crime_in_the_city_are_left_out(changes):
    assert CC.sf_crimes([sf_row(**changes)]) == []


@pytest.mark.parametrize("category, subcategory, words, kind", [
    ("Assault", "Simple Assault", "Battery, Sexual", "OTHER SEX OFFENSES"),
    ("Assault", "Simple Assault", "Battery, former Spouse or Dating Relationship", "DOMESTIC VIOLENCE"),
    ("Assault", "Aggravated Assault", "Assault, Aggravated, W/ Knife", "FELONY ASSAULT"),
    ("Weapons Offense", "Weapons Offense", "Weapon, Deadly, Imitation or Laser Scope, Exhibiting", "BRANDISHING"),
    ("Larceny Theft", "Larceny Theft - Shoplifting", "Theft, Shoplifting, >$950", "GRAND THEFT"),
    ("Larceny Theft", "Larceny Theft - Shoplifting", "Theft, Shoplifting, $50-$200", "PETTY THEFT"),
    ("Malicious Mischief", "Other", "Malicious Mischief", "VANDALISM"),
])
def test_san_francisco_types(category, subcategory, words, kind):
    assert CC.sf_type({"incident_category": category, "incident_subcategory": subcategory, "incident_description": words}) == kind


def segment(name, start, end, west, east, lat=37.34, in_city=True):
    return {"name": name, "ranges": [(start, end)], "line": [(west, lat), (east, lat)], "in_city": in_city}


BOOK = AddressBook(
    [segment("E Santa Clara St", 300, 398, -121.886, -121.884),
     segment("E Santa Clara St", 400, 498, -121.884, -121.882),
     # The same street and numbers in the city next door.
     segment("Main St", 100, 198, -121.95, -121.94, in_city=False),
     segment("Main St", 100, 198, -121.89, -121.88),
     segment("Story Rd", 1, 99, -121.86, -121.85), segment("Dunn Ave", 1, 99, -121.85, -121.84)],
    [("Husted Av & Media Wy", -121.9049, 37.2760), ("Menlo Dr / Almaden Rd", -121.88, 37.25)],
)


def test_a_block_lands_in_the_middle_of_its_stretch_of_street():
    lon, lat = BOOK.locate("[300]-[400] E SANTA CLARA ST ")
    assert -121.886 < lon < -121.884 and lat == pytest.approx(37.34)
    assert BOOK.locate("[400]-[400] E SANTA CLARA ST")[0] > -121.884


def test_the_same_street_in_another_city_loses():
    assert BOOK.locate("[100]-[200] MAIN ST")[0] == pytest.approx(-121.885, abs=0.001)


def test_corners_are_found_in_either_order_and_spelling():
    assert BOOK.locate("MEDIA WY & HUSTED AV") == (-121.9049, 37.2760)
    assert BOOK.locate("HUSTED AVE & MEDIA WAY") == (-121.9049, 37.2760)
    assert BOOK.locate("ALMADEN RD & MENLO DR") == (-121.88, 37.25)


def test_a_corner_missing_from_the_list_is_where_the_streets_meet():
    assert BOOK.locate("STORY RD & DUNN AV") == pytest.approx((-121.85, 37.34))
    assert BOOK.locate("MAIN ST & STORY RD") is None


@pytest.mark.parametrize("address", ["", None, "[9000]-[9100] E SANTA CLARA ST", "[300]-[400] NOWHERE ST",
                                     "Not a valid geographical location in CAD."])
def test_unknown_addresses_are_not_guessed(address):
    assert BOOK.locate(address) is None


def test_street_types_match_across_both_datasets():
    assert street_key("Almaden Expy") == street_key("ALMADEN EX")
    assert street_key("Lanfair Circle") == street_key("LANFAIR CI") == street_key("Lanfair Cl")


def sj_row(**changes):
    return {"EID": "1", "CALLTYPE_CODE": "211SA", "FINAL_DISPO_CODE": "R", "OFFENSE_DATE": "2026-12-10 00:00:00",
            "OFFENSE_TIME": "21:30:00", "ADDRESS": "[300]-[400] E SANTA CLARA ST ", **changes}


def test_a_confirmed_san_jose_call_becomes_a_crime():
    crimes, lost = CC.sj_crimes([sj_row(), sj_row()], BOOK, NOW - timedelta(days=90))
    assert len(crimes) == 1 and not lost  # the repeated event counts once
    assert crimes[0]["CRIMETYPE"] == "ROBBERY"
    assert crimes[0]["DATETIME"] == "12/10/2026 09:30:00 PM"


@pytest.mark.parametrize("changes", [
    {"FINAL_DISPO_CODE": "N"}, {"FINAL_DISPO_CODE": "CAN"}, {"FINAL_DISPO_CODE": "U"},
    {"CALLTYPE_CODE": "1195"}, {"CALLTYPE_CODE": "1033A"}, {"CALLTYPE_CODE": "WELCK"},
    {"OFFENSE_DATE": "2026-01-01 00:00:00"}, {"OFFENSE_TIME": ""},
])
def test_other_calls_are_left_out(changes):
    assert CC.sj_crimes([sj_row(**changes)], BOOK, NOW - timedelta(days=90))[0] == []


def test_gang_and_ambulance_codes_use_the_plain_code():
    assert CC.sj_type("245G") == CC.sj_type("245EMS") == "FELONY ASSAULT"
    assert CC.sj_type("211AG") == "ROBBERY"
    assert CC.sj_type("WELCKEMS") is None


def test_layers_are_read_page_by_page():
    asked = []

    def get(url):
        asked.append(url)
        first = "resultOffset=0" in url
        return json.dumps({"features": [{"id": 1}, {"id": 2}] if first else [{"id": 3}],
                           "exceededTransferLimit": first}).encode()

    assert [f["id"] for f in CC.layer_rows(69, "FULLNAME", True, get)] == [1, 2, 3]
    assert len(asked) == 2
    with pytest.raises(ValueError, match="layer 69"):
        CC.layer_rows(69, "X", True, lambda url: b'{"error": {"code": 400}}')


def test_a_failed_refresh_keeps_the_last_good_file(tmp_path, capsys):
    path = tmp_path / "sf.csv"

    def broken(now):
        raise OSError("portal is down")

    with pytest.raises(OSError):  # nothing to fall back to
        CC.update(SAN_FRANCISCO, NOW, {SAN_FRANCISCO.key: broken}, path)
    good = [CC._crime("ROBBERY", NOW, -122.42, 37.765)] * CC.MIN_CRIMES
    assert CC.update(SAN_FRANCISCO, NOW, {SAN_FRANCISCO.key: lambda now: good}, path)
    saved = path.read_bytes()
    assert not CC.update(SAN_FRANCISCO, NOW, {SAN_FRANCISCO.key: broken}, path)
    assert not CC.update(SAN_FRANCISCO, NOW, {SAN_FRANCISCO.key: lambda now: good[:10]}, path)
    assert path.read_bytes() == saved
    assert "::warning::" in capsys.readouterr().out


SJ_HEADER = "EID,CALLTYPE_CODE,FINAL_DISPO_CODE,OFFENSE_DATE,OFFENSE_TIME,ADDRESS\n"


def sj_link(year):
    return f"https://data.sanjoseca.gov/api/public/catalog/resources/id-{year}/download?format=csv"


def sj_portal(years, catalog_up=True):
    """A stand in for San Jose's portal, with one robbery in each year's file."""
    asked = []

    def get(url):
        asked.append(url)
        if url == CC.SJ_FILES:
            if not catalog_up:
                raise TimeoutError("catalog is down")
            files = [{"name": f"Police Calls {y}", "format": "CSV", "url": sj_link(y)} for y in years]
            return json.dumps({"success": True, "result": {"resources": files}}).encode()
        day = "2027-01-01" if "2027" in url else "2026-12-30"
        return f"{SJ_HEADER}{url},211,R,{day} 00:00:00,10:00:00,[300]-[400] E SANTA CLARA ST\n".encode()

    return get, asked


def test_a_new_years_file_is_found_in_the_catalog(monkeypatch, capsys):
    monkeypatch.setattr(CC, "load_address_book", lambda get: BOOK)
    get, asked = sj_portal([2024, 2025, 2026, 2027])
    crimes = CC.fetch_sj(datetime(2027, 1, 2), get=get)
    assert asked == [CC.SJ_FILES, sj_link(2026), sj_link(2027)]
    assert [c["DATETIME"][:10] for c in crimes] == ["12/30/2026", "01/01/2027"]
    assert "::warning::" not in capsys.readouterr().out


def test_the_old_year_is_enough_until_the_new_file_is_published(monkeypatch, capsys):
    monkeypatch.setattr(CC, "load_address_book", lambda get: BOOK)
    assert len(CC.fetch_sj(datetime(2027, 1, 2), get=sj_portal([2025, 2026])[0])) == 1
    assert "has not published its 2027 police calls yet" in capsys.readouterr().out


def test_without_the_catalog_the_known_links_are_used(monkeypatch, capsys):
    monkeypatch.setattr(CC, "load_address_book", lambda get: BOOK)
    get, asked = sj_portal([], catalog_up=False)
    assert len(CC.fetch_sj(NOW, get=get)) == 1
    assert asked == [CC.SJ_FILES, CC.SJ_CALLS[2026]]
    assert "::warning::Could not read San Jose's list of files" in capsys.readouterr().out


def test_without_the_catalog_a_year_with_no_known_link_keeps_the_last_file(monkeypatch):
    # Saving only the old year would throw away January's crimes.
    monkeypatch.setattr(CC, "load_address_book", lambda get: BOOK)
    with pytest.raises(ValueError, match="2027"):
        CC.fetch_sj(datetime(2027, 2, 2), get=sj_portal([], catalog_up=False)[0])


@pytest.mark.parametrize("reply", [
    b"<html>maintenance</html>", b"[]", b'{"success": false}', b'{"result": {"resources": null}}',
    b'{"result": {"resources": []}}',
    b'{"result": {"resources": [{"name": "Police Calls 2026", "format": "CSV", "url": "https://example.test/x.csv"}]}}',
    b'{"result": {"resources": [{"name": "Field guide 2026", "format": "PDF", "url": "https://data.sanjoseca.gov/x.pdf"}]}}',
])
def test_a_catalog_with_no_usable_files_is_an_error(reply):
    with pytest.raises(ValueError):
        CC.sj_links(lambda url: reply)


def test_san_joses_streets_are_kept_for_a_month_and_survive_an_outage(tmp_path, capsys):
    path, asked, up = tmp_path / "addresses.json", [], [True]

    def get(url):
        asked.append(url)
        if not up[0]:
            raise TimeoutError("map server is down")
        if "/69/" in url:
            attributes = {"FULLNAME": "Story Rd", "FROMLEFT": 100, "TOLEFT": 198, "FROMRIGHT": None, "TORIGHT": None,
                          "MUNILEFT": "SJ", "MUNIRIGHT": "CO"}
            return json.dumps({"features": [{"attributes": attributes,
                                             "geometry": {"paths": [[[-121.86, 37.34], [-121.85, 37.34]]]}}]}).encode()
        return json.dumps({"features": [{"attributes": {"INTNAME": "Story Rd & Dunn Av"},
                                         "geometry": {"x": -121.86, "y": 37.34}}]}).encode()

    first = NOW.date()
    for day in (first, first + timedelta(days=5)):
        book = CC.load_address_book(get, path, day)
        assert book.locate("[100]-[200] STORY RD")[0] == pytest.approx(-121.855, abs=0.001)
        assert book.locate("DUNN AV & STORY RD") == (-121.86, 37.34)
    assert len(asked) == 2  # both layers, once
    up[0] = False
    CC.load_address_book(get, path, first + timedelta(days=40))
    assert "keeping those from 2026-12-15" in capsys.readouterr().out
    with pytest.raises(TimeoutError):
        CC.load_address_book(get, tmp_path / "none.json", first)


def test_downloads_are_tried_again_but_a_wrong_address_is_not(monkeypatch):
    import io
    import urllib.error

    answers, waits = [TimeoutError("slow"), urllib.error.HTTPError("u", 503, "busy", {}, None), io.BytesIO(b"ok")], []

    def urlopen(request, timeout):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(CC.urllib.request, "urlopen", urlopen)
    assert CC.fetch("https://example.test/x", sleep=waits.append) == b"ok"
    assert waits == [5, 20]
    answers[:] = [urllib.error.HTTPError("u", 404, "gone", {}, None)]
    with pytest.raises(urllib.error.HTTPError):
        CC.fetch("https://example.test/x", sleep=waits.append)


def oakland_row(**changes):
    return {"crimetype": "ROBBERY", "datetime": "2026-12-12T21:00:00.000", "casenumber": "26-052412",
            "description": "ROBBERY-FIREARM",
            "location_1": {"type": "Point", "coordinates": [-122.27045, 37.80609]}, **changes}


def test_an_oakland_case_counts_once_as_its_most_serious_offence():
    crimes = CC.oakland_crimes([oakland_row(crimetype="VANDALISM", description="VANDALISM"), oakland_row(), oakland_row()])
    assert crimes == [{"CRIMETYPE": "ROBBERY", "DATETIME": "12/12/2026 09:00:00 PM",
                       "Location": "POINT (-122.270450 37.806090)"}]


@pytest.mark.parametrize("changes", [
    {"crimetype": "HOMICIDE", "description": "SC UNEXPLAINED DEATH"},
    {"crimetype": "OTHER SEX OFFENSES", "description": "FEL-SEX OFFENDER FAIL UPDATE ANNUAL REG"},
    {"crimetype": "RECOVERED O/S STOLEN", "description": "VEHICLE THEFT - AUTO"},
    {"crimetype": "OTHER", "description": "VIOLATION CUSTODY DECREE"},
    {"crimetype": "RUNAWAY", "description": "RUNAWAY JUVENILE"},
    {"location_1": None},
    {"location_1": {"coordinates": [-122.42, 37.77]}},  # San Francisco
])
def test_oakland_records_that_are_not_a_crime_there_are_left_out(changes):
    assert CC.oakland_crimes([oakland_row(**changes)]) == []


@pytest.mark.parametrize("crimetype, words, kind", [
    ("HOMICIDE", "MURDER", "HOMICIDE"),
    ("OTHER", "KIDNAPPING", "KIDNAPPING"),
    ("OTHER", "WILLFUL DISCHARGE FIREARM IN NEGLIGENT MANNER", "WEAPONS"),
    ("OTHER", "VIOLATE COURT ORDER TO PREVENT DOMESTIC VIOLENCE", "DOMESTIC VIOLENCE"),
    ("ATTEMPTED RAPE", "ASSAULT TO COMMIT RAPE", "FORCIBLE RAPE"),
])
def test_oakland_types(crimetype, words, kind):
    assert CC.oakland_type({"crimetype": crimetype, "description": words}) == kind


def test_oaklands_feed_is_asked_for_the_last_ninety_days_page_by_page(monkeypatch):
    monkeypatch.setattr(CC, "PAGE", 2)
    asked = []

    def get(url):
        asked.append(url)
        rows = [oakland_row(casenumber=str(len(asked) * 10 + i)) for i in range(2 if len(asked) == 1 else 1)]
        return json.dumps(rows).encode()

    assert len(CC.fetch_oakland(NOW, get)) == 3
    assert "2026-09-16" in asked[0] and "offset=2" in asked[1]
    assert CC.FETCHERS[OAKLAND.key] is CC.fetch_oakland
