"""순수 로직 테스트. selenium 설치 없이 돌아간다.

실행: python -m unittest discover -s tests
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main


class AlreadyProposedTest(unittest.TestCase):
    def test_skips_proposed_and_consulting_cards(self):
        self.assertTrue(main.is_already_proposed("고2 수학 제안함"))
        self.assertTrue(main.is_already_proposed("중3 나와 상담중"))

    def test_empty_status_does_not_raise(self):
        # 2024년 버전은 상태 요소가 0개면 status[-1]에서 죽었다.
        self.assertFalse(main.is_already_proposed(""))
        self.assertFalse(main.is_already_proposed("고1 수학 비대면 희망"))


class FingerprintTest(unittest.TestCase):
    def test_href_takes_priority_and_is_stable(self):
        first = main.card_fingerprint("https://kimstudy.com/tutee/1", "고2")
        second = main.card_fingerprint("https://kimstudy.com/tutee/1", "다른 문구")
        self.assertEqual(first, second)

    def test_text_whitespace_is_normalized(self):
        first = main.card_fingerprint(None, "고2  수학\n비대면")
        second = main.card_fingerprint(None, "고2 수학 비대면")
        self.assertEqual(first, second)


class SentLogTest(unittest.TestCase):
    def test_round_trip_and_broken_lines_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sent_log.jsonl"
            main.append_sent_record(path, "abc123", "sent")
            with path.open("a", encoding="utf-8") as handle:
                handle.write("깨진 줄\n")
            self.assertEqual(main.load_sent_fingerprints(path), {"abc123"})

    def test_missing_file_returns_empty_set(self):
        self.assertEqual(
            main.load_sent_fingerprints(Path("/nonexistent/sent.jsonl")), set()
        )


class ParseArgsTest(unittest.TestCase):
    def test_defaults_send_for_real_with_limits(self):
        config = main.parse_args([])
        self.assertFalse(config.dry_run)
        self.assertEqual(config.max_sends, 20)
        self.assertFalse(config.infinite)
        self.assertEqual(config.subject, "수학")

    def test_background_is_headless(self):
        self.assertTrue(main.parse_args(["--background"]).headless)
        self.assertFalse(main.parse_args([]).headless)

    def test_check_site_is_parsed(self):
        self.assertTrue(main.parse_args(["--check-site"]).check_site)
        self.assertFalse(main.parse_args([]).check_site)

    def test_infinite_loop_is_parsed(self):
        config = main.parse_args(["--infinite"])
        self.assertTrue(config.infinite)
        self.assertEqual(config.max_sends, 0)
        self.assertEqual(config.max_pages, 0)
        self.assertEqual(
            main.parse_args(["--max-sends", "0"]).max_sends, 0
        )

    def test_dry_run_and_limits_are_parsed(self):
        config = main.parse_args(["--dry-run", "--max-sends", "1", "--yes"])
        self.assertTrue(config.dry_run)
        self.assertEqual(config.max_sends, 1)
        self.assertTrue(config.assume_yes)


class SelectorsTest(unittest.TestCase):
    def test_every_step_has_candidates(self):
        for step, candidates in main.SELECTORS.items():
            self.assertTrue(candidates, step)
            for kind, value in candidates:
                self.assertIn(kind, ("xpath", "css"))
                self.assertTrue(value.strip())

    def test_no_hardcoded_phone_or_driver_path(self):
        source = Path(main.__file__).read_text(encoding="utf-8")
        self.assertNotIn("PHONE_NUM", source)
        self.assertNotIn("drivers/chromedriver", source)
        self.assertNotIn("/Users/", source)


class SafePaymentTest(unittest.TestCase):
    def test_safe_payment_cards_are_skipped(self):
        self.assertTrue(main.requests_safe_payment("고2 수학 안전결제 요청"))
        self.assertTrue(main.requests_safe_payment("중3 수학 안심결제 희망"))
        self.assertTrue(main.is_skipped_card("고1 수학 안심결제"))
        self.assertFalse(main.requests_safe_payment("고1 수학 화상 희망"))
        self.assertFalse(main.is_skipped_card("고1 수학 화상 희망"))


class CheckedAttrsTest(unittest.TestCase):
    def test_checked_signals(self):
        self.assertTrue(main.attrs_indicate_checked({"aria-checked": "true"}))
        self.assertTrue(main.attrs_indicate_checked({"aria-pressed": "true"}))
        self.assertTrue(main.attrs_indicate_checked({"checked": ""}))
        self.assertTrue(main.attrs_indicate_checked({"data-state": "checked"}))
        self.assertTrue(
            main.attrs_indicate_checked({"class": "chip selected"})
        )

    def test_unchecked_signals(self):
        self.assertFalse(main.attrs_indicate_checked({}))
        self.assertFalse(
            main.attrs_indicate_checked({"aria-checked": "false"})
        )
        self.assertFalse(
            main.attrs_indicate_checked({"class": "chip border-gray-200"})
        )
        self.assertFalse(
            main.attrs_indicate_checked({"data-state": "unchecked"})
        )


if __name__ == "__main__":
    unittest.main()
