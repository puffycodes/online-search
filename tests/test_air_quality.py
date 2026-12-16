"""Tests for air_quality: us_aqi_category, air quality assembly, pollen and report formatting, and main()."""

import json

import pytest
import requests

import air_quality as aq


class TestUsAqiCategory:
    def test_none_returns_none(self):
        assert aq.us_aqi_category(None) is None

    @pytest.mark.parametrize(
        "value,expected",
        [
            (0, "Good"),
            (50, "Good"),
            (51, "Moderate"),
            (100, "Moderate"),
            (101, "Unhealthy for Sensitive Groups"),
            (150, "Unhealthy for Sensitive Groups"),
            (151, "Unhealthy"),
            (200, "Unhealthy"),
            (201, "Very Unhealthy"),
            (300, "Very Unhealthy"),
            (301, "Hazardous"),
            (500, "Hazardous"),
        ],
    )
    def test_bands(self, value, expected):
        assert aq.us_aqi_category(value) == expected


class TestGetAirQuality:
    def test_location_not_found(self, monkeypatch):
        monkeypatch.setattr(aq, "geocode", lambda loc: None)
        assert aq.get_air_quality("zzz") is None

    def test_builds_flat_record(self, monkeypatch):
        monkeypatch.setattr(
            aq,
            "geocode",
            lambda loc: {
                "name": "X",
                "admin1": "Y",
                "country": "C",
                "latitude": 1,
                "longitude": 2,
            },
        )
        current = {
            "us_aqi": 42,
            "european_aqi": 20,
            "pm2_5": 8.1,
            "pm10": 15.2,
            "carbon_monoxide": 200.0,
            "nitrogen_dioxide": 10.5,
            "sulphur_dioxide": 2.3,
            "ozone": 60.0,
            "birch_pollen": 12.5,
            "grass_pollen": 0.0,
            "time": "2026-01-01T00:00",
        }
        monkeypatch.setattr(aq, "fetch_current_air_quality", lambda *a, **k: current)
        row = aq.get_air_quality("X")
        assert row["location"] == "X"
        assert row["us_aqi"] == 42
        assert row["us_aqi_category"] == "Good"
        assert row["european_aqi"] == 20
        assert row["pm2_5"] == 8.1
        assert row["birch_pollen"] == 12.5
        assert row["grass_pollen"] == 0.0
        assert row["alder_pollen"] is None
        assert row["time"] == "2026-01-01T00:00"

    def test_requests_every_pollen_field(self):
        for field in aq.POLLEN_FIELDS:
            assert field in aq.CURRENT_FIELDS.split(",")

    def test_missing_us_aqi_gives_no_category(self, monkeypatch):
        monkeypatch.setattr(
            aq, "geocode", lambda loc: {"name": "X", "latitude": 1, "longitude": 2}
        )
        monkeypatch.setattr(aq, "fetch_current_air_quality", lambda *a, **k: {})
        row = aq.get_air_quality("X")
        assert row["us_aqi"] is None
        assert row["us_aqi_category"] is None


class TestFormatPollen:
    def test_all_none_is_not_available(self):
        row = {field: None for field in aq.POLLEN_FIELDS}
        assert aq.format_pollen(row) == "Pollen: not available (Europe only)"

    def test_missing_fields_count_as_none(self):
        assert aq.format_pollen({}) == "Pollen: not available (Europe only)"

    def test_lists_every_plant_in_order(self):
        row = {field: 0.0 for field in aq.POLLEN_FIELDS}
        row["birch_pollen"] = 12.5
        assert aq.format_pollen(row) == (
            "Pollen (grains/m³): alder 0.0, birch 12.5, grass 0.0, "
            "mugwort 0.0, olive 0.0, ragweed 0.0"
        )

    def test_zero_counts_are_available(self):
        row = {field: 0.0 for field in aq.POLLEN_FIELDS}
        assert "not available" not in aq.format_pollen(row)


class TestFormatAirQuality:
    def test_includes_place_and_readings(self):
        row = {
            "location": "X",
            "admin1": None,
            "country": None,
            "us_aqi": 42,
            "us_aqi_category": "Good",
            "european_aqi": 20,
            "pm2_5": 8.1,
            "pm10": 15.2,
            "carbon_monoxide": 200.0,
            "nitrogen_dioxide": 10.5,
            "sulphur_dioxide": 2.3,
            "ozone": 60.0,
            "time": "2026-01-01T00:00",
        }
        out = aq.format_air_quality(row)
        assert out.splitlines()[0] == "Air quality for X"
        assert "US AQI: 42 (Good)" in out
        assert "European AQI: 20" in out
        assert "Pollen: not available (Europe only)" in out
        assert "2026-01-01T00:00" in out


