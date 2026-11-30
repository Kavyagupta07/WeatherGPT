from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

import app as server
from replay import Impact, Replay


MIRZAPUR = Impact("Mirzapur", 480, 600)
VARANASI = Impact("Varanasi", 480, 600)


class ReplayTest(unittest.TestCase):
    def setUp(self):
        self.engine = Replay()

    def test_recover_one_out_of_two(self):
        out = self.engine.evaluate(MIRZAPUR)
        self.assertEqual(out["status"], "verified_match")
        self.assertEqual(out["recovered"], [101])
        self.assertEqual(out["skipped"], [102])
        self.assertLess(out["payload_bytes"], out["full_replay_payload_bytes"])

    def test_disjoint_scope_needs_no_recovery(self):
        out = self.engine.evaluate(VARANASI)
        self.assertEqual(out["status"], "verified_empty")
        self.assertEqual(out["recovered"], [])
        self.assertEqual(out["payload_bytes"], 0)

    def test_boundary_half_open(self):
        scope = Impact("Mirzapur", 480, 540)
        self.assertEqual(self.engine.evaluate(scope)["status"], "verified_empty")

    def test_move_removes_old_and_adds_new_coverage(self):
        self.engine.set_scenario("move")
        old = self.engine.evaluate(MIRZAPUR)
        new = self.engine.evaluate(VARANASI)
        self.assertEqual((old["status"], old["recovered"]), ("verified_empty", [103]))
        self.assertEqual((new["status"], new["recovered"]), ("verified_match", [103]))

    def test_cancel_clears_the_warning(self):
        self.engine.set_scenario("cancel")
        out = self.engine.evaluate(VARANASI)
        self.assertEqual((out["status"], out["recovered"]), ("verified_empty", [103, 104]))

    def test_tampered_payload_fails_closed(self):
        self.engine.set_scenario("tampered")
        self.assertIn("digest", self.engine.evaluate(MIRZAPUR)["reason"])
        self.assertEqual(self.engine.evaluate(MIRZAPUR)["status"], "unverified")
        self.assertEqual(self.engine.evaluate(VARANASI)["status"], "verified_empty")

    def test_missing_manifest_and_stale_cutoff(self):
        for scenario in ("manifest_gap", "expired"):
            self.engine.set_scenario(scenario)
            self.assertEqual(self.engine.evaluate(MIRZAPUR)["status"], "unverified")
            self.assertEqual(self.engine.evaluate(VARANASI)["status"], "unverified")

    def test_signature_and_signed_entries(self):
        state = self.engine._state
        for new in (
            replace(state, signature=b"\x00" * 64),
            replace(state, entries=state.entries[1:]),
        ):
            self.engine._state = new
            out = self.engine.evaluate(MIRZAPUR)
            self.assertFalse(out["signature_verified"])
            self.assertEqual(out["status"], "unverified")

    def test_scope_change_between_evaluation_and_release(self):
        self.engine.set_scenario("checkpoint")
        project = self.engine._project

        def switch_after_evaluation(snapshot, scope):
            candidate = project(snapshot, scope)
            self.engine.set_scenario("gap")
            return candidate

        with patch.object(self.engine, "_project", side_effect=switch_after_evaluation):
            out = self.engine.evaluate(MIRZAPUR)
        self.assertEqual(out["status"], "verified_match")
        self.assertEqual(out["attempts"], 2)

    def test_baseline_matches_selective_on_valid_fixtures(self):
        for name in ("checkpoint", "gap", "move", "cancel"):
            self.engine.set_scenario(name)
            for scope in (MIRZAPUR, VARANASI, Impact("Prayagraj", 480, 600)):
                reference = self.engine._project(self.engine._state, scope, full_replay=True)
                actual = self.engine.evaluate(scope)
                self.assertEqual((actual["status"], actual["alerts"]), (reference["status"], reference["alerts"]))


