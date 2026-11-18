"""Persistent DAT-o-MATIC HTTP session management."""

import http.cookiejar
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import (
    HTTPCookieProcessor,
    Request,
    build_opener,
)
from urllib.parse import urlencode, urljoin, urlparse


DATOMATIC_URL = "https://datomatic.no-intro.org/"
DATOMATIC_TERMS_URL = DATOMATIC_URL + "terms.html"
DATOMATIC_DOWNLOADS_URL = (
    DATOMATIC_URL + "index.php?page=download&s=64"
)


class NointroTermsRequired(Exception):
    """DAT-o-MATIC requires explicit Terms acceptance."""


class TermsFormParser(HTMLParser):
    """Identify the Terms acceptance form."""

    def __init__(self):
        super().__init__()
        self.forms = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

        if tag == "form":
            self.current = {
                "method": attrs.get("method", "get").lower(),
                "action": attrs.get("action", ""),
                "hidden": {},
                "accept_button": False,
            }

        elif tag == "input" and self.current is not None:
            name = attrs.get("name")

            if not name:
                return

            input_type = attrs.get("type", "text").lower()

            if input_type == "hidden":
                self.current["hidden"][name] = attrs.get("value", "")

            elif input_type == "submit" and name == "terms_accept":
                self.current["accept_button"] = True

    def handle_endtag(self, tag):
        if tag == "form" and self.current is not None:
            self.forms.append(self.current)
            self.current = None


def find_terms_form(html):
    """Return the recognised Terms form, or None."""
    parser = TermsFormParser()
    parser.feed(html)

    matches = [
        form
        for form in parser.forms
        if form["method"] == "post"
        and form["accept_button"]
        and form["hidden"].get("csrf_token")
    ]

    return matches[0] if len(matches) == 1 else None


class NointroSession:
    """Maintain a persistent cookie session with DAT-o-MATIC."""

    def __init__(self, cookie_path: Path):
        self.cookie_path = Path(cookie_path)
        self.cookies = http.cookiejar.MozillaCookieJar(
            str(self.cookie_path)
        )

        if self.cookie_path.exists():
            self.cookies.load(ignore_discard=True)
            self.cookies.clear_expired_cookies()

        self.opener = build_opener(
            HTTPCookieProcessor(self.cookies)
        )

    def save_cookies(self):
        """Save the current cookies for future executions."""
        self.cookie_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.cookies.clear_expired_cookies()
        self.cookies.save(ignore_discard=True)

    def get_html(self, url):
        """Request HTML using the persistent session."""
        request = Request(
            url,
            headers={
                "User-Agent": "dat-curator/0.1",
            },
        )

        with self.opener.open(request, timeout=60) as response:
            html = response.read().decode(
                "utf-8",
                errors="replace",
            )

        self.save_cookies()

        if find_terms_form(html) is not None:
            raise NointroTermsRequired(
                "DAT-o-MATIC requires Terms and Conditions "
                "acceptance before accessing this page."
            )

        return html


    def accept_terms(self, *, confirmed: bool) -> bool:
        """Submit Terms acceptance only after explicit confirmation.

        Retrieves a fresh CSRF token using this session, submits
        the site's actual form, and verifies Downloads access.
        """
        if confirmed is not True:
            return False

        request = Request(
            DATOMATIC_URL,
            headers={"User-Agent": "dat-curator/0.1"},
        )

        with self.opener.open(request, timeout=60) as response:
            html = response.read().decode(
                "utf-8", errors="replace"
            )
            page_url = response.geturl()

        form = find_terms_form(html)

        if form is None:
            raise NointroTermsRequired(
                "No recognisable Terms acceptance form was found."
            )

        post_url = urljoin(page_url, form["action"])

        # The CSRF token must never be submitted to another site.
        expected = urlparse(DATOMATIC_URL)
        actual = urlparse(post_url)

        if (
            actual.scheme != expected.scheme
            or actual.netloc != expected.netloc
        ):
            raise ValueError(
                "Terms acceptance form targets an unexpected origin."
            )

        fields = dict(form["hidden"])
        fields["terms_accept"] = "I accept"

        post_request = Request(
            post_url,
            data=urlencode(fields).encode("utf-8"),
            headers={
                "User-Agent": "dat-curator/0.1",
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": page_url,
            },
            method="POST",
        )

        with self.opener.open(post_request, timeout=60) as response:
            response.read()

        self.save_cookies()

        # An accepted submission is not sufficient by itself.
        # Confirm that the Downloads page is accessible.
        downloads_html = self.get_html(DATOMATIC_DOWNLOADS_URL)

        if "DATs not part of the database" not in downloads_html:
            raise NointroTermsRequired(
                "Terms submission completed, but Downloads "
                "access could not be verified."
            )

        return True
