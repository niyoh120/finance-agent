"""Whole-row union with conservative duplicate detection.

News and the economic calendar merge the rows of several sources. Every row
is kept **whole** (all of its fields come from one source, so the ``source``
column stays truthful) and a duplicate group keeps the row of the source that
comes first in the fixed precedence order.

Matching is deliberately conservative. Two rows are the same article/event
only when a strong key matches:

- news: the same effective article URL, or the same UTC publication day
  **and** the same normalized full title;
- calendar: the same UTC minute, the same normalized region code and the same
  normalized full indicator name (period / yoy / sa qualifiers included).

A shared title prefix is only a *candidate*: rows whose titles share the first
50 characters but differ afterwards are both kept. Rows without a usable key
are always kept.

``record["_meta"]`` carries ``match`` (why a news row is in the result) and,
for information, ``duplicates`` = the sources whose rows were collapsed into
this one, so a caller can see what the union hid.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

#: A shared title prefix of this length only makes rows duplicates *candidates*.
TITLE_PREFIX_CANDIDATE_CHARS = 50
_WHITESPACE_RE = re.compile(r"\s+")
_UTC = timezone.utc


def normalize_title(title: str | None) -> str:
    """Case-folded, typography-folded, whitespace-collapsed full title."""
    text = unicodedata.normalize("NFKC", str(title or ""))
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    text = text.replace("—", "-").replace("–", "-").replace("…", "...")
    return _WHITESPACE_RE.sub(" ", text).strip().casefold()


def title_key(title: str | None) -> str:
    """Comparison key of a full title.

    Letters (Latin and CJK), digits and the meaningful symbols ``%``, ``$``,
    ``+``, ``-``, ``/`` are kept so ``Q3 EPS +12%`` and ``Q3 EPS -12%`` stay
    different. Other punctuation and whitespace are dropped **between words**
    (``Apple: Q3 beats!`` == ``Apple Q3 beats``) but become a ``|`` between
    two tokens where a boundary carries meaning: ``1.2%`` vs ``12%``,
    ``Ratio 1 2`` vs ``Ratio 12``. A word boundary (``beats!`` vs ``beats``)
    has no such meaning.
    """
    folded = normalize_title(title)
    out: list[str] = []
    dropped: list[str] = []  # non-kept characters since the last emitted one
    for char in folded:
        if char.isalnum() or char in "%$+-/":
            if dropped and out:
                previous = out[-1]
                if previous.isdigit() and char.isdigit():
                    # A separator between two digits changes the number's reading ("1.250" is 1.25
                    # in the US and 1250 in Europe; "1 2" vs "12"): keep the separator itself.
                    out.append(next((d for d in dropped if d in ".,:"), "|"))
                elif _is_word_boundary(previous, char):
                    out.append("_")  # "Here: Earnings" vs "Nowhere: Earnings"
            out.append(char)
            dropped = []
        else:
            dropped.append(char)
    return "".join(out)


def _is_word_boundary(previous: str, char: str) -> bool:
    """A dropped separator between two letters is a word boundary (Latin scripts; CJK needs no spaces)."""
    return _is_latin_letter(previous) and _is_latin_letter(char)


def _is_latin_letter(char: str) -> bool:
    return char.isalpha() and char.isascii()


def title_prefix(title: str | None, size: int = TITLE_PREFIX_CANDIDATE_CHARS) -> str:
    return title_key(title)[:size]


#: Query parameters that only track the click; dropping them cannot merge two articles.
_TRACKING_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "fbclid",
        "gclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "ref",
        "ref_src",
        "source",
        "oc",
        "spm",
        "from",
        "_hsenc",
        "_hsmi",
        "mkt_tok",
        "ito",
        "trk",
        "wt_mc",
    }
)


def canonical_url(url: str | None) -> str | None:
    """Effective article URL.

    Scheme/host are lower-cased (``www.`` dropped), default ports, the
    fragment and known click-tracking parameters are removed. A query that
    identifies the article (``?id=...``, ``?p=...``, path-less redirects) is
    kept: Finnhub serves every article from ``/api/news?id=<id>``, so dropping
    the query would collapse the whole feed into one "article".
    """
    raw = str(url or "").strip()
    if "://" not in raw:
        return None
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return None
    if not host or any(c.isspace() for c in host):
        return None  # "https://not a host/x": not a link to an article, so never an identity
    if host.startswith("www."):
        host = host[4:]
    default = {"https": 443, "http": 80}.get(parts.scheme.lower())
    netloc = host if port is None or port == default else f"{host}:{port}"
    identity = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_PARAMS and not k.lower().startswith("utm_") and k.lower() != "utm"
    ]
    identity.sort()
    query = urlencode(identity, quote_via=quote)
    return urlunsplit((parts.scheme.lower(), netloc, parts.path.rstrip("/"), query, "")) or None


Key = tuple[Any, ...]


def _content_identity(row: dict[str, Any]) -> Key:
    """Everything but the bookkeeping keys: two rows of one source are duplicates only if this is equal."""
    return tuple(sorted((k, str(v)) for k, v in row.items() if k not in ("_meta", "event_id")))


def dedupe_rows(
    rows: Iterable[dict[str, Any]],
    *,
    precedence: list[str],
    strong_key: Callable[[dict[str, Any]], Key | None],
    alternate_keys: Callable[[dict[str, Any]], list[Key]] | None = None,
    cross_source_only: bool = False,
) -> list[dict[str, Any]]:
    """Keep one whole row per duplicate group; the first source in *precedence* wins.

    ``strong_key`` returns the identity of a row (``None`` = always keep).
    ``alternate_keys`` returns extra identities (e.g. the URL) that also make
    two rows the same article. Rows sharing any key form one group (union-find,
    so a row that shares its URL with one row and its title with another joins
    both). With ``cross_source_only`` the key only joins rows of **different**
    sources; two rows of one source merge only when their whole content is
    identical (a repeated page), so a same-source revision (``actual`` 0 -> 1)
    is never folded. The output preserves the input order of the surviving
    rows; each survivor gets ``_meta.duplicates`` listing the other sources
    collapsed into it.
    so a row that shares its URL with one row and its title with another joins
    both). The output preserves the input order of the surviving rows; each
    survivor gets ``_meta.duplicates`` listing the other sources collapsed
    into it.
    """
    rank = {name: index for index, name in enumerate(precedence)}
    fallback = len(precedence)

    def _rank(row: dict[str, Any]) -> int:
        return rank.get(str(row.get("source")), fallback)

    items: list[dict[str, Any]] = []
    parent: list[int] = []
    by_key: dict[Key, int] = {}

    def _find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for index, raw in enumerate(rows):
        row = dict(raw)
        row["_meta"] = dict(row.get("_meta") or {})
        keys = [strong_key(row)] + list(alternate_keys(row) if alternate_keys else [])
        keys = [key for key in keys if key is not None]
        items.append(row)
        parent.append(index)
        if cross_source_only:
            # Same source + identical content = a repeated page (merge). Same
            # source + same key but different content = a revision (keep both):
            # the shared key is remembered per source so a later *other* source
            # with that key still joins the first row that had it.
            keys.append(("content", str(row.get("source")), _content_identity(row)))
            for key in list(keys):
                if key[0] == "content":
                    continue
                source_tagged = ("same-source", str(row.get("source")), key)
                if source_tagged in by_key:
                    keys.remove(key)  # already represented by an earlier row of this source
                else:
                    by_key[source_tagged] = index
        for key in keys:
            if key in by_key:
                _union(index, by_key[key])
            else:
                by_key[key] = index

    best: dict[int, int] = {}
    for index, row in enumerate(items):
        root = _find(index)
        if (
            root not in best
            or _rank(row) < _rank(items[best[root]])
            or (_rank(row) == _rank(items[best[root]]) and index < best[root])
        ):
            best[root] = index

    collapsed: dict[int, list[str]] = {}
    for index, row in enumerate(items):
        root = _find(index)
        winner = best.get(root, index)
        if winner != index:
            collapsed.setdefault(winner, []).append(str(row.get("source")))

    survivors: list[dict[str, Any]] = []
    for index, row in enumerate(items):
        if best.get(_find(index), index) == index:
            others = _ordered_unique(collapsed.get(index, []))
            if others:
                row["_meta"]["duplicates"] = others
            survivors.append(row)
    return survivors


def _ordered_unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(values))


# --------------------------------------------------------------------------- #
# News-specific identities
# --------------------------------------------------------------------------- #


def news_day_title_key(row: dict[str, Any]) -> Key | None:
    """Strong identity for a news row: UTC publication day + full normalized title."""
    moment = row.get("date")
    title = title_key(row.get("title"))
    if not isinstance(moment, datetime) or not title:
        return None
    day = moment if moment.tzinfo is None else moment.astimezone(_UTC)
    return (day.date() if moment.tzinfo is None else day.date(), title)


def news_url_key(row: dict[str, Any]) -> list[Key]:
    """Identity by effective article URL; only ``http``/``https`` links count."""
    url = canonical_url(row.get("url"))
    if url and urlsplit(url).scheme in ("http", "https"):
        return [("url", url)]
    return []


# --------------------------------------------------------------------------- #
# Calendar-specific identities
# --------------------------------------------------------------------------- #

_REGION_ALIASES: dict[str, str] = {
    "us": "US",
    "usa": "US",
    "united states": "US",
    "united states of america": "US",
    "美國": "US",
    "美国": "US",
    "america": "US",
    "cn": "CN",
    "china": "CN",
    "中國": "CN",
    "中国": "CN",
    "prc": "CN",
    "mainland china": "CN",
    "hk": "HK",
    "hong kong": "HK",
    "hong kong sar": "HK",
    "中國香港": "HK",
    "中国香港": "HK",
    "香港": "HK",
    "tw": "TW",
    "taiwan": "TW",
    "taiwan, china": "TW",
    "中國臺灣": "TW",
    "中国台湾": "TW",
    "臺灣": "TW",
    "台湾": "TW",
    "jp": "JP",
    "japan": "JP",
    "日本": "JP",
    "kr": "KR",
    "south korea": "KR",
    "korea": "KR",
    "南韓": "KR",
    "韩国": "KR",
    "gb": "GB",
    "uk": "GB",
    "united kingdom": "GB",
    "英國": "GB",
    "英国": "GB",
    "britain": "GB",
    "de": "DE",
    "germany": "DE",
    "德國": "DE",
    "德国": "DE",
    "fr": "FR",
    "france": "FR",
    "法國": "FR",
    "法国": "FR",
    "it": "IT",
    "italy": "IT",
    "義大利": "IT",
    "意大利": "IT",
    "es": "ES",
    "spain": "ES",
    "西班牙": "ES",
    "ca": "CA",
    "canada": "CA",
    "加拿大": "CA",
    "au": "AU",
    "australia": "AU",
    "澳大利亞": "AU",
    "澳大利亚": "AU",
    "澳洲": "AU",
    "nz": "NZ",
    "new zealand": "NZ",
    "紐西蘭": "NZ",
    "新西兰": "NZ",
    "ch": "CH",
    "switzerland": "CH",
    "瑞士": "CH",
    "se": "SE",
    "sweden": "SE",
    "瑞典": "SE",
    "no": "NO",
    "norway": "NO",
    "挪威": "NO",
    "dk": "DK",
    "denmark": "DK",
    "丹麥": "DK",
    "丹麦": "DK",
    "nl": "NL",
    "netherlands": "NL",
    "荷蘭": "NL",
    "荷兰": "NL",
    "be": "BE",
    "belgium": "BE",
    "比利時": "BE",
    "比利时": "BE",
    "at": "AT",
    "austria": "AT",
    "奧地利": "AT",
    "奥地利": "AT",
    "ie": "IE",
    "ireland": "IE",
    "愛爾蘭": "IE",
    "爱尔兰": "IE",
    "fi": "FI",
    "finland": "FI",
    "芬蘭": "FI",
    "芬兰": "FI",
    "pt": "PT",
    "portugal": "PT",
    "葡萄牙": "PT",
    "gr": "GR",
    "greece": "GR",
    "希臘": "GR",
    "希腊": "GR",
    "tr": "TR",
    "turkey": "TR",
    "土耳其": "TR",
    "ru": "RU",
    "russia": "RU",
    "俄羅斯": "RU",
    "俄罗斯": "RU",
    "in": "IN",
    "india": "IN",
    "印度": "IN",
    "id": "ID",
    "indonesia": "ID",
    "印尼": "ID",
    "印度尼西亞": "ID",
    "sg": "SG",
    "singapore": "SG",
    "新加坡": "SG",
    "my": "MY",
    "malaysia": "MY",
    "馬來西亞": "MY",
    "马来西亚": "MY",
    "th": "TH",
    "thailand": "TH",
    "泰國": "TH",
    "泰国": "TH",
    "ph": "PH",
    "philippines": "PH",
    "菲律賓": "PH",
    "菲律宾": "PH",
    "vn": "VN",
    "vietnam": "VN",
    "越南": "VN",
    "mx": "MX",
    "mexico": "MX",
    "墨西哥": "MX",
    "br": "BR",
    "brazil": "BR",
    "巴西": "BR",
    "za": "ZA",
    "south africa": "ZA",
    "南非": "ZA",
    "eu": "EU",
    "eurozone": "EU",
    "euro area": "EU",
    "eu区": "EU",
    "歐盟": "EU",
    "欧盟": "EU",
    "g7": "G7",
    "g20": "G20",
    "opec": "OPEC",
}


def normalize_region(value: str | None) -> str:
    """Canonical region code (``US``/``CN``/``EU``...) for an ISO code, country name or Futu label."""
    text = str(value or "").strip()
    if not text:
        return ""
    return _REGION_ALIASES.get(text.casefold(), text.upper())


def normalize_event_name(name: str | None) -> str:
    """Normalized indicator name that still tells period/percent/seasonal variants apart.

    The title key already keeps digits and ``%``; this only folds a few
    presentation variants (``MoM`` vs ``m/m``) so the *same* indicator matches
    across sources while ``CPI YoY`` and ``CPI MoM`` remain distinct.
    """
    key = title_key(name)
    for src, dst in (("m/m", "mom"), ("q/q", "qoq"), ("y/y", "yoy")):
        key = key.replace(src, dst)
    return key


def calendar_key(row: dict[str, Any]) -> Key | None:
    """Strong identity for a calendar row: UTC minute + region code + full indicator name."""
    moment = row.get("date")
    if not isinstance(moment, datetime):
        return None  # date-only granularity: never minute-matched across sources
    region = normalize_region(row.get("country"))
    event = normalize_event_name(row.get("event"))
    if not event or not region:
        return None  # identity uncertain without the region: keep the row
    minute = moment.replace(tzinfo=_UTC) if moment.tzinfo is None else moment.astimezone(_UTC)
    return minute.replace(second=0, microsecond=0), region, event


__all__ = [
    "TITLE_PREFIX_CANDIDATE_CHARS",
    "calendar_key",
    "canonical_url",
    "dedupe_rows",
    "news_day_title_key",
    "news_url_key",
    "normalize_event_name",
    "normalize_region",
    "normalize_title",
    "title_key",
    "title_prefix",
]