class WebTest(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(server.app)
        server.replay.set_scenario("gap")
        auth = patch.object(server, "OPENAI_KEY", "")
        auth.start()
        self.addCleanup(auth.stop)

    def test_frontend_and_follow_up(self):
        self.assertIn("Weather briefing", self.client.get("/").text)
        first = self.client.post("/api/chat", json={"message": "Weather and alerts for Mirzapur from 08:00 to 10:00"}).json()
        self.assertEqual(first["tools"], ["get_forecast", "check_alerts"])
        follow_up = self.client.post("/api/chat", json={"message": "What about Varanasi?", "previous": first["scope"]}).json()
        self.assertEqual(follow_up["alerts"]["status"], "verified_empty")
        self.assertEqual(follow_up["scope"]["start"], first["scope"]["start"])

    def test_invalid_time_returns_clarification(self):
        for text in ("Warnings in Mirzapur from 32 to 55", "Mirzapur 14:00 to 10:00"):
            response = self.client.post("/api/chat", json={"message": text})
            self.assertEqual(response.status_code, 200)
            self.assertIn("Enter a valid", response.json()["message"])

    def test_live_warning_remains_unverified(self):
        response = self.client.post("/api/chat", json={"message": "Any warning in Mirzapur?", "mode": "live"})
        self.assertEqual(response.json()["alerts"]["status"], "unverified")

    def test_llm_route_uses_validated_tool_arguments(self):
        def fake_post(url, headers, json, timeout):
            self.assertEqual(json["tool_choice"]["function"]["name"], "weather_request")
            self.assertEqual(json["tools"][0]["function"]["name"], "weather_request")
            return httpx.Response(200, request=httpx.Request("POST", url), json={
                "choices": [{"message": {"tool_calls": [{"function": {
                    "name": "weather_request", "arguments": '{"tool":"alerts","city":"Varanasi","start":480,"end":600,"day_offset":0}'
                }}]}}],
            })

        with patch.object(server, "OPENAI_KEY", "test-placeholder"), patch.object(server.httpx, "post", fake_post):
            data = self.client.post("/api/chat", json={"message": "Banaras mein chetaavni?"}).json()
        self.assertEqual(data["route"], "openai")
        self.assertEqual(data["tools"], ["check_alerts"])
        self.assertEqual(data["alerts"]["status"], "verified_empty")

    def test_live_forecast_filters_hours_and_dates(self):
        def fake_get(url, params, timeout):
            if url.endswith("/search"):
                self.assertEqual(params["name"], "Mirzapur")
                self.assertEqual(params["countryCode"], "IN")
                return self.api_response(url, {"results": [self.place_row(32, "Mirzapur", "Uttar Pradesh")]})
            selected_day = params["start_date"]
            return httpx.Response(200, request=httpx.Request("GET", url), json={"hourly": {
                "time": [f"{selected_day}T08:00", f"{selected_day}T09:00", f"{selected_day}T10:00"],
                "temperature_2m": [19.0, 21.0, 40.0],
                "precipitation_probability": [10, 20, 50],
            }})

        with patch.object(server.httpx, "get", fake_get):
            result = self.client.post("/api/chat", json={
                "message": "Mirzapur temperature 08:00–10:00", "mode": "live",
            }).json()
        forecast = result["forecast"]
        self.assertEqual((forecast["temperature_min"], forecast["temperature_max"], forecast["rain_probability"]), (19, 21, 20))
        self.assertFalse(forecast["simulated"])

    @staticmethod
    def api_response(url, body):
        return httpx.Response(200, request=httpx.Request("GET", url), json=body)

    @staticmethod
    def place_row(place_id, name, state, country="IN"):
        return {
            "id": place_id, "name": name, "admin1": state,
            "latitude": 27.33, "longitude": 88.62, "country_code": country,
        }

    def test_live_bare_place_and_tomorrow(self):
        def provider(url, params, timeout):
            if url.endswith("/search"):
                self.assertEqual((params["name"], params["countryCode"]), ("Gangtok", "IN"))
                return self.api_response(url, {"results": [self.place_row(7, "Gangtok", "Sikkim")]})
            day = params["start_date"]
            self.assertEqual(params["latitude"], 27.33)
            self.assertNotIn("current", params)
            return self.api_response(url, {"hourly": {
                "time": [f"{day}T12:00"],
                "temperature_2m": [13],
                "precipitation_probability": [4],
            }})

        with patch.object(server.httpx, "get", provider):
            answer = self.client.post("/api/chat", json={"message": "Gangtok tomorrow", "mode": "live"}).json()
        self.assertEqual(answer["scope"]["city"], "Gangtok, Sikkim")
        self.assertEqual(answer["scope"]["day_offset"], 1)
        self.assertEqual(answer["forecast"]["temperature_min"], 13)

    def test_duplicate_names_pick_place_and_keep_it_in_follow_up(self):
        rows = [
            self.place_row(17, "Rampur", "Uttar Pradesh"),
            self.place_row(18, "Rampur", "Himachal Pradesh"),
        ]

        def provider(url, params, timeout):
            if url.endswith("/search"):
                self.assertEqual(params["name"], "Rampur")
                return self.api_response(url, {"results": rows})
            if url.endswith("/get"):
                self.assertEqual(params["id"], 18)
                return self.api_response(url, rows[1])
            day = params["start_date"]
            return self.api_response(url, {"hourly": {
                "time": [f"{day}T12:00"],
                "temperature_2m": [22],
                "precipitation_probability": [18],
            }, "current": {"temperature_2m": 24}})

        with patch.object(server.httpx, "get", provider):
            initial = self.client.post("/api/chat", json={"message": "Rampur", "mode": "live"}).json()
            self.assertEqual([item["id"] for item in initial["choices"]], [17, 18])
            picked = self.client.post("/api/chat", json={
                "message": "Rampur", "mode": "live", "selected_place_id": 18,
            }).json()
            self.assertEqual(picked["scope"]["city"], "Rampur, Himachal Pradesh")
            self.assertEqual(picked["forecast"]["current"]["temperature_2m"], 24)
            follow = self.client.post("/api/chat", json={
                "message": "Tomorrow?", "mode": "live", "previous": picked["scope"],
            }).json()
            self.assertEqual(follow["scope"]["place_id"], 18)
            self.assertEqual(follow["scope"]["day_offset"], 1)
            self.assertIsNone(follow["forecast"]["current"])

    def test_foreign_results_and_missing_places_do_not_generate_forecast(self):
        row = self.place_row(9, "London", "England", "GB")
        with patch.object(server.httpx, "get", return_value=self.api_response(
            "https://example.test/geocode", {"results": [row]}
        )):
            answer = self.client.post("/api/chat", json={"message": "London", "mode": "live"}).json()
        self.assertIn("No Indian location found", answer["message"])
        self.assertNotIn("forecast", answer)

    def test_hindi_and_qualified_place_parsing(self):
        for question, expected in (
            ("क्या मुंबई में आज बारिश होगी?", "मुंबई"),
            ("What's the weather in Rampur, Uttar Pradesh?", "Rampur, Uttar Pradesh"),
            ("Andaman and Nicobar Islands", "Andaman and Nicobar Islands"),
        ):
            call = server.built_in(server.Request(message=question, mode="live"))
            self.assertEqual(call.city, expected)

    def test_kolkata_with_typo_uses_known_location_without_geocoder(self):
        def provider(url, params, timeout):
            self.assertTrue(url.endswith("/forecast"))
            self.assertEqual((params["latitude"], params["longitude"]), (22.57, 88.36))
            day = params["start_date"]
            return self.api_response(url, {"hourly": {
                "time": [f"{day}T09:00", f"{day}T21:00"],
                "temperature_2m": [23.0, 19.0],
                "precipitation_probability": [10, 13],
            }})
        with patch.object(server.httpx, "get", provider):
            out = self.client.post("/api/chat", json={"message": "Kolkata tomarrow", "mode": "live"}).json()
        self.assertEqual(out["scope"]["city"], "Kolkata, West Bengal")
        self.assertEqual(out["scope"]["day_offset"], 1)
        self.assertEqual(out["forecast"]["temperature_max"], 23.0)

    def test_state_short_form_and_ambiguous_hour_show_regional_snapshots(self):
        def provider(url, params, timeout):
            self.assertTrue(url.endswith("/forecast"))
            day = params["start_date"]
            return self.api_response(url, {"hourly": {
                "time": [f"{day}T09:00", f"{day}T21:00"],
                "temperature_2m": [20.0, 15.0],
                "precipitation_probability": [5, 0],
            }})
        with patch.object(server.httpx, "get", provider):
            up = self.client.post("/api/chat", json={"message": "kl ka wealter in up", "mode": "live"}).json()
            rajasthan = self.client.post("/api/chat", json={
                "message": "aaj 9 bje ka weather in Rajasthan", "mode": "live",
            }).json()
        self.assertEqual((up["scope"]["city"], up["scope"]["day_offset"]), ("Uttar Pradesh", 1))
        self.assertEqual([loc["city"] for loc in up["forecast"]["locations"]], ["Lucknow", "Agra", "Varanasi"])
        self.assertEqual((rajasthan["scope"]["start"], rajasthan["scope"]["alternate_start"]), (540, 1260))
        self.assertEqual([loc["city"] for loc in rajasthan["forecast"]["locations"]], ["Jaipur", "Jodhpur", "Udaipur"])
        for loc in rajasthan["forecast"]["locations"]:
            f = loc["forecast"]
            self.assertEqual((f["temperature_max"], f["alternate"]["temperature_max"]), (20.0, 15.0))

    def test_explicit_pm_and_hindi_clock(self):
        for query, expected in (
            ("aaj 9 pm ka weather in Rajasthan", 1260),
            ("Rajasthan में आज रात 9 बजे मौसम", 1260),
            ("Kochi weather at 14:30", 840),
            ("Rajasthan today at 9 bje", 540),
        ):
            call = server.built_in(server.Request(message=query, mode="live"))
            self.assertEqual(call.start, expected, query)
            self.assertNotIn("bje", call.city)

    def test_geocoder_retries_and_ignores_bad_rows(self):
        valid = {**self.place_row(71, "Dharamshala", "Himachal Pradesh"), "admin2": None}
        with patch.object(server.httpx, "get", side_effect=[
            httpx.ConnectTimeout("test timeout"),
            self.api_response("https://example.test/search", {"results": [
                self.place_row(72, "Dharamshala", "Punjab", "PK"),
                {**valid, "latitude": None, "id": 73},
                valid,
            ]}),
        ]) as mocked:
            result = server.search_india("Dharamshala")
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual([place.label for place in result], ["Dharamshala, Himachal Pradesh"])

    def test_known_city_falls_back_when_location_service_times_out(self):
        def provider(url, params, timeout):
            if url.endswith("/search"):
                raise httpx.ReadTimeout("test timeout")
            day = params["start_date"]
            return self.api_response(url, {"hourly": {
                "time": [f"{day}T12:00"],
                "temperature_2m": [21],
                "precipitation_probability": [10],
            }})
        with patch.object(server.httpx, "get", provider):
            out = self.client.post("/api/chat", json={"message": "Pune tomorrow", "mode": "live"}).json()
        self.assertEqual(out["scope"]["city"], "Pune, Maharashtra")
        self.assertEqual(out["forecast"]["temperature_max"], 21)


if __name__ == "__main__":
    unittest.main()
