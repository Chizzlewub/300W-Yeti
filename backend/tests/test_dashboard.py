import json
import os
import unittest
from unittest.mock import patch

import app as ticketing


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.client = ticketing.app.test_client()
        self.api_headers = {"X-API-Key": "test-ticketing-key"}
        self.tickets = [{
            "ticket_id": 7,
            "description": "Website loading slowly",
            "priority": "High",
            "status": "Open",
        }]
        self.summary = {
            "status": {"indicator": "minor", "description": "Minor Service Outage"},
            "incidents": [{
                "name": "Network latency <example>",
                "status": "investigating",
                "incident_updates": [{"body": "Upstream detail"}],
            }],
        }

        postgres = patch.object(ticketing, "connect_db").start()
        self.db = postgres.return_value.__enter__.return_value
        self.db.execute.return_value.fetchall.return_value = self.tickets
        self.https = patch.object(ticketing, "HTTPSConnection").start()
        self.connection = self.https.return_value
        self.upstream = self.connection.getresponse.return_value.__enter__.return_value
        self.upstream.status = 200
        self.upstream.read.return_value = json.dumps(self.summary).encode()
        patch.dict(os.environ, {"TICKETING_API_KEY": self.api_headers["X-API-Key"]}).start()
        self.addCleanup(patch.stopall)

    def test_html_shows_tickets_and_escaped_cloudflare_status(self):
        response = self.client.get("/tickets")

        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Website loading slowly", html)
        self.assertIn("Minor Service Outage", html)
        self.assertIn("Network latency &lt;example&gt; (investigating)", html)
        self.assertIn('id="ticket-search"', html)
        self.assertNotIn(self.api_headers["X-API-Key"], html)
        self.https.assert_called_once_with("www.cloudflarestatus.com", timeout=2)
        method, path = self.connection.request.call_args.args
        self.assertEqual((method, path), ("GET", "/api/v2/summary.json"))
        headers = self.connection.request.call_args.kwargs["headers"]
        self.assertNotIn("X-API-Key", headers)
        self.connection.close.assert_called_once()

    def test_json_combines_tickets_and_cloudflare_status(self):
        response = self.client.get("/api/dashboard", headers=self.api_headers)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.cache_control.no_store)
        self.assertEqual(response.get_json(), {
            "tickets": self.tickets,
            "cloudflare_status": {
                "available": True,
                "indicator": "minor",
                "description": "Minor Service Outage",
                "incidents": [{"name": "Network latency <example>", "status": "investigating"}],
            },
        })

    def test_json_routes_reject_missing_wrong_or_unconfigured_key(self):
        for path in ("/api/dashboard", "/api/tickets"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 401)
                self.assertEqual(self.client.get(path, headers={"X-API-Key": "wrong"}).status_code, 401)
                with patch.dict(os.environ, {"TICKETING_API_KEY": ""}):
                    self.assertEqual(self.client.get(path, headers=self.api_headers).status_code, 503)
        self.db.execute.assert_not_called()
        self.https.assert_not_called()

    def test_ticket_only_json_keeps_its_list_and_avoids_cloudflare(self):
        response = self.client.get("/api/tickets", headers=self.api_headers)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), self.tickets)
        self.https.assert_not_called()

    def test_upstream_failure_still_returns_tickets_in_both_formats(self):
        for status, body, error in (
            (200, b"", TimeoutError("timed out")),
            (503, b"", None),
            (200, b"invalid JSON", None),
            (200, b'{"status": null}', None),
        ):
            with self.subTest(status=status, body=body, error=error):
                self.upstream.status = status
                self.upstream.read.return_value = body
                self.upstream.read.side_effect = error

                html_response = self.client.get("/tickets")
                json_response = self.client.get("/api/dashboard", headers=self.api_headers)

                self.assertEqual(html_response.status_code, 200)
                self.assertIn("Website loading slowly", html_response.get_data(as_text=True))
                self.assertIn("Cloudflare status is temporarily unavailable.", html_response.get_data(as_text=True))
                self.assertEqual(json_response.status_code, 200)
                self.assertEqual(json_response.get_json()["tickets"], self.tickets)
                status_data = json_response.get_json()["cloudflare_status"]
                self.assertFalse(status_data["available"])
                self.assertIsNone(status_data["indicator"])
                self.assertIsNone(status_data["incidents"])

    def test_ticket_submission_still_inserts_and_redirects(self):
        response = self.client.post(
            "/tickets", data={"description": " New support request ", "priority": "Low"},
        )

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/tickets?submitted=1")
        self.db.execute.assert_called_once_with(
            "INSERT INTO tickets (description, priority, status) VALUES (%s, %s, %s)",
            ("New support request", "Low", "Open"),
        )
        self.https.assert_not_called()


if __name__ == "__main__":
    unittest.main()
