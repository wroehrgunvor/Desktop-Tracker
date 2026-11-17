"""Read the files the desk actually receives: Outlook .msg, .eml, and loose PDF / text files.

Everything is read-only. A file becomes a Message: subject, sender, sent time, plain-text body and the
text of any PDF / text attachments. A PDF on its own (an inspection report, a broker's confirmation) becomes
a Message whose body is the PDF's text and whose subject is the file name. Tables come out as one cell per
line, which is what the parsers in intake.py expect.
"""
from __future__ import annotations

import email
import email.policy
import email.utils
import html as html_lib
import io
import re
import struct
import warnings
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

MAX_TEXT = 400_000
MAX_PDF_PAGES = 40
TEXT_ATTACHMENTS = (".pdf", ".txt", ".csv", ".htm", ".html")
SUPPORTED = (".msg", ".eml", ".pdf", ".txt")


class Unreadable(Exception):
    """The file exists but its contents could not be read (message is safe to show to the user)."""


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def html_to_text(raw) -> str:
    text = raw if isinstance(raw, str) else _decode(raw)
    text = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", "", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|tr|td|th|li|h[1-6]|table)\s*>", "\n", text)
    text = re.sub(r"(?s)<[^>]+>", "", text)
    return html_lib.unescape(text)


def tidy(text: str) -> str:
    """Normalise line ends and odd spaces; collapse runs of blank lines."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ").replace("\u200b", "")
    out, blank = [], False
    for line in text.split("\n"):
        line = line.rstrip()
        if not line.strip():
            if not blank:
                out.append("")
            blank = True
        else:
            out.append(line)
            blank = False
    return "\n".join(out).strip()[:MAX_TEXT]


def _pdf_pages(data: bytes) -> list[str]:
    """The text of each page. Raises when the file cannot be opened."""
    from pypdf import PdfReader
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise Unreadable("The PDF is password-protected, so it cannot be read.")
        return [page.extract_text() or "" for page in reader.pages[:MAX_PDF_PAGES]]


def pdf_text(data: bytes) -> str:
    """Text of a PDF attached to an email; empty when it cannot be read."""
    try:
        return tidy("\n".join(_pdf_pages(data)))
    except Exception:  # noqa: BLE001 - a damaged attachment must not stop the email from being read
        return ""


def _read_pdf(path: Path) -> "Message":
    """A PDF on its own (an inspection report, a broker's confirmation): its text is the message body."""
    try:
        import pypdf  # noqa: F401
    except ImportError:
        raise Unreadable("Reading PDF files needs the 'pypdf' package. "
                         "Run: .venv\\Scripts\\python.exe -m pip install -r requirements.txt") from None
    pages = _pdf_pages(path.read_bytes())
    text = tidy("\n".join(pages))
    if not text:
        raise Unreadable(f"{path.name} is a scan (pictures of the pages, with no text in them), so it cannot be read.")
    return Message(subject=path.stem, body=text, is_mail=False, pages=len(pages))


@dataclass
class Attachment:
    name: str
    data: bytes = b""
    preset_text: str | None = None
    _text: str | None = field(default=None, repr=False)

    def text(self) -> str:
        if self._text is None:
            suffix = Path(self.name).suffix.lower()
            if self.preset_text is not None:
                self._text = self.preset_text
            elif suffix == ".pdf":
                self._text = pdf_text(self.data)
            elif suffix in (".htm", ".html"):
                self._text = tidy(html_to_text(self.data))
            elif suffix in (".txt", ".csv"):
                self._text = tidy(_decode(self.data))
            else:
                self._text = ""
        return self._text


@dataclass
class Message:
    subject: str = ""
    sender_name: str = ""
    sender_email: str = ""
    sent: datetime | None = None
    body: str = ""
    attachments: list[Attachment] = field(default_factory=list)
    is_mail: bool = True  # False for a loose PDF or text file
    pages: int | None = None  # pages read, for a loose PDF

    @property
    def sender_domain(self) -> str:
        return self.sender_email.rsplit("@", 1)[-1].lower() if "@" in self.sender_email else ""

    def attachment_text(self) -> str:
        return "\n".join(t for t in (a.text() for a in self.attachments) if t)

    def full_text(self) -> str:
        return "\n".join(t for t in (self.subject, self.body, self.attachment_text()) if t)


# --------------------------------------------------------------------------- Outlook .msg

def _prop(ole, base: list[str], tag: str):
    """A string (or bytes) MAPI property stored as its own stream."""
    for suffix in ("001F", "001E", "0102"):
        name = base + [f"__substg1.0_{tag}{suffix}"]
        if ole.exists(name):
            data = ole.openstream(name).read()
            if suffix == "001F":
                return data.decode("utf-16-le", errors="replace").rstrip("\x00")
            if suffix == "001E":
                return data.decode("cp1252", errors="replace").rstrip("\x00")
            return data
    return None


def _text_prop(ole, base, tag) -> str:
    value = _prop(ole, base, tag)
    return value if isinstance(value, str) else ""


def _times(ole, base: list[str], header_len: int) -> dict[int, datetime]:
    """Date properties live in the fixed-width property stream: 16-byte entries after a header."""
    name = base + ["__properties_version1.0"]
    if not ole.exists(name):
        return {}
    data = ole.openstream(name).read()
    out = {}
    for offset in range(header_len, len(data) - 15, 16):
        prop_type, prop_id = struct.unpack_from("<HH", data, offset)
        if prop_type == 0x0040:  # PT_SYSTIME: 100 ns ticks since 1601 (UTC)
            (ticks,) = struct.unpack_from("<Q", data, offset + 8)
            if 0 < ticks < 0x7FFFFFFFFFFFFFFF:
                try:
                    out[prop_id] = datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=ticks // 10)
                except OverflowError:
                    pass
    return out


def _local(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


def _msg_from_storage(ole, base: list[str], header_len: int = 32) -> Message:
    body = _prop(ole, base, "1000")
    if not isinstance(body, str) or not body.strip():
        html = _prop(ole, base, "1013")
        body = html_to_text(html) if html else ""
    times = _times(ole, base, header_len)
    sent = times.get(0x0039) or times.get(0x0E06)  # client submit time, else delivery time
    if sent is None:
        match = re.search(r"(?im)^Date:\s*(.+)$", _text_prop(ole, base, "007D"))
        if match:
            try:
                sent = email.utils.parsedate_to_datetime(match.group(1).strip())
            except (TypeError, ValueError):
                sent = None
    message = Message(
        subject=_text_prop(ole, base, "0037").strip(),
        sender_name=_text_prop(ole, base, "0C1A").strip(),
        sender_email=(_text_prop(ole, base, "5D01") or _text_prop(ole, base, "0C1F")).strip(),
        sent=_local(sent),
        body=tidy(body),
    )
    depth = len(base)
    folders = sorted({entry[depth] for entry in ole.listdir(streams=True, storages=True)
                      if len(entry) > depth and entry[:depth] == base
                      and entry[depth].startswith("__attach_version1.0_")})
    for folder in folders:
        at = base + [folder]
        name = (_text_prop(ole, at, "3707") or _text_prop(ole, at, "3704") or _text_prop(ole, at, "3001")).strip()
        embedded = at + ["__substg1.0_3701000D"]
        if ole.exists(embedded):  # an email attached to the email
            inner = _msg_from_storage(ole, embedded, header_len=24)
            message.attachments.append(Attachment(name=(name or inner.subject or "attached email"),
                                                  preset_text=inner.full_text()))
            continue
        if Path(name).suffix.lower() not in TEXT_ATTACHMENTS:
            continue  # signature images and the like
        data = _prop(ole, at, "3701")
        if isinstance(data, bytes):
            message.attachments.append(Attachment(name=name, data=data))
    return message


def _read_msg(path: Path) -> Message:
    try:
        import olefile
    except ImportError:
        raise Unreadable("Reading Outlook .msg files needs the 'olefile' package. "
                         "Run: .venv\\Scripts\\python.exe -m pip install -r requirements.txt") from None
    if not olefile.isOleFile(str(path)):
        raise Unreadable(f"{path.name} is not an Outlook message file")
    with olefile.OleFileIO(str(path)) as ole:
        return _msg_from_storage(ole, [])


# --------------------------------------------------------------------------- .eml and loose files

def _read_eml(path: Path) -> Message:
    with open(path, "rb") as f:
        msg = email.message_from_binary_file(f, policy=email.policy.default)
    body = ""
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
        if part is not None:
            content = part.get_content()
            body = html_to_text(content) if part.get_content_type() == "text/html" else str(content)
    except (LookupError, ValueError, KeyError):
        body = ""
    name, address = email.utils.parseaddr(str(msg.get("from", "")))
    sent = None
    if msg.get("date"):
        try:
            sent = email.utils.parsedate_to_datetime(str(msg["date"]))
        except (TypeError, ValueError):
            sent = None
    message = Message(subject=str(msg.get("subject", "")).strip(), sender_name=name, sender_email=address,
                      sent=_local(sent), body=tidy(body))
    for part in msg.iter_attachments():
        filename = part.get_filename() or ""
        if Path(filename).suffix.lower() in TEXT_ATTACHMENTS:
            message.attachments.append(Attachment(name=filename, data=part.get_payload(decode=True) or b""))
    return message


def read(path) -> Message | None:
    """Parse a file into a Message. Returns None for file types that are not read (spreadsheets, images...)."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED:
        return None
    try:
        if suffix == ".msg":
            return _read_msg(path)
        if suffix == ".eml":
            return _read_eml(path)
        if suffix == ".pdf":
            return _read_pdf(path)
        return Message(subject=path.stem, body=tidy(_decode(path.read_bytes())), is_mail=False)
    except Unreadable:
        raise
    except OSError as exc:
        raise Unreadable(f"Could not open {path.name}: {exc}") from None
    except Exception as exc:  # noqa: BLE001 - corrupt or unusual files should produce a message, not a crash
        raise Unreadable(f"Could not read {path.name}: {exc}") from None
