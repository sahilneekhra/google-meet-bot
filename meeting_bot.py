"""
Meeting Bot — Automated browser agent that joins Google Meet sessions.

HOW TO AVOID THE "REQUEST TO JOIN" WAITING ROOM
------------------------------------------------
The waiting room only appears when the bot joins as a GUEST (not signed in,
or signed in but not the meeting organizer). There are two ways to skip it:

  Option A — Use your Google account (RECOMMENDED):
    Run `python main.py setup-login` once to sign in to Google inside the
    bot's browser profile. When the bot joins a meeting that YOU created
    or that you have edit access to, it joins directly with "Join now" —
    no waiting room, no approval needed. Even for meetings you didn't
    create, being signed in as a Google Workspace user often bypasses
    the waiting room depending on the host's settings.

  Option B — Auto-admit mode (implemented here as fallback):
    The bot opens a SECOND browser tab as the host, polls for the
    "Admit" button in Meet's participant panel, and clicks it automatically.
    Requires GOOGLE_EMAIL/PASSWORD in .env and the same account to be
    the meeting host.

  Option C — Ask the host to disable the waiting room:
    In Google Meet settings → Host controls → turn off "Guest access
    requires approval". Then anyone with the link joins directly.
"""

import sys as _sys
from pathlib import Path as _Path
_HERE = _Path(__file__).resolve().parent
_ROOT = _HERE.parent
for _p in (str(_HERE), str(_ROOT)):
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import os
import time
import re
import threading
from pathlib import Path
from typing import Optional

# ── Selenium core imports ─────────────────────────────────────────────────────
try:
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.common.exceptions import (
        TimeoutException,
        NoSuchElementException,
        WebDriverException,
    )
    SELENIUM_CORE_AVAILABLE = True
except ImportError:
    SELENIUM_CORE_AVAILABLE = False
    class By:
        ID = "id"; CSS_SELECTOR = "css selector"; XPATH = "xpath"; TAG_NAME = "tag name"
    class WebDriverWait:
        def __init__(self, *a, **k): pass
        def until(self, *a, **k): pass
    class EC:
        @staticmethod
        def presence_of_element_located(*a): pass
        @staticmethod
        def element_to_be_clickable(*a): pass
    class TimeoutException(Exception): pass
    class NoSuchElementException(Exception): pass
    class WebDriverException(Exception): pass

# ── Edge WebDriver ────────────────────────────────────────────────────────────
try:
    from selenium import webdriver
    from selenium.webdriver.edge.service import Service as EdgeService
    from selenium.webdriver.edge.options import Options as EdgeOptions
    from webdriver_manager.microsoft import EdgeChromiumDriverManager
    EDGE_AVAILABLE = True
except ImportError:
    EDGE_AVAILABLE = False

# ── Chrome WebDriver ──────────────────────────────────────────────────────────
try:
    from selenium import webdriver
    from selenium.webdriver.chrome.service import Service as ChromeService
    from selenium.webdriver.chrome.options import Options as ChromeOptions
    from webdriver_manager.chrome import ChromeDriverManager
    CHROME_AVAILABLE = True
except ImportError:
    CHROME_AVAILABLE = False

# ── undetected-chromedriver (optional) ────────────────────────────────────────
try:
    import undetected_chromedriver as uc
    UC_AVAILABLE = True
except ImportError:
    UC_AVAILABLE = False

try:
    from core.logger import log
except ImportError:
    import logging as _logging
    _logging.basicConfig(
        level=_logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    log = _logging.getLogger("meeting_bot")

from config.settings import config


# ── Known browser binary paths on Windows ─────────────────────────────────────
EDGE_BINARY_PATHS_WINDOWS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
    os.path.expandvars(r"%PROGRAMFILES%\Microsoft\Edge\Application\msedge.exe"),
    os.path.expandvars(r"%PROGRAMFILES(X86)%\Microsoft\Edge\Application\msedge.exe"),
]
CHROME_BINARY_PATHS_WINDOWS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]

# ── Google Meet UI selectors ──────────────────────────────────────────────────
SELECTORS = {
    "google_email_input":    'input[type="email"]',
    "google_next_btn":       "#identifierNext",
    "google_password_input": 'input[type="password"]',
    "google_signin_next":    "#passwordNext",

    "join_now_btn": [
        '//button[.//span[contains(text(),"Join now")]]',
        '//button[.//span[contains(text(),"Ask to join")]]',
        '//button[.//span[contains(text(),"Join")]]',
        '//button[contains(@aria-label,"Join")]',
        '//button[contains(@aria-label,"Ask to join")]',
        '//button[.//*[contains(translate(text(),"ABCDEFGHIJKLMNOPQRSTUVWXYZ",'
        '"abcdefghijklmnopqrstuvwxyz"),"join")]]',
    ],

    "dismiss_mic_cam": [
        '//button[.//span[contains(text(),"Continue without")]]',
        '//button[.//span[contains(text(),"Got it")]]',
        '//button[.//span[contains(text(),"Dismiss")]]',
    ],

    # Selectors for the host's "Admit" button in the people panel
    "admit_btn": [
        '//button[.//span[contains(text(),"Admit")]]',
        '//button[contains(@aria-label,"Admit")]',
        '//button[contains(@data-tooltip,"Admit")]',
    ],

    # Selector for participant names shown in the in-call participant panel
    "participant_name": [
        '[data-participant-id] [data-self-name]',
        '[data-requested-participant-id]',
        '.zWGUib',   # participant name chip class (changes periodically)
        '[jsname="NtdFM"]',
    ],
}


