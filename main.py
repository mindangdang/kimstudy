#!/usr/bin/env python3
"""김과외 학생 목록에서 저장된 지원서를 제안하는 Selenium 자동화.

2024년 ``revised_main.py``를 현대화한 버전이다.

- Selenium Manager가 ChromeDriver를 자동으로 맞추므로 드라이버 경로를
  하드코딩하지 않는다 (``webdriver-manager`` 불필요).
- 전화번호를 코드에 넣지 않는다. 로그인은 브라우저에서 직접 하고,
  세션은 로컬 Chrome 프로필 디렉터리에만 남는다.
- 셀렉터는 화면 문구 기반을 먼저 시도하고, 2024년 절대 XPath는
  마지막 fallback으로만 쓴다. 사이트 구조가 바뀌면 ``SELECTORS``만
  고치면 된다.
- 무한 루프 대신 최대 전송 건수·최대 페이지·전송 간격·연속 실패
  상한이 있고, 전송 기록(카드 내용 해시만)을 ``sent_log.jsonl``에
  남겨 재실행 시 중복 제안을 피한다.
- 단계가 실패하면 ``logs/``에 스크린샷·페이지 소스·보이는 버튼
  문구를 저장한다. 개인정보가 담길 수 있으니 공유하지 말 것.

기본 동작은 실제 전송이다. 먼저 1건만 보내보려면::

    python main.py --max-sends 1

전송 직전에서 멈추는 점검 모드::

    python main.py --dry-run --max-sends 3
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

BASE_URL = "https://kimstudy.com/"
SCRIPT_DIR = Path(__file__).resolve().parent

# 이미 제안했거나 상담 중인 학생 카드에 붙는 상태 문구.
SKIP_STATUS_TEXTS = ("제안함", "나와 상담중", "상담중", "제안 완료", "제안완료")

# 안전결제(사이트 표기는 안심결제)를 요청하는 학생은 제외한다.
SAFE_PAYMENT_TEXTS = ("안전결제", "안심결제")
# 상세 화면에서 안전결제 요청/동의가 드러나는 문구. 일반 안내 배너와
# 구분하기 위해 요청·희망·동의가 붙은 형태만 본다.
SAFE_PAYMENT_REQUEST_TEXTS = tuple(
    f"{term} {suffix}"
    for term in SAFE_PAYMENT_TEXTS
    for suffix in ("요청", "희망", "동의", "필수")
)


Selector = tuple[str, str]  # ("xpath" | "css", value)


def _text_xpath(text: str) -> Selector:
    """정확히 그 문구를 가진 가장 안쪽 요소를 찾는 XPath."""
    return ("xpath", f"//*[normalize-space(text())='{text}']")


def _button_xpath(text: str) -> Selector:
    return ("xpath", f"//button[contains(normalize-space(.), '{text}')]")


def _text_candidates(*texts: str) -> list[Selector]:
    candidates: list[Selector] = []
    for text in texts:
        candidates.append(_text_xpath(text))
        candidates.append(_button_xpath(text))
    return candidates


# 화면 문구 기반 셀렉터를 먼저, 2024년 절대 XPath를 마지막에 둔다.
SELECTORS: dict[str, list[Selector]] = {
    "student_list_menu": [
        *_text_candidates("과외 학생 찾기", "학생 찾기", "학생찾기"),
        ("xpath", '//*[@id="/tutee/list"]/span'),
        ("css", "a[href*='/tutee/list']"),
    ],
    "login_button": _text_candidates("로그인/회원가입", "로그인"),
    "next_page": [
        ("css", "button[aria-label*='다음'], a[aria-label*='다음']"),
        *_text_candidates("다음 페이지", "다음", "›", ">"),
        ("css", "[class*='pagination'] button:last-of-type, "
                "[class*='Pagination'] button:last-of-type"),
        ("xpath", '//*[@id="__next"]/div/div/div[2]/div[2]/div[3]/div/div[2]/div/div[2]/div[2]/div[2]/img[2]'),
    ],
    "request_tutoring": [
        ("xpath", '//span[text()="과외 제안하기"]'),
        *_text_candidates("과외 제안하기", "제안하기", "과외 제안", "제안 보내기"),
    ],
    "detail_next": [
        *_text_candidates("다음", "완료"),
        ("xpath", '//*[@id="__next"]/div/div/div[2]/div[2]/div[3]/div/div[2]/div[2]/div/div/div[3]/div/button[2]'),
    ],
    "recent_application": _text_candidates(
        "최근 보낸 제안서 그대로 불러오기",
        "최근 보낸 제안서 불러오기",
        "최근 제안서 그대로 불러오기",
        "최근 보낸 제안서",
        "그대로 불러오기",
    ),
    "find_application": [
        *_text_candidates("내 지원서", "저장된 지원서", "지원서 불러오기", "지원서 찾기",
                          "내 제안서", "저장된 제안서", "제안서 불러오기", "불러오기", "지원서"),
        ("xpath", '//*[@id="__next"]/div/div/div[2]/div[2]/div[3]/div/div[2]/div/div[2]/div[3]/div[1]/button'),
    ],
    "application_bookmark": [
        ("xpath", '//*[@id="__next"]/div/div/div[2]/div[2]/div[3]/div/div[2]/div[2]/div/div[2]/div/div[1]/div/button[2]'),
    ],
    "application_item": [
        ("xpath", '//*[@id="__next"]/div/div/div[2]/div[2]/div[3]/div/div[2]/div[2]/div/div[2]/div/div[2]/div/div/div[1]/div'),
    ],
    "send_button": [
        *_text_candidates("제안 보내기", "제안서 보내기", "지원서 보내기", "보내기",
                          "전송하기", "전송", "제안하기"),
        ("xpath", '//*[@id="__next"]/div/div/div[2]/div[2]/div[3]/div/div[2]/div/div[2]/div[1]/div[2]/button[2]'),
    ],
    "okay_button": [
        *_text_candidates("확인", "완료", "닫기"),
        ("xpath", '//*[@id="__next"]/div/div/div[2]/div[2]/div[3]/div/div[2]/div[2]/div/div/div[2]/button'),
    ],
    "back_to_list": [
        *_text_candidates("목록으로 돌아가기", "학생 목록", "목록으로", "목록"),
        ("xpath", '//*[@id="__next"]/div/div/div[2]/div[2]/div[2]/div/div/div/button[1]'),
    ],
}

# 학생 카드 후보. 첫 번째로 비어 있지 않은 결과를 쓴다.
CARD_SELECTORS: list[Selector] = [
    # 현재 학생 카드: cursor-pointer + bg-white (2026-12-21 실측)
    ("css", "div.cursor-pointer[class*='bg-white']"),
    ("css", ".grid-cols-3 div .bg-white"),
    ("css", "a[href*='/tutee/']"),
    ("css", "[data-testid*='tutee'], [data-testid*='student']"),
]

DETAIL_SUBJECT_CSS = (".detail-category-button, "
                      "[class*='category-button'], "
                      "[class*='subject-chip'], [class*='subject-button']")


class SelectorNotFoundError(RuntimeError):
    """어떤 후보 셀렉터로도 요소를 찾지 못했을 때."""


class SkipStudentError(RuntimeError):
    """이 학생은 제안 대상이 아니라 건너뛴다 (실패로 세지 않음)."""


class UncertainSendError(RuntimeError):
    """전송 버튼은 눌렀지만 완료 확인을 못 했을 때. 중복 방지를 위해
    전송된 것으로 간주하고 기록한다."""


@dataclass(frozen=True)
class Config:
    max_sends: int = 20
    max_pages: int = 20
    delay_seconds: float = 3.0
    timeout_seconds: float = 15.0
    subject: str = "수학"
    profile_dir: Path = SCRIPT_DIR / ".chrome-profile"
    log_dir: Path = SCRIPT_DIR / "logs"
    sent_log_path: Path = SCRIPT_DIR / "sent_log.jsonl"
    headless: bool = False
    dry_run: bool = False
    check_site: bool = False
    chrome_binary: Path | None = None
    ignore_certificate_errors: bool = False
    block_images: bool = False
    infinite: bool = False
    cycle_delay_seconds: float = 60.0
    assume_yes: bool = False
    max_consecutive_failures: int = 3


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def requests_safe_payment(text: str) -> bool:
    """카드 문구에 안전결제/안심결제가 있으면 True."""
    normalized = normalize_text(text)
    return any(term in normalized for term in SAFE_PAYMENT_TEXTS)


def is_skipped_card(card_text: str) -> bool:
    """제안 대상에서 제외할 카드인지 (제안함/상담중/안전결제 요청)."""
    return is_already_proposed(card_text) or requests_safe_payment(card_text)


CHECKED_CLASS_TOKENS = {"active", "selected", "checked", "on",
                        "is-active", "is-selected"}
CHECKED_STATE_VALUES = {"checked", "active", "selected", "true", "on"}


def attrs_indicate_checked(attrs: dict) -> bool:
    """요소 속성만으로 체크/선택 상태인지 판정한다."""
    if attrs.get("aria-checked") == "true":
        return True
    if attrs.get("aria-pressed") == "true":
        return True
    if attrs.get("checked") is not None:
        return True
    for key in ("data-state", "data-checked", "data-selected"):
        if (attrs.get(key) or "").lower() in CHECKED_STATE_VALUES:
            return True
    class_tokens = set((attrs.get("class") or "").split())
    return bool(class_tokens & CHECKED_CLASS_TOKENS)


def is_already_proposed(card_text: str) -> bool:
    """카드 문구에 제안/상담 상태가 있으면 True. 상태 요소가 없어도
    (빈 문자열) 예외 없이 False를 돌려준다."""
    normalized = normalize_text(card_text)
    return any(status in normalized for status in SKIP_STATUS_TEXTS)


def card_fingerprint(href: str | None, card_text: str) -> str:
    """중복 방지용 식별자. 학생 정보 원문은 저장하지 않고 해시만 남긴다."""
    basis = (href or "").strip() or normalize_text(card_text)
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def load_sent_fingerprints(path: Path) -> set[str]:
    if not path.exists():
        return set()
    fingerprints: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        value = record.get("fingerprint")
        if isinstance(value, str):
            fingerprints.add(value)
    return fingerprints


def append_sent_record(path: Path, fingerprint: str, status: str) -> None:
    record = {
        "fingerprint": fingerprint,
        "status": status,
        "at": datetime.now(timezone.utc).isoformat(),
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _non_negative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("0 이상이어야 합니다 (0 = 무제한)")
    return number


def _non_negative_float(value: str) -> float:
    number = float(value)
    if number < 0:
        raise argparse.ArgumentTypeError("0 이상이어야 합니다")
    return number


def parse_args(argv: Sequence[str] | None = None) -> Config:
    parser = argparse.ArgumentParser(
        description="김과외 학생 목록에서 저장된 지원서를 제안합니다 (기본: 실제 전송)."
    )
    parser.add_argument("--max-sends", type=_non_negative_int, default=20,
                        help="이번 실행에서 보낼 최대 건수 (기본 20, 0 = 무제한)")
    parser.add_argument("--max-pages", type=_non_negative_int, default=20,
                        help="한 바퀴에서 탐색할 최대 페이지 수 (기본 20, 0 = 무제한)")
    parser.add_argument("--infinite", action="store_true",
                        help="무한 반복: 건수·페이지 제한 없이 마지막 페이지에서 "
                             "첫 페이지로 돌아가 계속 제안 (Ctrl+C로 중단)")
    parser.add_argument("--cycle-delay-seconds", type=_non_negative_float,
                        default=60.0,
                        help="무한 반복에서 한 바퀴를 마친 뒤 쉬는 시간(초) (기본 60)")
    parser.add_argument("--delay-seconds", type=_non_negative_float, default=3.0,
                        help="전송 사이 대기 시간(초) (기본 3)")
    parser.add_argument("--subject", default="수학",
                        help="제안 팝업에서 선택할 과목 문구 (기본: 수학). "
                             "필터는 사이트 설정을 그대로 유지한다")
    parser.add_argument("--profile-dir", type=Path,
                        default=SCRIPT_DIR / ".chrome-profile",
                        help="로그인 세션을 유지할 Chrome 프로필 디렉터리")
    parser.add_argument("--background", action="store_true",
                        help="창 없이 백그라운드 실행 (다른 화면을 뺏지 않음, "
                             "로그인 세션이 이미 있을 때만)")
    parser.add_argument("--headless", action="store_true",
                        help="브라우저 창 없이 실행 (로그인 세션이 이미 있을 때만)")
    parser.add_argument("--dry-run", action="store_true",
                        help="전송 버튼 직전에서 멈추고 실제로 보내지 않음")
    parser.add_argument("--check-site", action="store_true",
                        help="로그인·전송 없이 현재 사이트 공개 흐름만 점검")
    parser.add_argument("--chrome-binary", type=Path, default=None,
                        help="사용할 Chrome 실행 파일 경로 (기본: 자동 탐색)")
    parser.add_argument("--ignore-certificate-errors", action="store_true",
                        help="인증서 오류 무시 (프록시 환경 점검용, 평소에는 끄기)")
    parser.add_argument("--block-images", action="store_true",
                        help="이미지를 불러오지 않음 (느린 네트워크에서 가속)")
    parser.add_argument("--yes", action="store_true",
                        help="실제 전송 확인 프롬프트를 건너뜀")
    args = parser.parse_args(argv)
    if args.infinite:
        args.max_sends = 0
        args.max_pages = 0
    return Config(
        max_sends=args.max_sends,
        max_pages=args.max_pages,
        delay_seconds=args.delay_seconds,
        subject=args.subject,
        profile_dir=args.profile_dir,
        headless=args.headless or args.background,
        dry_run=args.dry_run,
        check_site=args.check_site,
        chrome_binary=args.chrome_binary,
        ignore_certificate_errors=args.ignore_certificate_errors,
        block_images=args.block_images,
        infinite=args.infinite,
        cycle_delay_seconds=args.cycle_delay_seconds,
        assume_yes=args.yes,
    )


class KimstudyTutoring:
    """Selenium 드라이버를 감싼 자동화 본체. selenium import는 실행
    시점까지 미뤄서, 순수 로직 테스트는 selenium 없이도 돌아간다."""

    def __init__(self, config: Config, logger: logging.Logger) -> None:
        self.config = config
        self.logger = logger
        self.driver: Any = None
        self._by: dict[str, Any] = {}
        self._exceptions: Any = None
        self.list_url: str | None = None
        self.sent_fingerprints = load_sent_fingerprints(config.sent_log_path)
        self.attempted_fingerprints: set[str] = set()

    # -- 드라이버 -----------------------------------------------------

    def start(self) -> None:
        try:
            from selenium import webdriver
            from selenium.common import exceptions as selenium_exceptions
            from selenium.webdriver.chrome.options import Options
            from selenium.webdriver.common.by import By
        except ImportError as error:
            raise SystemExit(
                "selenium이 설치되어 있지 않습니다. "
                "`pip install -r requirements.txt`를 먼저 실행하세요."
            ) from error

        self._exceptions = selenium_exceptions
        self._by = {"xpath": By.XPATH, "css": By.CSS_SELECTOR}

        options = Options()
        if self.config.chrome_binary is not None:
            options.binary_location = str(self.config.chrome_binary)
        self.config.profile_dir.mkdir(parents=True, exist_ok=True)
        options.add_argument(f"--user-data-dir={self.config.profile_dir}")
        options.add_argument("--window-size=1920,1080")
        options.add_argument("--disable-gpu")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        if self.config.headless:
            options.add_argument("--headless=new")
        if self.config.ignore_certificate_errors:
            options.add_argument("--ignore-certificate-errors")
        if self.config.block_images:
            options.add_experimental_option(
                "prefs",
                {"profile.managed_default_content_settings.images": 2},
            )
        proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
        if proxy:
            # Chrome은 --proxy-server의 userinfo를 거부하므로 떼어낸다.
            # 인증이 필요한 프록시는 인증을 대신 붙여주는 로컬
            # 포워더를 거쳐야 한다.
            from urllib.parse import urlsplit, urlunsplit

            parts = urlsplit(proxy)
            if parts.hostname:
                host = parts.hostname
                if parts.port:
                    host = f"{host}:{parts.port}"
                proxy = urlunsplit((parts.scheme or "http", host, "", "", ""))
            options.add_argument(f"--proxy-server={proxy}")
        # 페이지 전체 로딩을 기다리지 않는다. 이후 단계마다 요소가
        # 나타날 때까지 직접 기다리므로 eager로 충분하고, 느린
        # 네트워크에서 driver.get이 통째로 타임아웃나는 것을 막는다.
        options.page_load_strategy = "eager"
        # Selenium Manager가 설치된 Chrome에 맞는 드라이버를 자동으로
        # 받아오므로 Service 경로를 지정하지 않는다.
        self.driver = webdriver.Chrome(options=options)
        self.driver.set_page_load_timeout(60)
        try:
            self.driver.get(BASE_URL)
        except selenium_exceptions.TimeoutException:
            self.logger.warning(
                "홈페이지 로딩이 느려 타임아웃됐지만, 화면 요소 기준으로 계속합니다."
            )

    def close(self) -> None:
        if self.driver is not None:
            try:
                self.driver.quit()
            except Exception:  # 종료 실패는 무시한다
                pass
            self.driver = None

    # -- 요소 찾기/클릭 ----------------------------------------------

    def _find_visible(self, candidates: Iterable[Selector]) -> Any | None:
        for kind, value in candidates:
            try:
                elements = self.driver.find_elements(self._by[kind], value)
            except self._exceptions.TimeoutException:
                # 렌더러가 바쁘면 후보마다 60초씩 막히므로 바로 포기하고
                # wait_for의 다음 폴링에서 다시 시도한다.
                return None
            except self._exceptions.WebDriverException:
                continue
            for element in elements:
                try:
                    if element.is_displayed() and element.is_enabled():
                        return element
                except self._exceptions.WebDriverException:
                    continue
        return None

    def wait_for(self, description: str, candidates: list[Selector],
                 timeout: float | None = None) -> Any:
        deadline = time.monotonic() + (
            self.config.timeout_seconds if timeout is None else timeout
        )
        while True:
            self._accept_alert_if_present()
            element = self._find_visible(candidates)
            if element is not None:
                return element
            if time.monotonic() >= deadline:
                self._save_diagnostics(description)
                raise SelectorNotFoundError(
                    f"'{description}' 요소를 찾지 못했습니다. "
                    f"logs/ 진단 파일을 보고 SELECTORS를 확인하세요."
                )
            time.sleep(0.25)

    def try_wait_for(self, candidates: list[Selector],
                     timeout: float = 3.0) -> Any | None:
        deadline = time.monotonic() + timeout
        while True:
            element = self._find_visible(candidates)
            if element is not None:
                return element
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.25)

    def click_element(self, element: Any) -> None:
        try:
            self.driver.execute_script(
                "arguments[0].scrollIntoView({block: 'center'});", element
            )
        except self._exceptions.WebDriverException:
            pass
        time.sleep(0.1)
        try:
            element.click()
        except (self._exceptions.ElementClickInterceptedException,
                self._exceptions.ElementNotInteractableException):
            self.driver.execute_script("arguments[0].click();", element)
        except self._exceptions.TimeoutException:
            # 클릭으로 페이지 이동이 시작됐는데 렌더러 응답이 늦는 경우.
            # 다음 단계의 요소 대기가 결과를 판단한다.
            self.logger.warning("클릭 후 페이지 응답이 늦습니다. 계속 진행합니다.")

    def click(self, description: str, candidates: list[Selector],
              timeout: float | None = None) -> None:
        self.click_element(self.wait_for(description, candidates, timeout))

    def click_optional(self, description: str, candidates: list[Selector],
                       timeout: float = 3.0) -> bool:
        element = self.try_wait_for(candidates, timeout)
        if element is None:
            self.logger.info("선택 단계 건너뜀: %s", description)
            return False
        self.click_element(element)
        return True

    def _accept_alert_if_present(self) -> None:
        try:
            alert = self.driver.switch_to.alert
            text = alert.text
            alert.accept()
            self.logger.info("alert 확인: %s", text)
        except self._exceptions.NoAlertPresentException:
            pass
        except self._exceptions.WebDriverException:
            pass

    def _save_diagnostics(self, description: str) -> None:
        try:
            self.config.log_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            safe = re.sub(r"[^0-9A-Za-z가-힣]+", "-", description).strip("-")
            prefix = self.config.log_dir / f"failure-{stamp}-{safe}"
            self.driver.save_screenshot(str(prefix) + ".png")
            Path(str(prefix) + ".html").write_text(
                self.driver.page_source, encoding="utf-8"
            )
            buttons = []
            for element in self.driver.find_elements(
                self._by["css"], "button, a, [role='button']"
            ):
                try:
                    text = normalize_text(element.text)
                except self._exceptions.WebDriverException:
                    continue
                if text:
                    buttons.append(text)
            Path(str(prefix) + "-buttons.txt").write_text(
                "\n".join(dict.fromkeys(buttons)), encoding="utf-8"
            )
            self.logger.warning("진단 파일 저장: %s*", prefix)
        except Exception as error:  # 진단 실패가 본 작업을 막으면 안 된다
            self.logger.warning("진단 파일 저장 실패: %s", error)

    # -- 로그인/필터 --------------------------------------------------

    def ensure_logged_in(self) -> None:
        """세션이 없으면 브라우저에서 직접 로그인할 때까지 기다린다.
        전화번호·인증번호는 코드가 다루지 않는다.

        학생 목록은 로그인 없이도 보이므로, 메뉴 유무가 아니라
        '로그인/회원가입' 버튼 유무로 로그인 상태를 판단한다."""
        if not self.try_wait_for(SELECTORS["login_button"], timeout=5):
            return
        if self.config.headless:
            raise SystemExit(
                "로그인 세션이 없습니다. --headless 없이 한 번 실행해서 "
                "브라우저에서 직접 로그인한 뒤 다시 실행하세요."
            )
        for _ in range(3):
            print("브라우저에서 김과외에 직접 로그인해 주세요.")
            input("로그인이 끝나면 Enter를 누르세요: ")
            self.driver.get(BASE_URL)
            if not self.try_wait_for(SELECTORS["login_button"], timeout=5):
                return
            print("아직 로그인 상태가 아닙니다. 다시 확인해 주세요.")
        raise SystemExit("로그인을 확인하지 못해 중단합니다.")

    def _element_checked(self, element: Any) -> bool:
        """요소 자신과 부모의 속성, 내부 체크박스로 선택 상태를 본다."""
        candidates = [element]
        try:
            parents = element.find_elements(
                self._by["xpath"], "./ancestor::*[position()<=2]"
            )
            candidates.extend(parents[-2:])
        except self._exceptions.WebDriverException:
            pass
        for candidate in candidates:
            try:
                attrs = {
                    name: candidate.get_attribute(name)
                    for name in ("aria-checked", "aria-pressed", "checked",
                                 "data-state", "data-checked",
                                 "data-selected", "class")
                }
                if attrs_indicate_checked(attrs):
                    return True
                inputs = candidate.find_elements(
                    self._by["css"],
                    "input[type='checkbox'], input[type='radio']",
                )
                if any(box.is_selected() for box in inputs):
                    return True
            except self._exceptions.WebDriverException:
                continue
        return False

    def open_student_list(self) -> None:
        """학생 목록으로 이동한다. 필터·정렬은 사이트가 최신 설정을
        유지하므로 코드가 건드리지 않는다."""
        self.click("과외 학생 찾기 메뉴", SELECTORS["student_list_menu"])
        time.sleep(1)
        self.list_url = self.driver.current_url
        self.logger.info("학생 목록 진입 (필터·정렬은 사이트 설정 그대로)")

    # -- 학생 목록 ----------------------------------------------------

    def find_cards(self) -> list[Any]:
        """학생 카드가 충분히 로딩될 때까지 기다린다.

        목록이 로딩 중일 때는 배너 카드 몇 개만 먼저 잡힐 수 있어,
        학생 카드로 보이는 것(학년 구분자 'Ⅰ'나 상태 문구 포함)이
        일정 수 이상 모일 때까지 폴링한다."""
        deadline = time.monotonic() + self.config.timeout_seconds
        best: list[Any] = []
        last_growth = time.monotonic()
        while True:
            for kind, value in CARD_SELECTORS:
                try:
                    elements = self.driver.find_elements(self._by[kind], value)
                except self._exceptions.TimeoutException:
                    break
                except self._exceptions.WebDriverException:
                    continue
                student_cards = []
                for element in elements:
                    try:
                        if not element.is_displayed():
                            continue
                        text = element.text or ""
                    except self._exceptions.WebDriverException:
                        continue
                    if "Ⅰ" in text or any(
                        status in text
                        for status in ("과외급함", "과외 고민중", "상담중")
                    ):
                        student_cards.append(element)
                if len(student_cards) > len(best):
                    best = student_cards
                    last_growth = time.monotonic()
                if len(student_cards) >= 10:
                    return student_cards
            # 카드가 10개 미만인 페이지에서도 개수가 안정되면 바로 쓴다.
            # (예전에는 상한 시간까지 기다려서 매번 수십 초씩 늦었다.)
            if best and time.monotonic() - last_growth >= 1.2:
                return best
            if time.monotonic() >= deadline:
                if best:
                    return best
                self._save_diagnostics("학생 카드 목록")
                raise SelectorNotFoundError(
                    "학생 카드를 찾지 못했습니다. CARD_SELECTORS를 확인하세요."
                )
            time.sleep(0.5)

    def _card_info(self, card: Any) -> tuple[str, str]:
        try:
            text = card.text or ""
        except self._exceptions.WebDriverException:
            text = ""
        href = None
        try:
            href = card.get_attribute("href")
            if not href:
                links = card.find_elements(self._by["css"], "a[href]")
                if links:
                    href = links[0].get_attribute("href")
        except self._exceptions.WebDriverException:
            href = None
        return card_fingerprint(href, text), text

    def _page_signature(self, cards: list[Any]) -> str:
        fingerprints = [self._card_info(card)[0] for card in cards]
        return hashlib.sha256(",".join(fingerprints).encode()).hexdigest()

    def go_to_next_page(self, current_signature: str,
                        current_page: int = 1) -> bool:
        element = self.try_wait_for(SELECTORS["next_page"], timeout=2)
        if element is None:
            return self._go_to_page_by_url(current_signature,
                                           current_page + 1)
        try:
            disabled = (
                element.get_attribute("disabled") is not None
                or element.get_attribute("aria-disabled") == "true"
                or "disabled" in (element.get_attribute("class") or "")
            )
        except self._exceptions.WebDriverException:
            disabled = False
        if disabled:
            return False
        self.click_element(element)
        if self._wait_list_changed(current_signature):
            return True
        # 버튼을 눌러도 안 바뀌면 URL의 page 파라미터로 직접 이동한다.
        return self._go_to_page_by_url(current_signature, current_page + 1)

    def _wait_list_changed(self, current_signature: str,
                           timeout: float = 8.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(0.4)
            try:
                cards = self.find_cards()
            except SelectorNotFoundError:
                return False
            if self._page_signature(cards) != current_signature:
                self.list_url = self.driver.current_url
                return True
        return False

    def _go_to_page_by_url(self, current_signature: str,
                           page_number: int) -> bool:
        base = self.list_url or self.driver.current_url or ""
        if "page=" in base:
            url = re.sub(r"([?&]page=)\d+", rf"\g<1>{page_number}", base)
        else:
            separator = "&" if "?" in base else "?"
            url = f"{base}{separator}page={page_number}"
        self.logger.info("다음 페이지로 직접 이동합니다: page=%d", page_number)
        try:
            self.driver.get(url)
        except self._exceptions.WebDriverException:
            return False
        time.sleep(0.5)
        if self._wait_list_changed(current_signature):
            return True
        self.logger.info("다음 페이지로 넘어가도 목록이 바뀌지 않습니다.")
        return False

    def recover_to_list(self) -> None:
        self._accept_alert_if_present()
        if self.list_url:
            try:
                self.driver.get(self.list_url)
                time.sleep(1)
                return
            except self._exceptions.WebDriverException:
                pass
        try:
            self.driver.back()
            time.sleep(1)
        except self._exceptions.WebDriverException:
            pass

    def _restart_from_first_page(self) -> None:
        url = self.list_url or BASE_URL + "tutee/list"
        url = re.sub(r"([?&]page=)\d+", r"\g<1>1", url)
        try:
            self.driver.get(url)
            time.sleep(1)
            self.list_url = self.driver.current_url
        except self._exceptions.WebDriverException:
            self.recover_to_list()

    # -- 제안 전송 ----------------------------------------------------

    def send_proposal(self) -> None:
        """학생 상세 화면에서 저장된 지원서를 실제로 전송한다.
        전송 확인까지 끝나면 정상 반환하고, 전송 버튼을 누른 뒤
        확인이 안 되면 UncertainSendError를 던진다."""
        self._reject_safe_payment_request()
        self.click("과외 제안하기", SELECTORS["request_tutoring"])
        time.sleep(0.5)
        self._select_detail_subjects()
        if not self._try_recent_application():
            self.click("지원서 찾기", SELECTORS["find_application"])
            self.click_optional("지원서 북마크",
                                SELECTORS["application_bookmark"], timeout=1.5)
            self.click("저장된 지원서", SELECTORS["application_item"])

        if self.config.dry_run:
            self.logger.info("[dry-run] 전송 버튼 직전에서 멈춥니다.")
            return

        if self._proposal_text_length() == 0 and self.try_wait_for(
            [("css", "textarea")], timeout=1
        ) is not None:
            self._save_diagnostics("제안서 본문 비어 있음")
            raise SelectorNotFoundError(
                "제안서 본문이 비어 있어 보내지 않았습니다. "
                "'그대로 불러오기'가 본문을 채우는지 확인하세요."
            )
        self.click("전송 버튼", SELECTORS["send_button"])
        self._confirm_sent()

    def _confirm_sent(self) -> None:
        """전송 완료를 확인한다. 확인 모달이 있으면 누르고, 모달 없이
        목록 등으로 이동했으면 그것으로 완료로 본다."""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            okay = self.try_wait_for(SELECTORS["okay_button"], timeout=1)
            if okay is not None:
                self.click_element(okay)
                return
            if self.try_wait_for(SELECTORS["send_button"], timeout=0.5) is None:
                self.logger.info("전송 후 화면이 바뀌어 완료로 판단합니다.")
                return
            time.sleep(0.3)
        raise UncertainSendError(
            "전송 버튼은 눌렀지만 완료 확인을 하지 못했습니다."
        )

    def _try_recent_application(self) -> bool:
        """'최근 보낸 제안서 그대로 불러오기' 옵션이 있으면 우선 선택한다.

        불러온 뒤 바로 전송 화면으로 넘어간 경우에만 True를 돌려주고,
        옵션이 없거나 전송 버튼이 안 보이면 기존 저장된 지원서
        불러오기 흐름으로 넘어간다."""
        element = self.try_wait_for(SELECTORS["recent_application"],
                                    timeout=1.5)
        if element is None:
            return False
        self.click_element(element)
        # 폼 본문(textarea)이 실제로 채워졌는지 확인한다. 비어 있으면
        # '보내기'를 눌러도 검증에 걸려 전송되지 않는다.
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if self._proposal_text_length() > 0:
                self.logger.info("최근 보낸 제안서를 그대로 불러왔습니다.")
                return True
            time.sleep(0.3)
        self.logger.info(
            "최근 제안서를 눌렀지만 본문이 비어 있어 "
            "저장된 지원서 흐름으로 진행합니다."
        )
        return False

    def _proposal_text_length(self) -> int:
        try:
            areas = self.driver.find_elements(self._by["css"], "textarea")
        except self._exceptions.WebDriverException:
            return 0
        lengths = []
        for area in areas:
            try:
                lengths.append(len(area.get_attribute("value") or ""))
            except self._exceptions.WebDriverException:
                continue
        return max(lengths, default=0)

    def _reject_safe_payment_request(self) -> None:
        """상세 화면에 안전결제 요청/동의 문구가 있으면 이 학생을 건너뛴다.
        안전결제 동의는 하지 않는다."""
        try:
            body_text = self.driver.find_element(
                self._by["css"], "body"
            ).text or ""
        except self._exceptions.WebDriverException:
            return
        normalized = normalize_text(body_text)
        if any(phrase in normalized
               for phrase in SAFE_PAYMENT_REQUEST_TEXTS):
            raise SkipStudentError(
                "안전결제(안심결제) 요청 학생이라 제외합니다."
            )

    def _select_detail_subjects(self) -> None:
        # 제안 팝업에서도 수학만 선택한다. 과목명이 버튼에 안 보이면
        # 기존처럼 전부 선택한다. 버튼이 없으면 find_elements가 빈
        # 리스트를 주므로 예외 처리로 구분하지 않는다.
        buttons = self.driver.find_elements(
            self._by["css"], DETAIL_SUBJECT_CSS
        )
        count = len(buttons)
        if count == 0:
            return
        texts = []
        for button in buttons:
            try:
                texts.append(button.text or "")
            except self._exceptions.WebDriverException:
                texts.append("")
        indices = [index for index, text in enumerate(texts)
                   if self.config.subject in text]
        if not indices:
            self.logger.info(
                "제안 팝업 과목 버튼에 '%s' 표기가 없어 전부 선택합니다.",
                self.config.subject,
            )
            indices = list(range(count))
        for index in indices:
            buttons = self.driver.find_elements(
                self._by["css"], DETAIL_SUBJECT_CSS
            )
            if index >= len(buttons):
                break
            if self._element_checked(buttons[index]):
                continue
            try:
                self.click_element(buttons[index])
            except self._exceptions.WebDriverException as error:
                self.logger.warning("상세 과목 %d번 선택 실패: %s", index, error)
        self.click_optional("상세 과목 완료", SELECTORS["detail_next"], timeout=2)
        time.sleep(0.3)

    def _return_to_list(self) -> None:
        if not self.click_optional("목록으로 돌아가기",
                                   SELECTORS["back_to_list"], timeout=2):
            self.recover_to_list()
        else:
            time.sleep(0.5)

    # -- 본 루프 ------------------------------------------------------

    def run(self) -> int:
        sent = 0
        page = 1
        consecutive_failures = 0

        unlimited_sends = self.config.max_sends <= 0
        unlimited_pages = self.config.max_pages <= 0
        while (unlimited_sends or sent < self.config.max_sends) and (
            unlimited_pages or page <= self.config.max_pages
        ):
            cards = self.find_cards()
            signature = self._page_signature(cards)
            target: tuple[Any, str] | None = None
            for card in cards:
                fingerprint, text = self._card_info(card)
                if fingerprint in self.sent_fingerprints:
                    continue
                if fingerprint in self.attempted_fingerprints:
                    continue
                if is_skipped_card(text):
                    continue
                target = (card, fingerprint)
                break

            if target is None:
                self.logger.info(
                    "%d페이지에 새로 제안할 학생이 없습니다.", page
                )
                if self.go_to_next_page(signature, page):
                    page += 1
                    continue
                if not (unlimited_sends or unlimited_pages):
                    break
                # 무한 반복: 한 바퀴를 마쳤으면 쉬었다가 첫 페이지부터.
                # 이미 보낸 학생은 기록으로 걸러지고, 실패/건너뛴 학생은
                # 다음 바퀴에서 다시 시도할 수 있게 시도 기록만 비운다.
                self.logger.info(
                    "마지막 페이지까지 확인했습니다. %.0f초 쉬고 "
                    "첫 페이지부터 다시 시작합니다 (지금까지 %d건 전송).",
                    self.config.cycle_delay_seconds, sent,
                )
                time.sleep(self.config.cycle_delay_seconds)
                self.attempted_fingerprints.clear()
                self._restart_from_first_page()
                page = 1
                continue

            card, fingerprint = target
            self.attempted_fingerprints.add(fingerprint)
            try:
                self.click_element(card)
                time.sleep(0.5)
                self.send_proposal()
            except SkipStudentError as error:
                self.logger.info("학생 건너뜀: %s", error)
                self._return_to_list()
                continue
            except UncertainSendError as error:
                # 중복 전송 방지를 위해 보낸 것으로 기록하고 센다.
                self.logger.warning("%s (전송된 것으로 기록)", error)
                append_sent_record(
                    self.config.sent_log_path, fingerprint, "uncertain"
                )
                self.sent_fingerprints.add(fingerprint)
                sent += 1
                consecutive_failures = 0
                self._return_to_list()
            except Exception as error:
                consecutive_failures += 1
                self.logger.warning(
                    "제안 실패 (%d회 연속): %s", consecutive_failures, error
                )
                self.recover_to_list()
                if consecutive_failures >= self.config.max_consecutive_failures:
                    self.logger.error("연속 실패 상한에 도달해 중단합니다.")
                    break
                continue
            else:
                consecutive_failures = 0
                if self.config.dry_run:
                    self.logger.info("[dry-run] %d건째 점검 완료", sent + 1)
                else:
                    append_sent_record(
                        self.config.sent_log_path, fingerprint, "sent"
                    )
                    self.sent_fingerprints.add(fingerprint)
                    if unlimited_sends:
                        self.logger.info("전송 완료: 총 %d건", sent + 1)
                    else:
                        self.logger.info("전송 완료: %d/%d건", sent + 1,
                                         self.config.max_sends)
                sent += 1
                self._return_to_list()

            if (unlimited_sends or sent < self.config.max_sends) \
                    and self.config.delay_seconds:
                time.sleep(self.config.delay_seconds)

        self.logger.info("종료: 총 %d건 %s", sent,
                         "점검" if self.config.dry_run else "전송")
        return sent

    def check_site(self) -> bool:
        """로그인·전송 없이 현재 사이트 공개 흐름만 점검한다.

        홈페이지 → 과외 학생 찾기 →
        학생 카드 → 첫 카드 상세에서 '과외 제안하기' 버튼 존재까지
        확인하고, 제안 버튼은 누르지 않는다."""
        steps: list[tuple[str, bool, str]] = []

        def record(name: str, ok: bool, detail: str = "") -> None:
            steps.append((name, ok, detail))
            self.logger.info("[%s] %s%s", "PASS" if ok else "FAIL", name,
                             f" — {detail}" if detail else "")

        menu = self.try_wait_for(SELECTORS["student_list_menu"], timeout=10)
        record("홈페이지에서 '과외 학생 찾기' 메뉴 찾기", menu is not None,
               self.driver.current_url)
        if menu is None:
            self._save_diagnostics("check-site-홈페이지")
            return False

        try:
            self.open_student_list()
        except Exception as error:
            record("학생 목록 진입", False, str(error))
            return False
        record("학생 목록 진입 (필터·정렬은 사이트 설정 그대로)",
               True, self.driver.current_url)

        try:
            cards = self.find_cards()
        except Exception as error:
            record("학생 카드 목록 찾기", False, str(error))
            return False
        eligible = []
        seen: set[str] = set()
        for card in cards:
            fingerprint, text = self._card_info(card)
            if fingerprint in seen or is_skipped_card(text):
                continue
            seen.add(fingerprint)
            eligible.append(card)
        record("학생 카드 목록 찾기", len(cards) > 0,
               f"카드 {len(cards)}개, 제안 가능 후보 {len(eligible)}명")
        if not eligible:
            return False

        self.click_element(eligible[0])
        time.sleep(1)
        button = self.try_wait_for(SELECTORS["request_tutoring"], timeout=10)
        if button is not None:
            record("학생 상세에서 '과외 제안하기' 버튼 찾기", True,
                   self.driver.current_url)
        else:
            # 로그인 없이 카드를 누르면 로그인 모달(닫기/로그인)이 뜬다.
            # 공개 흐름은 여기까지가 정상이며, 제안 버튼 자체는
            # 로그인한 상태에서만 확인할 수 있다.
            close_button = self.try_wait_for(
                _text_candidates("닫기"), timeout=3)
            login_button = self.try_wait_for(
                _text_candidates("로그인"), timeout=3)
            if close_button is not None and login_button is not None:
                record("학생 카드 클릭 시 로그인 모달 표시", True,
                       "제안 버튼은 로그인 후 확인 필요")
            else:
                record("학생 상세에서 '과외 제안하기' 버튼 찾기", False,
                       self.driver.current_url)
                self._save_diagnostics("check-site-학생상세")
                return False

        self.logger.info("사이트 점검 완료: %d/%d 단계 PASS",
                         sum(1 for _, ok, _ in steps if ok), len(steps))
        return all(ok for _, ok, _ in steps)


def main(argv: Sequence[str] | None = None) -> int:
    config = parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    logger = logging.getLogger("kimstudy")

    if not config.check_site and not config.dry_run and not config.assume_yes:
        limit = ("무제한으로 (Ctrl+C로 중단)" if config.max_sends <= 0
                 else f"최대 {config.max_sends}건까지")
        answer = input(
            f"{limit} 실제 과외 제안을 전송합니다. "
            "계속하려면 '전송'을 입력하세요: "
        ).strip()
        if answer != "전송":
            print("취소했습니다.")
            return 1

    automation = KimstudyTutoring(config, logger)
    try:
        automation.start()
        if config.check_site:
            return 0 if automation.check_site() else 1
        automation.ensure_logged_in()
        automation.open_student_list()
        automation.run()
    except KeyboardInterrupt:
        logger.info("사용자가 중단했습니다.")
        return 130
    finally:
        automation.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
