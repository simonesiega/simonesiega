import io
import json
import unittest
from contextlib import redirect_stderr
from datetime import UTC, date, datetime
from http.client import IncompleteRead
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import URLError

from scripts import update_npm_downloads as updater

PACKAGE = "@simonesiega/codex-limits"
START = date(2026, 7, 8)
END = date(2026, 12, 17)
OPEN = "<!-- codex-downloads:start -->"
CLOSE = "<!-- codex-downloads:end -->"
LINK = f"[4K+ npm downloads](https://www.npmjs.com/package/{PACKAGE})"
README = (
    "# Hey, I'm Simone 👋\r\n\r\n"
    f"- npm: {OPEN}{LINK}{CLOSE}.\r\n"
    "- 4K+ elsewhere\r\n"
)
UPDATED = README.replace("[4K+ npm downloads]", "[4.1K+ npm downloads]")


def response(downloads: int, start: date = START, end: date = END) -> bytes:
    return json.dumps(
        {
            "downloads": downloads,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "package": PACKAGE,
        }
    ).encode("utf-8")


class FormatTests(unittest.TestCase):
    def test_examples_and_truncation_boundaries(self) -> None:
        for total, expected in (
            (0, "0"), (999, "999"), (1_000, "1K+"), (4_099, "4K+"),
            (4_100, "4.1K+"), (4_199, "4.1K+"), (5_000, "5K+"),
            (12_500, "12.5K+"), (999_999, "999.9K+"), (1_000_000, "1M+"),
            (1_099_999, "1M+"), (1_299_999, "1.2M+"),
        ):
            with self.subTest(total=total):
                self.assertEqual(updater.format_downloads(total), expected)

    def test_invalid_totals(self) -> None:
        for total in (-1, 1.5, True, None, "1000"):
            with self.subTest(total=total), self.assertRaises(ValueError):
                updater.format_downloads(total)


class NpmTests(unittest.TestCase):
    def test_parses_a_valid_point_response(self) -> None:
        total = updater.parse_downloads(response(4088), START, END)
        self.assertEqual(total, 4088)

    def test_rejects_bad_or_incomplete_responses(self) -> None:
        valid = json.loads(response(4088))
        missing = dict(valid)
        del missing["downloads"]
        payloads = [b"", b"{", b"\xff", b"[]", json.dumps(missing).encode()]
        for extra in (
            {"error": "invalid date"}, {"downloads": -1}, {"downloads": 4.1},
            {"downloads": None}, {"downloads": True}, {"downloads": "4088"},
            {"package": "other-package"}, {"start": "2026-07-09"},
            {"end": "2026-12-16"},
        ):
            payloads.append(json.dumps(valid | extra).encode())
        for payload in payloads:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                updater.parse_downloads(payload, START, END)

    def test_sums_contiguous_ranges_past_npm_limit(self) -> None:
        first_end = date(2027, 7, 7)
        second_start = date(2027, 7, 8)
        second_end = date(2028, 2, 1)
        replies = [
            io.BytesIO(response(9_000, START, first_end)),
            io.BytesIO(response(3_500, second_start, second_end)),
        ]
        with patch.object(updater, "urlopen", side_effect=replies) as request:
            self.assertEqual(updater.fetch_downloads(second_end), 12_500)
        urls = [call.args[0] for call in request.call_args_list]
        ranges = [url.split("/point/")[1] for url in urls]
        self.assertEqual(
            ranges,
            [
                f"{START}:{first_end}/{PACKAGE}",
                f"{second_start}:{second_end}/{PACKAGE}",
            ],
        )


class ReadmeTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "README.md"
        self.path.write_bytes(README.encode("utf-8"))

    def test_updates_only_the_count_preserving_all_other_bytes(self) -> None:
        self.assertTrue(updater.update_readme(self.path, 4199))
        self.assertEqual(self.path.read_bytes(), UPDATED.encode("utf-8"))

    def test_does_not_open_a_temporary_file_when_unchanged(self) -> None:
        with patch.object(updater, "NamedTemporaryFile") as temporary_file:
            self.assertFalse(updater.update_readme(self.path, 4088))
        temporary_file.assert_not_called()
        self.assertEqual(self.path.read_bytes(), README.encode("utf-8"))

    def test_rejects_bad_markers_and_links_without_writing(self) -> None:
        for readme in (
            README.replace(OPEN, ""), README.replace(CLOSE, ""), README + OPEN,
            README + CLOSE, f"{CLOSE}{LINK}{OPEN}", README.replace(LINK, ""),
            README.replace("www.npmjs.com", "example.com"),
            README.replace("4K+ npm", "4.0K+ npm"),
        ):
            with self.subTest(readme=readme):
                original = readme.encode("utf-8")
                self.path.write_bytes(original)
                with self.assertRaises(ValueError):
                    updater.update_readme(self.path, 4199)
                self.assertEqual(self.path.read_bytes(), original)

    def test_rejects_a_total_below_the_published_lower_bound(self) -> None:
        with self.assertRaisesRegex(ValueError, "below the published 4K"):
            updater.update_readme(self.path, 3999)
        self.assertEqual(self.path.read_bytes(), README.encode("utf-8"))

    def test_replacement_failure_preserves_readme_and_cleans_up(self) -> None:
        error = OSError("file is locked")
        with patch.object(Path, "replace", side_effect=error):
            with self.assertRaisesRegex(OSError, "file is locked"):
                updater.update_readme(self.path, 4199)
        self.assertEqual(self.path.read_bytes(), README.encode("utf-8"))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_main_succeeds_and_is_idempotent_with_mocked_network(self) -> None:
        request = [io.BytesIO(response(4199)), io.BytesIO(response(4199))]
        with (
            patch.object(updater, "datetime") as clock,
            patch.object(updater, "urlopen", side_effect=request),
        ):
            clock.now.return_value = datetime(2026, 12, 18, tzinfo=UTC)
            self.assertEqual(updater.main(self.path), 0)
            self.assertEqual(self.path.read_bytes(), UPDATED.encode("utf-8"))
            with patch.object(updater, "NamedTemporaryFile") as temporary_file:
                self.assertEqual(updater.main(self.path), 0)
            temporary_file.assert_not_called()

    def test_main_preserves_readme_on_network_or_input_error(self) -> None:
        original = self.path.read_bytes()
        error_response = io.BytesIO(b'{"error":"not found"}')
        for result, message in (
            (URLError("offline"), "offline"),
            (IncompleteRead(b"{"), "IncompleteRead"),
            (error_response, "Invalid npm download data"),
        ):
            with (
                self.subTest(message=message),
                patch.object(updater, "datetime") as clock,
                patch.object(updater, "urlopen", side_effect=[result]),
                redirect_stderr(io.StringIO()) as stderr,
            ):
                clock.now.return_value = datetime(2026, 12, 18, tzinfo=UTC)
                self.assertEqual(updater.main(self.path), 1)
                self.assertIn(message, stderr.getvalue())
                self.assertEqual(self.path.read_bytes(), original)
