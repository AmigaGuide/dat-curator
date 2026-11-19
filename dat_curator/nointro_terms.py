"""Terms document fingerprinting and local acceptance history."""

import hashlib
import json
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import Request

from .nointro_session import DATOMATIC_TERMS_URL


TERMS_HEADINGS = (
    "Terms, Copyright and Intellectual Property Disclaimer",
    "User-Uploaded Images & Copyright Policy",
    "Data Usage License",
    "Privacy Policy",
)

IGNORED_TAGS = {
    "script",
    "style",
    "nav",
    "header",
    "footer",
    "form",
    "button",
}


class TermsDocumentError(ValueError):
    """The Terms document or saved fingerprint is not trustworthy."""


class TermsReviewRequired(TermsDocumentError):
    """The user must review this version of the Terms."""


class TermsContentParser(HTMLParser):
    """Extract Terms text without navigation and page scripting."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.headings = []
        self.heading_parts = None
        self.started = False
        self.finished = False
        self.ignored = []

    def handle_starttag(self, tag, attrs):
        if self.finished:
            return

        if tag in IGNORED_TAGS:
            self.ignored.append(tag)
            return

        if self.ignored:
            return

        if tag == "h1":
            self.heading_parts = []

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored[-1]:
                self.ignored.pop()
            return

        if tag == "h1" and self.heading_parts is not None:
            heading = " ".join(" ".join(self.heading_parts).split())
            self.heading_parts = None

            if heading == TERMS_HEADINGS[0]:
                self.started = True

            if self.started:
                self.headings.append(heading)
                self.parts.append(heading)

        elif tag == "footer" and self.started:
            self.finished = True

    def handle_data(self, data):
        if self.finished or self.ignored:
            return

        if self.heading_parts is not None:
            self.heading_parts.append(data)

        elif self.started:
            self.parts.append(data)


def terms_fingerprint(html: str) -> str:
    """Hash normalised text from the four Terms sections."""
    if not isinstance(html, str) or not html.strip():
        raise TermsDocumentError("Terms document is empty.")

    parser = TermsContentParser()
    parser.feed(html)
    parser.close()

    if parser.headings != list(TERMS_HEADINGS):
        raise TermsDocumentError(
            "The DAT-o-MATIC Terms document structure "
            "is missing or has changed. Manual review is required."
        )

    text = " ".join(" ".join(parser.parts).split())

    if len(text) < 100:
        raise TermsDocumentError(
            "The DAT-o-MATIC Terms document appears incomplete."
        )

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_accepted_terms_hash(path: Path) -> str | None:
    """Read the fingerprint of the last successfully accepted Terms."""
    path = Path(path)

    if not path.exists():
        return None

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise TermsDocumentError(
            "Cannot read the saved Terms acceptance record."
        ) from error

    if (
        not isinstance(data, dict)
        or data.get("schema_version") != 1
        or data.get("terms_url") != DATOMATIC_TERMS_URL
    ):
        raise TermsDocumentError(
            "Saved Terms acceptance record is invalid."
        )

    fingerprint = data.get("accepted_sha256")

    if (
        not isinstance(fingerprint, str)
        or re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None
    ):
        raise TermsDocumentError(
            "Saved Terms fingerprint is invalid."
        )

    return fingerprint


def save_accepted_terms_hash(path: Path, fingerprint: str) -> None:
    """Atomically record successfully accepted Terms."""
    if (
        not isinstance(fingerprint, str)
        or re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None
    ):
        raise TermsDocumentError(
            "Cannot save an invalid Terms fingerprint."
        )

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    record = {
        "schema_version": 1,
        "terms_url": DATOMATIC_TERMS_URL,
        "accepted_sha256": fingerprint,
        "accepted_at": datetime.now(
            timezone.utc
        ).isoformat(),
    }

    temporary_path = None

    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(record, temporary, indent=2)
            temporary.write("\n")

        temporary_path.replace(path)

    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)




def fetch_current_terms_fingerprint(session) -> str:
    """Retrieve and fingerprint the current DAT-o-MATIC Terms.

    Uses the session's protected HTTP opener. This performs
    a GET request only and never submits Terms acceptance.
    """
    request = Request(
        DATOMATIC_TERMS_URL,
        headers={"User-Agent": "dat-curator/0.7"},
        method="GET",
    )

    with session.opener.open(request, timeout=60) as response:
        html = response.read().decode(
            "utf-8",
            errors="replace",
        )

    return terms_fingerprint(html)


def check_terms_review_required(
    session,
    acceptance_path: Path,
) -> tuple[str, bool]:
    """Return (current_fingerprint, review_required).

    A first-time user or changed Terms document requires review.
    Unchanged previously accepted Terms do not.
    """
    current_fingerprint = fetch_current_terms_fingerprint(
        session
    )

    accepted_fingerprint = load_accepted_terms_hash(
        acceptance_path
    )

    review_required = (
        accepted_fingerprint != current_fingerprint
    )

    return current_fingerprint, review_required


def accept_current_terms(
    session,
    acceptance_path: Path,
    *,
    confirmed: bool,
    reviewed_fingerprint: str | None = None,
) -> bool:
    """Accept Terms only with consent and required review.

    The interface must obtain explicit user confirmation.
    When review is required, it must also obtain an explicit
    acknowledgement for the current document fingerprint.

    The acceptance record is saved only after the website
    verifies acceptance and the document remains unchanged.
    """
    if confirmed is not True:
        return False

    current_fingerprint, review_required = (
        check_terms_review_required(
            session,
            acceptance_path,
        )
    )

    if review_required:
        if reviewed_fingerprint != current_fingerprint:
            raise TermsReviewRequired(
                "The current DAT-o-MATIC Terms must be "
                "reviewed and acknowledged before acceptance."
            )

    accepted = session.accept_terms(confirmed=True)

    if accepted is not True:
        raise TermsDocumentError(
            "DAT-o-MATIC did not verify Terms acceptance."
        )

    # Check that the document has not changed during acceptance.
    verified_fingerprint = fetch_current_terms_fingerprint(
        session
    )

    if verified_fingerprint != current_fingerprint:
        raise TermsReviewRequired(
            "The DAT-o-MATIC Terms changed during acceptance. "
            "The acceptance record has not been updated."
        )

    save_accepted_terms_hash(
        acceptance_path,
        verified_fingerprint,
    )

    return True