class TestParseArgs:
    def test_defaults(self):
        args = aq.parse_args(["Tokyo"])
        assert args.location == "Tokyo"
        assert args.json is False

    def test_json_flag(self):
        args = aq.parse_args(["Tokyo", "--json"])
        assert args.json is True

    def test_forecast_flag(self):
        assert aq.parse_args(["Tokyo"]).forecast is False
        assert aq.parse_args(["Tokyo", "--forecast"]).forecast is True


class TestMain:
    def test_request_error_exits(self, monkeypatch, capsys):
        def boom(*a, **k):
            raise requests.RequestException("down")

        monkeypatch.setattr(aq, "get_air_quality", boom)
        with pytest.raises(SystemExit):
            aq.main(["X", "--json"])
        assert json.loads(capsys.readouterr().err) == {"error": "down"}

    def test_not_found_exits(self, monkeypatch, capsys):
        monkeypatch.setattr(aq, "get_air_quality", lambda *a, **k: None)
        with pytest.raises(SystemExit):
            aq.main(["zzz"])
        assert "No location found" in capsys.readouterr().err

    def test_json_output(self, monkeypatch, capsys):
        record = {"location": "X", "us_aqi": 42}
        monkeypatch.setattr(aq, "get_air_quality", lambda *a, **k: record)
        aq.main(["X", "--json"])
        payload = json.loads(capsys.readouterr().out)
        assert payload["us_aqi"] == 42
        assert payload["attribution"] == aq.ATTRIBUTION

    def test_text_output(self, monkeypatch, capsys):
        record = {
            "location": "X",
            "admin1": None,
            "country": None,
            "us_aqi": 42,
            "us_aqi_category": "Good",
            "european_aqi": 20,
            "pm2_5": 8.1,
            "pm10": 15.2,
            "carbon_monoxide": 200.0,
            "nitrogen_dioxide": 10.5,
            "sulphur_dioxide": 2.3,
            "ozone": 60.0,
            "time": "2026-01-01T00:00",
        }
        monkeypatch.setattr(aq, "get_air_quality", lambda *a, **k: record)
        aq.main(["X"])
        out = capsys.readouterr().out
        assert "Looking up air quality for 'X'" in out
        assert "Air quality for X" in out
        assert out.rstrip().endswith(aq.ATTRIBUTION)


class TestFetchHourlyAirQuality:
    def test_params(self, monkeypatch):
        import datetime as dt
        calls = []
        monkeypatch.setattr(aq, "fetch_json", lambda url, params: calls.append((url, params)) or {"hourly": {"time": []}})
        assert aq.fetch_hourly_air_quality(1, 2, dt.date(2026, 10, 22), dt.date(2026, 10, 24)) == {"time": []}
        url, params = calls[0]
        assert url == aq.AIR_QUALITY_URL and params["hourly"] == aq.HOURLY_FIELDS
        assert (params["start_date"], params["end_date"], params["timezone"]) == ("2026-10-22", "2026-10-24", "auto")
        assert "forecast_days" not in params

    def test_default_is_every_forecast_day(self, monkeypatch):
        calls = []
        monkeypatch.setattr(aq, "fetch_json", lambda url, params: calls.append(params) or {})
        assert aq.fetch_hourly_air_quality(1, 2) == {}
        assert calls[0]["forecast_days"] == aq.MAX_FORECAST_DAYS and "start_date" not in calls[0]


class TestDailyMaxima:
    def test_worst_hour_per_day_and_partial_days(self):
        hourly = {
            "time": ["2026-10-22T00:00", "2026-10-22T01:00", "2026-10-23T00:00", "2026-10-24T00:00"],
            "us_aqi": [40, 120, 30, None],
            "european_aqi": [20, 35, None, None],
            "birch_pollen": [0.5, 2.0, None, None],
        }
        days = aq.daily_maxima(hourly)
        assert set(days) == {"2026-10-22", "2026-10-23"}
        first = days["2026-10-22"]
        assert (first["us_aqi"], first["european_aqi"], first["birch_pollen"]) == (120, 35, 2.0)
        assert first["us_aqi_category"] == "Unhealthy for Sensitive Groups" and first["hours"] == 2
        assert first["grass_pollen"] is None
        assert days["2026-10-23"]["european_aqi"] is None and days["2026-10-23"]["hours"] == 1

    def test_empty(self):
        assert aq.daily_maxima({}) == {}