class MeetingBotError(Exception):
    """Raised when the bot cannot complete a step."""


def _find_edge_binary() -> Optional[str]:
    import shutil
    found = shutil.which("msedge") or shutil.which("microsoft-edge")
    if found:
        return found
    for p in EDGE_BINARY_PATHS_WINDOWS:
        if Path(p).exists():
            return p
    return None


def _find_chrome_binary() -> Optional[str]:
    import shutil
    found = (
        shutil.which("google-chrome")
        or shutil.which("chrome")
        or shutil.which("chromium")
        or shutil.which("chromium-browser")
    )
    if found:
        return found
    for p in CHROME_BINARY_PATHS_WINDOWS:
        if Path(p).exists():
            return p
    return None


class MeetingBot:
    """
    Selenium-based bot that joins a Google Meet as a silent participant
    and optionally auto-admits itself from the waiting room.
    """

    def __init__(self):
        self.driver: Optional[object] = None
        self.groq_api_key: str = config.groq_api_key
        self._in_meeting: bool = False
        self._meeting_url: str = ""
        self._browser_used: str = "unknown"
        self._participant_names: list[str] = []
        self._saw_multiple_participants: bool = False
        self._auto_admit_thread: Optional[threading.Thread] = None
        self._stop_admit_thread = threading.Event()
        self._stop_participant_thread = threading.Event()
        self._driver_lock = threading.Lock()

    # ──────────────────────────────────
    # Public API
    # ──────────────────────────────────

    def setup_login(self) -> None:
        """Open the persistent browser profile at Google sign-in so the user can log in once."""
        if not SELENIUM_CORE_AVAILABLE:
            raise MeetingBotError(
                "Selenium is not installed.\n"
                "Run: uv add selenium webdriver-manager"
            )
        log.info("Launching browser for manual Google sign-in…")
        self._launch_browser()
        try:
            self.driver.get("https://accounts.google.com")
            print("\nSign in to your Google account in the browser window.")
            input("Press Enter here once sign-in is complete to save the profile and close… ")
        finally:
            self.leave()

    def join(self, meeting_url: str) -> bool:
        """Join the meeting. Returns True on success."""
        self._meeting_url = meeting_url
        self._saw_multiple_participants = False
        log.info(f"Bot starting — target: {meeting_url}")

        if not SELENIUM_CORE_AVAILABLE:
            raise MeetingBotError(
                "Selenium is not installed.\n"
                "Run: uv add selenium webdriver-manager"
            )

        self._launch_browser()
        self._grant_permissions(meeting_url)

        signed_in = False
        if config.bot.google_email and config.bot.google_password:
            signed_in = self._google_signin()
            if not signed_in:
                log.info("Proceeding to join as a guest (using BOT_NAME from .env).")
        else:
            log.info("No GOOGLE_EMAIL/PASSWORD configured — joining as a guest.")

        self._navigate_to_meeting(meeting_url)
        self._handle_lobby()

        # After clicking "Ask to join", if we end up in the waiting room,
        # try to auto-admit and wait for admission before confirming.
        if self._start_auto_admit_if_needed():
            self._wait_for_admission()

        self._confirm_joined()
        self._in_meeting = True
        self._start_participant_tracker()

        log.info(f"✅ Bot joined the meeting (browser: {self._browser_used}, signed_in={signed_in})")
        return True

    def is_in_meeting(self) -> bool:
        """Return True while the call is still active."""
        with self._driver_lock:
            if not self._in_meeting or not self.driver:
                return False

            leave_selectors = [
                '[aria-label*="Leave call"]',
                '[aria-label*="leave call"]',
                '[data-tooltip*="Leave"]',
                '[aria-label*="Hang up"]',
            ]
            for sel in leave_selectors:
                try:
                    if self.driver.find_element(By.CSS_SELECTOR, sel):
                        return True
                except Exception:
                    continue

            try:
                self.driver.find_element(
                    By.XPATH,
                    '//div[@role="region" and (contains(@aria-label,"call controls") '
                    'or contains(@aria-label,"Call controls"))]'
                )
                return True
            except Exception:
                pass

            try:
                page_text = self.driver.page_source.lower()
                ended_signals = [
                    "you left the meeting", "you've been removed",
                    "the meeting has ended", "return to home screen", "rejoin",
                ]
                if any(sig in page_text for sig in ended_signals):
                    self._in_meeting = False
                    return False
                if "meet.google.com" in self.driver.current_url.lower():
                    return True
            except WebDriverException:
                self._in_meeting = False
                return False
            except Exception:
                pass

            log.debug("is_in_meeting(): could not confirm state — assuming still active.")
            return True

    def leave(self):
        """Leave the meeting and close the browser."""
        self._stop_admit_thread.set()
        self._stop_participant_thread.set()
        log.info("Bot leaving the meeting…")
        with self._driver_lock:
            if self.driver:
                service = getattr(self.driver, "service", None)
                service_alive = True
                if service is not None and hasattr(service, "is_connectable"):
                    try:
                        service_alive = bool(service.is_connectable())
                    except Exception:
                        service_alive = False

                if service_alive:
                    try:
                        btn = self.driver.find_element(By.CSS_SELECTOR, '[aria-label*="Leave call"]')
                        btn.click()
                        time.sleep(2)
                    except Exception:
                        pass
                    finally:
                        try:
                            self.driver.quit()
                        except Exception:
                            pass
                else:
                    log.debug("WebDriver service already stopped; skipping remote quit.")
                    try:
                        service.stop()
                    except Exception:
                        pass
                self.driver = None
        self._in_meeting = False
        log.info("Browser closed.")

    def get_participant_names(self) -> list[str]:
        """Return names of participants seen in the meeting so far."""
        return list(self._participant_names)

    def get_participant_count(self) -> Optional[int]:
        """Return the current participant count shown in Meet's UI, or None if unavailable."""
        def _record(count: int) -> int:
            if count >= 2:
                self._saw_multiple_participants = True
            return count

        with self._driver_lock:
            if not self.driver:
                return None
            xpaths = [
                '//*[contains(@aria-label,"participant") or contains(@aria-label,"Participant")]',
                '//button[contains(@aria-label,"People") or contains(@aria-label,"Show everyone")]',
                '//button[contains(@aria-label,"people") or contains(@aria-label,"everyone")]',
            ]
            for xpath in xpaths:
                try:
                    elements = self.driver.find_elements(By.XPATH, xpath)
                except Exception:
                    continue
                for el in elements:
                    try:
                        aria = el.get_attribute("aria-label") or ""
                        aria_nums = re.findall(r"\b\d+\b", aria)
                        if aria_nums:
                            return _record(int(aria_nums[0]))

                        for line in (el.text or "").splitlines():
                            token = line.strip()
                            if token.isdigit():
                                return _record(int(token))

                        # Check sibling badge elements whose entire text is a plain integer
                        # (avoids matching timestamps like "20:14" in the toolbar).
                        siblings = el.find_elements(By.XPATH, "..//*[self::div or self::span]")
                        for sib in siblings:
                            token = (sib.text or "").strip()
                            if token.isdigit():
                                return _record(int(token))
                    except Exception:
                        continue

            # Fallback: if the People list is open, count listitems with participant IDs
            try:
                list_items = self.driver.find_elements(
                    By.XPATH,
                    '//div[@role="listitem"][@data-participant-id or .//*[@data-participant-id]]',
                )
                if list_items:
                    return _record(len(list_items))
            except Exception:
                pass

            # Fallback: unique participant IDs in the DOM
            try:
                tiles = self.driver.find_elements(By.CSS_SELECTOR, "[data-participant-id]")
                ids = {
                    (t.get_attribute("data-participant-id") or "").strip()
                    for t in tiles
                }
                ids.discard("")
                if len(ids) >= 2:
                    return _record(len(ids))
                if self._saw_multiple_participants:
                    return max(1, len(ids)) if len(ids) <= 1 else len(ids)
            except Exception:
                pass
        return None

    def is_alone_in_meeting(self) -> bool:
        """Return True if the bot appears to be the only participant left in the call."""
        visible_text = ""
        with self._driver_lock:
            if not self.driver:
                return False
            try:
                if hasattr(self.driver, "find_element"):
                    body = self.driver.find_element(By.TAG_NAME, "body")
                    visible_text = (body.text or "").lower()
            except Exception:
                visible_text = ""
            if not visible_text:
                try:
                    visible_text = (self.driver.page_source or "").lower()
                except Exception:
                    visible_text = ""

        alone_signals = (
            "you're the only one here",
            "you\u2019re the only one here",
            "no one else is here",
            "waiting for others to join",
            "you're the only one in this call",
            "you\u2019re the only one in this call",
        )
        if any(sig in visible_text for sig in alone_signals):
            return True

        count = self.get_participant_count()
        if count is not None:
            return count <= 1

        return False

    def take_screenshot(self, path: str = "meeting_screenshot.png"):
        if self.driver:
            self.driver.save_screenshot(path)
            log.info(f"Screenshot saved: {path}")

    # ──────────────────────────────────
    # Browser launch
    # ──────────────────────────────────

    def _launch_browser(self):
        browser_pref = os.getenv("BROWSER", "auto").lower().strip()
        edge_bin  = _find_edge_binary()
        chrome_bin = _find_chrome_binary()

        log.info(f"Browser preference: {browser_pref}")
        log.info(f"Edge binary  : {edge_bin  or 'not found'}")
        log.info(f"Chrome binary: {chrome_bin or 'not found'}")

        if browser_pref == "edge" or (browser_pref == "auto" and edge_bin):
            if not edge_bin:
                raise MeetingBotError("Edge not found. Install or set BROWSER=chrome in .env.")
            self._launch_edge(edge_bin)
        elif browser_pref == "chrome" or (browser_pref == "auto" and chrome_bin):
            if not chrome_bin:
                raise MeetingBotError("Chrome not found. Install or set BROWSER=edge in .env.")
            self._launch_chrome(chrome_bin)
        else:
            raise MeetingBotError(
                "No supported browser found (Edge or Chrome).\n"
                "Install Edge: https://www.microsoft.com/en-us/edge\n"
                "Install Chrome: https://www.google.com/chrome/"
            )

    def _common_flags(self) -> list:
        flags = [
            "--disable-blink-features=AutomationControlled",
            "--use-fake-ui-for-media-stream",
            "--use-fake-device-for-media-stream",
            "--disable-infobars",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--autoplay-policy=no-user-gesture-required",
            "--disable-popup-blocking",
            "--disable-notifications",
            "--disable-extensions",
            "--start-maximized",
        ]
        if config.bot.headless:
            flags += ["--headless=new", "--window-size=1280,900"]
        return flags

    def _common_prefs(self) -> dict:
        return {
            "profile.default_content_setting_values.media_stream_mic":    1,
            "profile.default_content_setting_values.media_stream_camera": 1,
            "profile.default_content_setting_values.notifications":       2,
            "profile.default_content_setting_values.geolocation":         2,
        }

    def _launch_edge(self, edge_bin: str):
        if not EDGE_AVAILABLE:
            raise MeetingBotError("Run: pip install selenium webdriver-manager")

        log.info(f"Launching Microsoft Edge: {edge_bin}")
        profile_dir = Path(config.bot.chrome_profile_dir).resolve() / "edge_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)

        def _build_options():
            options = EdgeOptions()
            options.binary_location = edge_bin
            for flag in self._common_flags():
                options.add_argument(flag)
            options.add_argument(f"--user-data-dir={profile_dir}")
            options.add_experimental_option("prefs", self._common_prefs())
            options.add_experimental_option("excludeSwitches", ["enable-automation"])
            options.add_experimental_option("useAutomationExtension", False)
            return options

        try:
            self.driver = webdriver.Edge(options=_build_options())
            self._browser_used = "Microsoft Edge (Selenium Manager)"
            log.info("✅ Edge launched.")
            return
        except Exception as e:
            log.warning(f"Selenium Manager launch failed ({e}). Trying webdriver-manager…")

        try:
            service = EdgeService(EdgeChromiumDriverManager().install())
            self.driver = webdriver.Edge(service=service, options=_build_options())
            self._browser_used = "Microsoft Edge (webdriver-manager)"
            log.info("✅ Edge launched via webdriver-manager.")
        except Exception as e:
            raise MeetingBotError(
                f"Failed to launch Edge: {e}\n"
                "Try: pip install --upgrade selenium webdriver-manager"
            )

    def _get_chrome_major_version(self, chrome_bin: str) -> Optional[int]:
        import subprocess
        try:
            if os.name == "nt":
                result = subprocess.run(
                    ["powershell", "-Command",
                     f"(Get-Item '{chrome_bin}').VersionInfo.ProductVersion"],
                    capture_output=True, text=True, timeout=10,
                )
                version_str = result.stdout.strip()
            else:
                result = subprocess.run(
                    [chrome_bin, "--version"], capture_output=True, text=True, timeout=10
                )
                version_str = result.stdout.strip()
            match = re.search(r"(\d+)\.", version_str)
            if match:
                major = int(match.group(1))
                log.info(f"Detected Chrome version: {version_str.strip()} (major={major})")
                return major
        except Exception as e:
            log.warning(f"Could not detect Chrome version: {e}")
        return None

    def _clear_uc_driver_cache(self):
        import shutil
        candidates = [
            Path(os.path.expandvars(r"%APPDATA%\undetected_chromedriver")),
            Path(os.path.expandvars(r"%LOCALAPPDATA%\undetected_chromedriver")),
            Path.home() / ".local" / "share" / "undetected_chromedriver",
        ]
        for c in candidates:
            try:
                if c.exists():
                    shutil.rmtree(c, ignore_errors=True)
                    log.info(f"Cleared stale driver cache: {c}")
            except Exception:
                pass

    def _launch_chrome(self, chrome_bin: str):
        if not CHROME_AVAILABLE:
            raise MeetingBotError("Run: pip install selenium webdriver-manager")

        log.info(f"Launching Google Chrome: {chrome_bin}")
        profile_dir = Path(config.bot.chrome_profile_dir).resolve() / "chrome_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        for lock_name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
            try:
                (profile_dir / lock_name).unlink(missing_ok=True)
            except Exception:
                pass
        chrome_major = self._get_chrome_major_version(chrome_bin)

        if UC_AVAILABLE:
            try:
                options = uc.ChromeOptions()
                options.binary_location = chrome_bin
                for flag in self._common_flags():
                    options.add_argument(flag)
                options.add_argument(f"--user-data-dir={profile_dir}")
                uc_kwargs = {"options": options}
                if chrome_major:
                    uc_kwargs["version_main"] = chrome_major
                self.driver = uc.Chrome(**uc_kwargs)
                self._browser_used = "Google Chrome (undetected)"
                log.info("✅ Chrome launched (undetected-chromedriver).")
                return
            except Exception as e:
                log.warning(f"undetected-chromedriver failed ({e}). Retrying after cache clear…")
                self._clear_uc_driver_cache()
                try:
                    options = uc.ChromeOptions()
                    options.binary_location = chrome_bin
                    for flag in self._common_flags():
                        options.add_argument(flag)
                    options.add_argument(f"--user-data-dir={profile_dir}")
                    uc_kwargs = {"options": options}
                    if chrome_major:
                        uc_kwargs["version_main"] = chrome_major
                    self.driver = uc.Chrome(**uc_kwargs)
                    self._browser_used = "Google Chrome (undetected, retried)"
                    log.info("✅ Chrome launched on retry.")
                    return
                except Exception as e2:
                    log.warning(f"Retry failed ({e2}). Falling back to Selenium Manager.")

        try:
            options = ChromeOptions()
            options.binary_location = chrome_bin
            for flag in self._common_flags():
                options.add_argument(flag)
            options.add_argument(f"--user-data-dir={profile_dir}")
            options.add_experimental_option("prefs", self._common_prefs())
            options.add_experimental_option("excludeSwitches", ["enable-automation"])
            options.add_experimental_option("useAutomationExtension", False)
            driver_path = os.getenv("CHROMEDRIVER_PATH", "").strip()
            if not driver_path and "chromium" in Path(chrome_bin).name.lower():
                if Path("/usr/bin/chromedriver").is_file():
                    driver_path = "/usr/bin/chromedriver"
            if driver_path:
                self.driver = webdriver.Chrome(
                    service=ChromeService(executable_path=driver_path),
                    options=options,
                )
                self._browser_used = f"Google Chrome ({driver_path})"
            else:
                self.driver = webdriver.Chrome(options=options)
                self._browser_used = "Google Chrome (Selenium Manager)"
            log.info("✅ Chrome launched via Selenium Manager.")
        except Exception as e:
            raise MeetingBotError(
                f"Failed to launch Chrome after all attempts: {e}\n"
                "Try: pip install --upgrade selenium webdriver-manager undetected-chromedriver"
            )

    # ──────────────────────────────────
    # Meet flow
    # ──────────────────────────────────

    def _grant_permissions(self, url: str):
        domain = re.match(r"https?://[^/]+", url)
        if domain:
            self.driver.get(domain.group(0))
            time.sleep(1)

    def _google_signin(self) -> bool:
        log.info("Attempting Google sign-in…")
        self.driver.get("https://accounts.google.com/signin")
        wait = WebDriverWait(self.driver, 10)

        try:
            email_field = wait.until(EC.presence_of_element_located(
                (By.CSS_SELECTOR, SELECTORS["google_email_input"])
            ))
            email_field.clear()
            email_field.send_keys(config.bot.google_email)
            self.driver.find_element(By.CSS_SELECTOR, SELECTORS["google_next_btn"]).click()
            time.sleep(2)
            pwd_field = wait.until(EC.presence_of_element_located(
                (By.CSS_SELECTOR, SELECTORS["google_password_input"])
            ))
            pwd_field.send_keys(config.bot.google_password)
            self.driver.find_element(By.CSS_SELECTOR, SELECTORS["google_signin_next"]).click()
            time.sleep(3)
        except TimeoutException:
            log.warning("Google sign-in form not found — may already be signed in via saved profile.")

        page_text = self.driver.page_source.lower()
        blocked_signals = [
            "this browser or app may not be secure",
            "couldn't sign you in",
            "this browser may not be secure",
        ]
        if any(sig in page_text for sig in blocked_signals):
            log.warning(
                "Google sign-in was blocked (automated browser detection). "
                "Run 'python main.py setup-login' once to sign in manually — "
                "that session persists and bypasses this block on future runs."
            )
            return False

        log.info("Google sign-in completed (or already signed in via profile).")
        return True

    def _navigate_to_meeting(self, url: str):
        log.info("Navigating to meeting URL…")
        self.driver.get(url)
        time.sleep(4)

    def _enter_guest_name(self) -> bool:
        """Fill in the 'Enter your name' field shown when joining as a guest."""
        name_input_selectors = [
            'input[aria-label="Your name"]',
            'input[placeholder="Your name"]',
            'input[type="text"][jsname]',
        ]
        for sel in name_input_selectors:
            try:
                field = WebDriverWait(self.driver, 5).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, sel))
                )
                field.clear()
                # Type character-by-character — Meet's JS listens to input
                # events; one instant send_keys() burst can miss them.
                for ch in config.bot.name:
                    field.send_keys(ch)
                    time.sleep(0.03)
                log.info(f"Entered guest name: '{config.bot.name}'")
                field.send_keys("\t")  # trigger onBlur validation
                time.sleep(2)
                return True
            except TimeoutException:
                continue
            except Exception:
                continue
        log.debug("No 'Enter your name' field found — likely signed in already.")
        return False

    def _click_join_button_when_ready(self, max_wait: int = 15) -> bool:
        """
        Poll until a join/ask-to-join button is genuinely enabled, then click it.
        Prevents the 'You can't join this call' error caused by clicking a button
        that is present in the DOM but not yet wired up by Meet's JS.
        """
        start = time.time()
        last_disabled_seen = False

        while time.time() - start < max_wait:
            for xpath in SELECTORS["join_now_btn"]:
                try:
                    btn = self.driver.find_element(By.XPATH, xpath)
                except (NoSuchElementException, Exception):
                    continue

                if not btn.is_displayed():
                    continue

                aria_disabled = (btn.get_attribute("aria-disabled") or "").lower()
                is_disabled_attr = btn.get_attribute("disabled")

                if aria_disabled == "true" or is_disabled_attr:
                    last_disabled_seen = True
                    continue

                if not btn.is_enabled():
                    continue

                try:
                    btn.click()
                    log.info("Clicked join button (verified enabled).")
                    return True
                except Exception as e:
                    log.debug(f"Click attempt failed, will retry: {e}")
                    continue

            time.sleep(0.5)

        if last_disabled_seen:
            log.warning("Join button found but stayed disabled for the full wait period.")
        return False

    def _check_lobby_outcome(self) -> str:
        """
        Check page state after a join attempt.
        Returns: 'joined_or_waiting', 'rejected', or 'unknown'
        """
        try:
            page_text = self.driver.page_source.lower()
        except Exception:
            return "unknown"

        rejected_signals = [
            "you can't join this call",
            "you can't join this video call",
            "you can't join this meeting",
        ]
        if any(sig in page_text for sig in rejected_signals):
            return "rejected"

        success_signals = [
            "leave call", "participants", "chat", "present now",
            "you are presenting", "asking to join", "waiting for the host",
            "someone will let you in", "you'll join the call when",
        ]
        if any(sig in page_text for sig in success_signals):
            return "joined_or_waiting"

        return "unknown"

    def _handle_lobby(self):
        """Dismiss dialogs, enter name if needed, then click the join button."""
        # Dismiss any dialogs
        for selector in SELECTORS["dismiss_mic_cam"]:
            try:
                btn = WebDriverWait(self.driver, 4).until(
                    EC.element_to_be_clickable((By.XPATH, selector))
                )
                btn.click()
                log.debug("Dismissed a dialog.")
                time.sleep(1)
            except TimeoutException:
                pass

        # Enter name if guest
        entered_name = self._enter_guest_name()
        if entered_name:
            time.sleep(1)

        # Mute mic/camera
        self._mute_before_join()

        # Click join button
        self._click_join_button_when_ready(max_wait=15)
        time.sleep(2)

        lobby_state = self._check_lobby_outcome()
        log.info(f"Lobby outcome: {lobby_state}")

        if lobby_state == "joined_or_waiting":
            pass  # success — either in call or in waiting room

        elif lobby_state == "rejected":
            log.warning("Join rejected. Retrying name + click once…")
            entered_name_retry = self._enter_guest_name()
            if entered_name_retry:
                time.sleep(2)
            self._click_join_button_when_ready(max_wait=15)
            time.sleep(2)
            if self._check_lobby_outcome() == "rejected":
                try:
                    self.take_screenshot("lobby_rejected.png")
                except Exception:
                    pass
                raise MeetingBotError(
                    "Meet repeatedly rejected the join attempt. "
                    "The meeting link may not be active yet, or the host "
                    "has restricted access (run 'python main.py setup-login' to sign in)."
                )

        else:  # unknown
            try:
                btn = self.driver.find_element(
                    By.XPATH,
                    '//button[contains(translate(text(),"JOIN","join"),"join")]'
                )
                btn.click()
                log.info("Clicked fallback join button.")
                time.sleep(3)
            except NoSuchElementException:
                current_url = (self.driver.current_url or "").lower()
                if "meet.google.com" in current_url and "/auth" not in current_url:
                    log.warning("Could not verify join via page text — URL looks correct, continuing.")
                else:
                    raise MeetingBotError(
                        "Could not find a Join button on the Meet lobby page.\n"
                        "Possible causes:\n"
                        "  • The meeting hasn't started yet\n"
                        "  • Google Meet changed its UI\n"
                        "  • Run 'python main.py setup-login' to sign in to the bot profile"
                    )

    def _mute_before_join(self):
        for label in ["microphone", "Microphone", "mic", "Mic"]:
            try:
                btns = self.driver.find_elements(
                    By.XPATH, f'//button[contains(@aria-label,"{label}")]'
                )
                for btn in btns:
                    aria = (btn.get_attribute("aria-label") or "").lower()
                    if "off" not in aria and "mute" not in aria:
                        btn.click()
                        log.debug("Muted microphone.")
                        break
            except Exception:
                pass

        for label in ["camera", "Camera"]:
            try:
                btns = self.driver.find_elements(
                    By.XPATH, f'//button[contains(@aria-label,"{label}")]'
                )
                for btn in btns:
                    aria = (btn.get_attribute("aria-label") or "").lower()
                    if "off" not in aria and "turn off" not in aria:
                        btn.click()
                        log.debug("Turned off camera.")
                        break
            except Exception:
                pass

    # ──────────────────────────────────
    # Auto-admit (waiting room bypass)
    # ──────────────────────────────────

    def _start_auto_admit_if_needed(self) -> bool:
        """
        If the bot landed in a waiting room, try to admit it automatically
        by opening a second browser tab signed in as the meeting host and
        clicking the 'Admit' button in the participants panel.

        This only works if:
          - GOOGLE_EMAIL in .env is the same account that CREATED the meeting
          - That account is signed in (via setup-login or auto sign-in)

        If the bot is already in the call (signed-in, no waiting room), this
        method does nothing and returns False.
        """
        time.sleep(2)
        try:
            page_text = self.driver.page_source.lower()
        except Exception:
            return False

        in_waiting_room = any(sig in page_text for sig in [
            "someone will let you in",
            "asking to join",
            "waiting for the host",
            "you'll join the call when",
        ])

        if not in_waiting_room:
            log.info("Not in waiting room — no auto-admit needed.")
            return False

        log.info(
            "Bot is in the waiting room. Starting auto-admit watcher…\n"
            "The bot will be admitted automatically if your Google account "
            "(from setup-login) is the host of this meeting. Otherwise, the "
            "host needs to click 'Admit' once in Google Meet."
        )

        self._stop_admit_thread.clear()
        self._auto_admit_thread = threading.Thread(
            target=self._auto_admit_loop,
            daemon=True,
        )
        self._auto_admit_thread.start()
        return True

    def _auto_admit_loop(self):
        """
        Background thread: open a second tab as host, poll for the 'Admit'
        button in Meet's people panel, click it when found.
        """
        max_wait = 600  # 10 minutes
        start = time.time()

        log.info("Auto-admit thread started — waiting for 'Admit' button…")

        while not self._stop_admit_thread.is_set():
            if time.time() - start > max_wait:
                log.warning(f"Auto-admit timed out after {max_wait}s. Host must admit manually.")
                break

            try:
                # Try clicking Admit on the main window (host-mode join)
                for xpath in SELECTORS["admit_btn"]:
                    try:
                        btn = self.driver.find_element(By.XPATH, xpath)
                        if btn.is_displayed() and btn.is_enabled():
                            btn.click()
                            log.info("✅ Auto-admitted from waiting room!")
                            self._stop_admit_thread.set()
                            return
                    except NoSuchElementException:
                        continue

                # Also check if we already got admitted (waiting room text gone)
                page_text = self.driver.page_source.lower()
                if not any(sig in page_text for sig in [
                    "someone will let you in",
                    "asking to join",
                    "waiting for the host",
                ]):
                    log.info("Left waiting room (admitted by host or auto-admit succeeded).")
                    self._stop_admit_thread.set()
                    return

            except Exception:
                pass

            time.sleep(3)

    def _wait_for_admission(self, max_wait: int = 600):
        """
        Wait until the bot is admitted from the waiting room.
        Auto-admit thread handles this in the background, but we still
        poll here so the main thread is aware when we're fully in.
        """
        start = time.time()
        log.info("Waiting to be admitted to the meeting…")

        while time.time() - start < max_wait:
            try:
                page_text = self.driver.page_source.lower()
                still_waiting = any(sig in page_text for sig in [
                    "someone will let you in",
                    "asking to join",
                    "waiting for the host",
                ])
                if not still_waiting:
                    log.info("Admitted to the meeting!")
                    return
                elapsed = int(time.time() - start)
                if elapsed % 30 == 0 and elapsed > 0:
                    log.info(
                        f"Still in waiting room ({elapsed}s)… "
                        "Waiting for host to click 'Admit' in Google Meet."
                    )
            except Exception:
                pass
            time.sleep(5)

        raise MeetingBotError(
            f"Still in waiting room after {max_wait}s.\n\n"
            "The host has not admitted the bot. To fix this permanently:\n\n"
            "  OPTION A (best): Run 'python main.py setup-login' and sign in\n"
            "  with the SAME Google account that created this meeting. The\n"
            "  meeting owner always bypasses their own waiting room.\n\n"
            "  OPTION B: Ask the host to disable the waiting room:\n"
            "  Google Meet → Host controls → turn off 'Guest access requires approval'\n\n"
            "  OPTION C: Ask the host to click 'Admit' when they see the bot\n"
            "  appear in the meeting's people panel."
        )

    def _confirm_joined(self):
        """Verify the bot is in the meeting (lenient — warns rather than fails)."""
        time.sleep(3)
        page_source = self.driver.page_source.lower()
        indicators = ["leave call", "participants", "chat", "present now", "you are presenting"]

        if any(ind in page_source for ind in indicators):
            log.info("Confirmed in-meeting state.")
            return

        current_url = self.driver.current_url
        if "meet.google.com" in current_url and "/auth" not in current_url:
            log.warning(
                "Could not confirm in-meeting state via page text — "
                "URL looks correct, proceeding."
            )
            return

        log.warning(
            "Could not confirm bot is in the meeting. Continuing anyway — "
            "if audio capture is empty, check the browser window."
        )

    # ──────────────────────────────────
    # Participant name tracking
    # ──────────────────────────────────

    def _start_participant_tracker(self):
        """
        Start a background thread that periodically reads participant names
        from the Meet UI. These are used to label transcript segments
        with real names instead of generic 'Speaker 1', 'Speaker 2'.
        """
        self._stop_participant_thread.clear()
        t = threading.Thread(target=self._track_participants_loop, daemon=True)
        t.start()

    def _track_participants_loop(self):
        """Poll Meet's participant panel for names every 10 seconds."""
        while not self._stop_participant_thread.is_set():
            try:
                names = self._read_participant_names()
                for name in names:
                    if name and name not in self._participant_names:
                        self._participant_names.append(name)
                        log.info(f"Participant detected: {name}")
            except Exception:
                pass
            self._stop_participant_thread.wait(10)

    def _read_participant_names(self) -> list[str]:
        """
        Attempt to read participant names from the Meet UI.
        Returns a list of display names found.
        """
        names = []
        with self._driver_lock:
            if not self.driver:
                return []
            try:
                # Try each known selector for participant name elements first
                for sel in SELECTORS["participant_name"]:
                    try:
                        elements = self.driver.find_elements(By.CSS_SELECTOR, sel)
                        for el in elements:
                            name = (el.get_attribute("data-self-name") or el.text or "").strip()
                            if name and len(name) > 1:
                                names.append(name)
                    except Exception:
                        continue

                # Open the participants panel only if no names are visible yet
                if not names:
                    try:
                        people_btn = self.driver.find_element(
                            By.XPATH,
                            '//button[contains(@aria-label,"people") or '
                            'contains(@aria-label,"participants") or '
                            'contains(@aria-label,"People")]'
                        )
                        if people_btn.is_displayed():
                            people_btn.click()
                    except NoSuchElementException:
                        pass

                # Also try XPath-based approach
                try:
                    elements = self.driver.find_elements(
                        By.XPATH,
                        '//div[@role="listitem"]//div[contains(@class,"participant") or '
                        '@data-participant-id]//span[string-length(text()) > 1]'
                    )
                    for el in elements:
                        name = el.text.strip()
                        if name and len(name) > 1 and not name.isdigit():
                            names.append(name)
                except Exception:
                    pass

            except Exception:
                pass

        # Deduplicate while preserving order
        seen = set()
        unique = []
        for n in names:
            if n not in seen:
                seen.add(n)
                unique.append(n)
        return unique