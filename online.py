"""Poll HTTP feeds on Qt's event loop and publish plain text snapshots."""
from dataclasses import dataclass
import json
import re
from time import monotonic

from PySide6.QtCore import QObject, QTimer, QUrl
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest, QNetworkReply

LIMIT = 256 * 1024
FIELD = re.compile(r"\{([^{}]+)\}")


def validate(url, pattern):
    target = QUrl(url, QUrl.ParsingMode.StrictMode)
    if (not target.isValid() or target.scheme() not in ("http", "https")
            or not target.host() or target.userInfo()):
        raise ValueError("Enter an HTTP or HTTPS URL without login details.")
    rest = FIELD.sub("", pattern)
    if not FIELD.search(pattern) or "{" in rest or "}" in rest:
        raise ValueError("Include a field such as {value} or {data.0.minutes}.")
    return target


def extract(raw, pattern, content_type=""):
    text = raw.decode("utf-8-sig").strip()
    if "html" in content_type.lower() or text.lower().startswith(("<!doctype html", "<html")):
        raise ValueError("Use a text or JSON endpoint instead of an HTML page.")
    if "json" in content_type.lower() or ("text/plain" not in content_type.lower() and text.startswith(("{", "["))):
        obj = json.loads(text)
    else:
        obj = text

    def lookup(match):
        path = match.group(1)
        item = obj
        if path != "value" or isinstance(item, (list, dict)):
            for part in path.split("."):
                if isinstance(item, dict) and part in item:
                    item = item[part]
                elif isinstance(item, list) and part.isdecimal() and len(part) < 9 and int(part) < len(item):
                    item = item[int(part)]
                else:
                    raise ValueError(f"Missing field {path}")
        if item is None or isinstance(item, (dict, list)):
            raise ValueError(f"Select a single value for {path}")
        if isinstance(item, str) and not item.strip():
            raise ValueError(f"Empty field {path}")
        return str(item)[:1024]

    value = " ".join(FIELD.sub(lookup, pattern).split())[:1024]
    if not value:
        raise ValueError("Empty result")
    value.encode("utf-8")
    return value


@dataclass
class Feed:
    reply: QNetworkReply | None = None
    completed: float = 0
    raw: bytes | None = None
    mime: str = ""
    error: str = ""


class Feeds(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.network = QNetworkAccessManager(self)
        self.feeds = {}
        self.wanted = {}
        self.good = {}
        self.errors = {}

    def update(self, regions):
        """Call from the UI timer. Only the UI thread owns these caches."""
        wanted = {}
        for r in regions:
            if r.source == "Online text" and r.url:
                key = (r.url, r.pattern)
                wanted[key] = min(wanted.get(key, r.refresh), r.refresh)
        periods = {}
        valid_wanted = {}
        for (url, pattern), period in wanted.items():
            try:
                validate(url, pattern)
            except ValueError as exc:
                self.errors[url, pattern] = str(exc)
                continue
            valid_wanted[url, pattern] = period
            periods[url] = min(periods.get(url, period), period)
        for url in self.feeds.keys() - periods.keys():
            reply = self.feeds.pop(url).reply
            if reply:
                reply.abort()
        for key in self.good.keys() - valid_wanted.keys():
            del self.good[key]
        for key in self.errors.keys() - wanted.keys():
            del self.errors[key]
        for key in valid_wanted.keys() - self.wanted.keys():
            feed = self.feeds.get(key[0])
            if feed and feed.raw is not None and not feed.error:
                self.resolve(key, feed)
        self.wanted = valid_wanted
        now = monotonic()
        for url, period in periods.items():
            feed = self.feeds.setdefault(url, Feed())
            if feed.reply is None and (not feed.completed or now-feed.completed >= period):
                self.fetch(url, feed)
        return {key: text for key, (text, updated) in self.good.items()
                if now-updated <= 3*wanted[key]}

    def resolve(self, key, feed):
        try:
            text = extract(feed.raw, key[1], feed.mime)
        except (ValueError, RecursionError) as exc:
            self.errors[key] = str(exc)
        else:
            self.good[key] = text, feed.completed
            self.errors.pop(key, None)

    def fetch(self, url, feed):
        request = QNetworkRequest(QUrl(url))
        request.setRawHeader(b"Accept", b"application/json, text/plain")
        request.setRawHeader(b"User-Agent", b"L060ETX2-Writer/1.0")
        request.setTransferTimeout(8000)
        reply = self.network.get(request)
        feed.reply = reply
        reply.setReadBufferSize(LIMIT + 1)
        timer = QTimer(reply)
        timer.setSingleShot(True)
        timer.timeout.connect(reply.abort)
        timer.start(10000)

        too_large = False

        def limit():
            nonlocal too_large
            if reply.bytesAvailable() > LIMIT:
                too_large = True
                reply.abort()

        def finish():
            timer.stop()
            reply.deleteLater()
            if self.feeds.get(url) is not feed:
                return
            feed.completed = monotonic()
            feed.reply = None
            if too_large or reply.bytesAvailable() > LIMIT:
                feed.error = "Response exceeds 256 KiB"
            elif reply.error() != QNetworkReply.NetworkError.NoError:
                feed.error = reply.errorString()
            else:
                feed.error = ""
                feed.raw = bytes(reply.readAll())
                feed.mime = str(reply.header(QNetworkRequest.KnownHeaders.ContentTypeHeader) or "")
                for key in self.wanted:
                    if key[0] == url:
                        self.resolve(key, feed)

        reply.readyRead.connect(limit)
        reply.finished.connect(finish)

    def status(self, key, snapshot):
        feed = self.feeds.get(key[0])
        error = (feed and feed.error) or self.errors.get(key)
        if error:
            return ("Last value" if key in snapshot else "Fallback") + " · " + error
        if key in snapshot:
            return "Live · " + snapshot[key]
        return "Fetching…" if feed else "Set up the source or play the playlist to refresh."