def _hourly(days):
    """An hourly block: ``days`` maps date -> (hours of data, us_aqi, birch pollen)."""
    times, us, eu, birch = [], [], [], []
    for date, (hours, aqi, pollen) in days.items():
        for h in range(24):
            times.append(f"{date}T{h:02d}:00")
            us.append(aqi if h < hours else None)
            eu.append(aqi // 2 if h < hours else None)
            birch.append(pollen if h < hours else None)
    return {"time": times, "us_aqi": us, "european_aqi": eu, "birch_pollen": birch}


class TestGetAirQualityForecast:
    def test_not_found(self, monkeypatch):
        monkeypatch.setattr(aq, "geocode", lambda loc: None)
        assert aq.get_air_quality_forecast("zzz") is None

    def test_days_sorted_with_note(self, monkeypatch):
        monkeypatch.setattr(aq, "geocode", lambda loc: {"name": "X", "latitude": 1, "longitude": 2})
        monkeypatch.setattr(aq, "fetch_hourly_air_quality", lambda lat, lon: _hourly({
            "2026-10-22": (24, 60, 1.5), "2026-10-23": (10, 160, None), "2026-10-24": (0, 0, None),
        }))
        row = aq.get_air_quality_forecast("X")
        assert row["location"] == "X" and row["note"] == aq.FORECAST_NOTE
        assert [d["date"] for d in row["days"]] == ["2026-10-22", "2026-10-23"]
        first, second = row["days"]
        assert (first["us_aqi"], first["us_aqi_category"], first["hours"]) == (60, "Moderate", 24)
        assert (second["us_aqi_category"], second["hours"], second["birch_pollen"]) == ("Unhealthy", 10, None)


class TestFormatDayPollen:
    def test_matrix(self):
        assert aq.format_day_pollen({f: None for f in aq.POLLEN_FIELDS}) == "-"
        assert aq.format_day_pollen({f: 0.0 for f in aq.POLLEN_FIELDS}) == "none"
        air = {f: 0.0 for f in aq.POLLEN_FIELDS}
        air["birch_pollen"], air["grass_pollen"] = 3.2, 1.0
        assert aq.format_day_pollen(air) == "birch 3.2, grass 1"


class TestFormatForecast:
    ROW = {"location": "Delhi", "admin1": "Delhi", "country": "India", "note": aq.FORECAST_NOTE,
           "days": [{"date": "2026-10-22", "us_aqi": 180, "us_aqi_category": "Unhealthy",
                     "european_aqi": 90, "hours": 24, **{f: None for f in aq.POLLEN_FIELDS}},
                    {"date": "2026-10-23", "us_aqi": 150, "us_aqi_category": "Unhealthy for Sensitive Groups",
                     "european_aqi": None, "hours": 7, **{f: None for f in aq.POLLEN_FIELDS}}]}

    def test_table(self):
        out = aq.format_forecast(self.ROW)
        assert out.startswith("Air quality forecast for Delhi, India (each day's worst hour)")
        assert "2026-10-22       180  Unhealthy" in out
        assert out.splitlines()[-3].endswith("-  [7 h of forecast]")
        assert out.endswith(f"Note: {aq.FORECAST_NOTE}")

    def test_no_days(self):
        out = aq.format_forecast(dict(self.ROW, days=[]))
        assert "No forecast values returned." in out


class TestMainForecast:
    def test_json(self, monkeypatch, capsys):
        monkeypatch.setattr(aq, "get_air_quality_forecast", lambda loc: dict(TestFormatForecast.ROW))
        monkeypatch.setattr(aq, "get_air_quality", lambda loc: pytest.fail("current lookup used"))
        aq.main(["Delhi", "--forecast", "--json"])
        payload = json.loads(capsys.readouterr().out)
        assert len(payload["days"]) == 2 and payload["attribution"] == aq.ATTRIBUTION

    def test_text(self, monkeypatch, capsys):
        monkeypatch.setattr(aq, "get_air_quality_forecast", lambda loc: dict(TestFormatForecast.ROW))
        aq.main(["Delhi", "--forecast"])
        out = capsys.readouterr().out
        assert out.startswith("Looking up the air quality forecast for 'Delhi'")
        assert out.rstrip().endswith(aq.ATTRIBUTION)

    def test_not_found(self, monkeypatch, capsys):
        monkeypatch.setattr(aq, "get_air_quality_forecast", lambda loc: None)
        with pytest.raises(SystemExit) as exc:
            aq.main(["zzz", "--forecast", "--json"])
        assert exc.value.code == 1
        assert "No location found" in json.loads(capsys.readouterr().err)["error"]


class TestFetchCurrentAirQuality:
    def test_request(self, monkeypatch):
        calls = []
        current = {"time": "2026-12-16T10:00", "us_aqi": 42}
        monkeypatch.setattr(aq, "fetch_json",
                            lambda url, params: calls.append((url, params)) or {"current": current})
        assert aq.fetch_current_air_quality(1.29, 103.85) == current
        url, params = calls[0]
        assert url == "https://air-quality-api.open-meteo.com/v1/air-quality"
        assert params == {"latitude": 1.29, "longitude": 103.85,
                          "current": aq.CURRENT_FIELDS, "timezone": "auto"}
        for field in ("us_aqi", "european_aqi", "pm2_5", "birch_pollen"):
            assert field in params["current"].split(",")

    @pytest.mark.parametrize("data", [{}, {"current": None}, {"current": {}}])
    def test_no_current_block_is_empty(self, monkeypatch, data):
        monkeypatch.setattr(aq, "fetch_json", lambda url, params: data)
        assert aq.fetch_current_air_quality(0, 0) == {}


NAN = float("nan")


class TestReading:
    @pytest.mark.parametrize("value", [None, NAN])
    def test_missing(self, value):
        assert aq.reading(value) is None

    @pytest.mark.parametrize("value", [0, 0.0, 42, 12.5, float("inf"), "2026-12-16T10:00"])
    def test_kept(self, value):
        assert aq.reading(value) == value


class TestNanReadings:
    def test_nan_us_aqi_has_no_category(self):
        assert aq.us_aqi_category(NAN) is None

    @pytest.mark.parametrize("value, label", [(0, "Good"), (300, "Very Unhealthy"),
                                              (301, "Hazardous"), (1e9, "Hazardous")])
    def test_numbers_still_land_in_a_band(self, value, label):
        assert aq.us_aqi_category(value) == label

    @pytest.mark.parametrize("position", ["first", "later"])
    def test_nan_hour_ignored_wherever_it_sits(self, position):
        values = [NAN, 40, 120] if position == "first" else [40, NAN, 120]
        hourly = {"time": [f"2026-10-22T{h:02d}:00" for h in range(3)],
                  "us_aqi": values, "european_aqi": list(values)}
        day = aq.daily_maxima(hourly)["2026-10-22"]
        assert day["us_aqi"] == 120 and day["european_aqi"] == 120
        assert day["us_aqi_category"] == "Unhealthy for Sensitive Groups"
        assert day["hours"] == 2  # the NaN hour doesn't count

    def test_day_of_only_nan_hours_left_out(self):
        hourly = {"time": ["2026-10-22T00:00", "2026-10-23T00:00"],
                  "us_aqi": [NAN, 30], "european_aqi": [NAN, None]}
        assert set(aq.daily_maxima(hourly)) == {"2026-10-23"}

    def test_current_nan_readings_become_none(self, monkeypatch):
        monkeypatch.setattr(aq, "geocode", lambda loc: {"name": "X", "country": "C",
                                                        "latitude": 1, "longitude": 2})
        monkeypatch.setattr(aq, "fetch_current_air_quality",
                            lambda *a, **k: {"us_aqi": NAN, "pm2_5": NAN, "ozone": 60.0,
                                             "birch_pollen": NAN, "time": "2026-12-16T10:00"})
        row = aq.get_air_quality("X")
        assert row["us_aqi"] is None and row["us_aqi_category"] is None
        assert row["pm2_5"] is None and row["birch_pollen"] is None
        assert row["ozone"] == 60.0

    def test_json_output_stays_valid_json(self, monkeypatch, capsys):
        monkeypatch.setattr(aq, "geocode", lambda loc: {"name": "X", "country": "C",
                                                        "latitude": 1, "longitude": 2})
        monkeypatch.setattr(aq, "fetch_current_air_quality",
                            lambda *a, **k: {"us_aqi": NAN, "time": "2026-12-16T10:00"})
        aq.main(["X", "--json"])
        out = capsys.readouterr().out
        assert "NaN" not in out
        assert json.loads(out)["us_aqi_category"] is None
