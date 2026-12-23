"""Offline regressions for job-alert mailbox and external link classification."""
import email
from email.policy import default
from html import escape
import socket
import unittest
from unittest.mock import patch

from src.collectors import email_ingestion


SENDERS = {
    "alerts@indeed.com": "indeed",
    "jobs-noreply@linkedin.com": "linkedin",
}
CONFIG = {"sources": [{"name": name, "sender": address} for address, name in SENDERS.items()]}


def _message(sender, body="", additional_headers=""):
    return (
        f"From: {sender}\r\n"
        f"{additional_headers}"
        "Date: Tue, 22 Dec 2026 12:00:00 +0000\r\n"
        "Content-Type: text/html; charset=utf-8\r\n\r\n"
        f"{body}"
    ).encode("utf-8")


def _indeed_card(url):
    return f'<div><a href="{escape(url, quote=True)}">Fixture Job</a><p>Fixture Company</p></div>'


def _linkedin_card(url):
    return f'<table><tr><td>Fixture Job</td><td><a href="{escape(url, quote=True)}">View</a></td></tr></table>'


class EmailIngestionTests(unittest.TestCase):
    def setUp(self):
        no_network = patch.object(socket.socket, "connect", side_effect=AssertionError("Offline test attempted network access"))
        no_network.start()
        self.addCleanup(no_network.stop)

    def test_from_header_routes_exact_configured_mailboxes(self):
        cases = [
            ('Indeed Alerts <alerts@indeed.com>', "indeed"),
            ('"LinkedIn Jobs" <JOBS-NOREPLY@LINKEDIN.COM>', "linkedin"),
            ("alerts@indeed.com.evil.example", None),
            ("other@indeed.com", None),
            ('"alerts@indeed.com" <unknown@evil.example>', None),
            ("jobs-noreply@linkedin.com.evil.example", None),
            ("alerts@indeed.com, unknown@evil.example", None),
            ("Job alerts: alerts@indeed.com;", None),
            ("<unclosed", None),
            ("", None),
        ]
        for address, expected in cases:
            with self.subTest(address=address):
                msg = email.message_from_bytes(_message(address), policy=default)
                self.assertEqual(email_ingestion._configured_provider(msg, SENDERS), expected)

        duplicate = email.message_from_bytes(
            _message("alerts@indeed.com", additional_headers="From: unknown@evil.example\r\n"),
            policy=default,
        )
        self.assertIsNone(email_ingestion._configured_provider(duplicate, SENDERS))

    def test_indeed_only_allows_https_on_provider_host(self):
        accepted = [
            "https://indeed.com/viewjob?jk=fixture",
            "https://ca.indeed.com/rc/clk?jk=fixture",
            "https://www.indeed.com:443/pagead/clk?jk=fixture",
        ]
        rejected = [
            "https://indeed.com.evil.example/viewjob?jk=fixture",
            "https://evil.example/indeed.com/clk?jk=fixture",
            "https://evil.example/clk?provider=indeed.com",
            "https://indeed.com@evil.example/clk?jk=fixture",
            "https://evil.example@indeed.com/clk?jk=fixture",
            "https://indeed.com:8443/viewjob?jk=fixture",
            "https://indeed.com:bad/viewjob?jk=fixture",
            "https://evil.example\\@indeed.com/clk?jk=fixture",
            "//indeed.com/viewjob?jk=fixture",
            "javascript:indeed.com",
            "http://indeed.com/viewjob?jk=fixture",
        ]
        for url in accepted:
            with self.subTest(url=url):
                postings = email_ingestion._parse_indeed_email(_indeed_card(url), "fixture-date")
                self.assertEqual([p["source_url"] for p in postings], [url])
        for url in rejected:
            with self.subTest(url=url):
                self.assertEqual(email_ingestion._parse_indeed_email(_indeed_card(url), "fixture-date"), [])

    def test_linkedin_requires_provider_origin_and_an_actual_numeric_job_path(self):
        accepted = [
            "https://www.linkedin.com/jobs/view/123?refId=fixture",
            "https://www.linkedin.com/comm/jobs/view/123/?trk=fixture",
        ]
        rejected = [
            "https://evil.example/linkedin.com/jobs/view/123",
            "https://linkedin.com.evil.example/jobs/view/123",
            "https://linkedin.com@evil.example/jobs/view/123",
            "https://www.linkedin.com/redirect?next=/jobs/view/123",
            "https://www.linkedin.com/jobs/view/123evil",
            "https://www.linkedin.com/jobs/view/123/extra",
        ]
        for url in accepted:
            with self.subTest(url=url):
                postings = email_ingestion._parse_linkedin_email(_linkedin_card(url), "fixture-date")
                self.assertEqual([p["source_url"] for p in postings], ["https://www.linkedin.com/jobs/view/123"])
        for url in rejected:
            with self.subTest(url=url):
                self.assertEqual(email_ingestion._parse_linkedin_email(_linkedin_card(url), "fixture-date"), [])

    def test_mocked_imap_drops_unconfigured_message_and_spoofed_card(self):
        messages = [
            _message("alerts@indeed.com", _indeed_card("https://ca.indeed.com/viewjob?jk=allowed")),
            _message('"alerts@indeed.com" <unknown@evil.example>', _indeed_card("https://indeed.com/viewjob?jk=spoofed")),
            _message("jobs-noreply@linkedin.com", _linkedin_card("https://evil.example/linkedin.com/jobs/view/123")),
            _message("jobs-noreply@linkedin.com", _linkedin_card("https://www.linkedin.com/comm/jobs/view/456")),
        ]
        with patch.object(email_ingestion.imaplib, "IMAP4_SSL") as constructor:
            mailbox = constructor.return_value
            mailbox.search.return_value = ("OK", [b"1 2 3 4"])
            mailbox.fetch.side_effect = [("OK", [(b"fixture", message)]) for message in messages]
            postings = email_ingestion.fetch(CONFIG, "fixture@example.invalid", "fake-password")
        self.assertEqual(
            [p["source_url"] for p in postings],
            ["https://ca.indeed.com/viewjob?jk=allowed", "https://www.linkedin.com/jobs/view/456"],
        )
        mailbox.logout.assert_called_once()


if __name__ == "__main__":
    unittest.main()
