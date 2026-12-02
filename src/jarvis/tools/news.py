"""News: read headlines, then summarise or read a chosen article.

Headlines come from RSS feeds (NPR, BBC and the New York Times by default; `[news]` in
config.toml) or, for any other topic, Bing News search RSS. Articles are
fetched and their main text extracted with trafilatura; paywalled or empty
pages fall back to the same story at another outlet, then to the feed summary.
"""

from __future__ import annotations

import html
import logging
import re
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, quote_plus, urlparse

import httpx

from . import ToolRegistry, params
from ..browser import hand_over

log = logging.getLogger(__name__)
logging.getLogger("trafilatura").setLevel(logging.ERROR)   # chatty about every page

# A browser-like agent: several news sites refuse unknown clients.
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
_http = httpx.Client(timeout=10, headers={"User-Agent": _UA}, follow_redirects=True)

DEFAULT_FEEDS = {
    "top": ["https://feeds.npr.org/1001/rss.xml",
            "https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml",
            "https://feeds.bbci.co.uk/news/world/us_and_canada/rss.xml"],
    "new york times": ["https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml"],
    "world": ["https://feeds.bbci.co.uk/news/world/rss.xml", "https://feeds.npr.org/1004/rss.xml"],
    "business": ["https://feeds.npr.org/1006/rss.xml", "https://feeds.bbci.co.uk/news/business/rss.xml"],
    "technology": ["https://feeds.npr.org/1019/rss.xml", "https://feeds.bbci.co.uk/news/technology/rss.xml"],
    "science": ["https://feeds.npr.org/1007/rss.xml", "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml"],
    "health": ["https://feeds.npr.org/1128/rss.xml", "https://feeds.bbci.co.uk/news/health/rss.xml"],
    "politics": ["https://feeds.npr.org/1014/rss.xml"],
}
ALIASES = {
    "": "top", "news": "top", "latest": "top", "headlines": "top", "national": "top", "us": "top",
    "top stories": "top", "today": "top", "international": "world",
    "tech": "technology", "nyt": "new york times", "times": "new york times", "economy": "business", "markets": "business", "finance": "business",
    # for categories added in config.toml (a Bing search on the word if the category isn't there)
    "cyber": "cybersecurity", "cyber security": "cybersecurity", "security": "cybersecurity",
    "infosec": "cybersecurity", "artificial intelligence": "ai", "a.i.": "ai", "sport": "sports",
    "farm": "agriculture", "farming": "agriculture", "ag": "agriculture", "nasa": "space",
    "movies": "entertainment", "hollywood": "entertainment", "celebrity": "entertainment",
}
MIN_ARTICLE = 600          # characters; less than this is a paywall / video page
MAX_SUMMARY_TEXT = 7000
MAX_FULL_TEXT = 12000

_state = {"items": [], "topic": ""}
_lock = threading.Lock()


def _source(url: str) -> str:
    host = urlparse(url).netloc.lower().removeprefix("www.")
    names = {"npr.org": "NPR", "bbc.co.uk": "BBC", "bbc.com": "BBC",
             "apnews.com": "AP", "reuters.com": "Reuters", "nytimes.com": "New York Times",
             "cnn.com": "CNN", "foxnews.com": "Fox News",
             "abcnews.go.com": "ABC News", "abcnews.com": "ABC News", "cbsnews.com": "CBS News",
             "nbcnews.com": "NBC News", "pbs.org": "PBS NewsHour", "aljazeera.com": "Al Jazeera",
             "dw.com": "Deutsche Welle", "thehill.com": "The Hill", "politico.com": "Politico",
             "cnbc.com": "CNBC", "marketwatch.com": "MarketWatch", "arstechnica.com": "Ars Technica",
             "theverge.com": "The Verge", "techcrunch.com": "TechCrunch", "thehackernews.com": "The Hacker News",
             "bleepingcomputer.com": "BleepingComputer", "securityweek.com": "SecurityWeek",
             "darkreading.com": "Dark Reading", "krebsonsecurity.com": "Krebs on Security", "cisa.gov": "CISA",
             "technologyreview.com": "MIT Technology Review", "sciencedaily.com": "ScienceDaily",
             "nasa.gov": "NASA", "space.com": "Space.com", "statnews.com": "STAT", "cbssports.com": "CBS Sports",
             "sports.yahoo.com": "Yahoo Sports", "farmprogress.com": "Farm Progress",
             "variety.com": "Variety", "hollywoodreporter.com": "The Hollywood Reporter"}
    for k, v in names.items():
        if host.endswith(k):
            return v
    return host


def _real_url(link: str) -> str:
    """Bing News wraps article links in a click-tracking redirect."""
    if "bing.com/news/apiclick" in link:
        q = parse_qs(urlparse(link).query)
        if q.get("url"):
            return q["url"][0]
    return link


def _clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    return " ".join(text.split())


def _parse_feed(url: str) -> list[dict]:
    import feedparser

    try:
        r = _http.get(url)
        r.raise_for_status()
    except Exception as e:
        log.warning("news feed %s failed: %s", url, e)
        return []
    out = []
    for e in feedparser.parse(r.text).entries:
        link = _real_url(e.get("link", ""))
        title = _clean(e.get("title", ""))
        if not link or not title:
            continue
        src = e.get("source", {}).get("title") if isinstance(e.get("source"), dict) else None
        out.append({"title": title, "url": link, "source": src or _source(link),
                    "summary": _clean(e.get("summary", ""))[:600],
                    "published": e.get("published", "")})
    return out


def _bing(query: str) -> str:
    return f"https://www.bing.com/news/search?q={quote_plus(query)}&format=rss&mkt=en-US"


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", t.lower())[:60]


def fetch_headlines(feeds: dict, topic: str, count: int) -> list[dict]:
    key = ALIASES.get(topic.strip().lower(), topic.strip().lower())
    urls = feeds.get(key) or [_bing(topic)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        lists = list(pool.map(_parse_feed, urls))
    # interleave the feeds so one source doesn't take every slot
    items, seen = [], set()
    for i in range(max((len(x) for x in lists), default=0)):
        for lst in lists:
            if i < len(lst):
                it = lst[i]
                k = _norm_title(it["title"])
                if k not in seen and len(it["title"].split()) > 3 and not re.search(r"^(watch|video|listen|photos?)\b[:\s]", it["title"], re.I):
                    seen.add(k)
                    items.append(it)
    return items[:count]


def _extract(url: str, timeout: float = 10) -> str:
    import trafilatura

    try:
        r = _http.get(url, timeout=timeout)
        r.raise_for_status()
        return trafilatura.extract(r.text, include_comments=False, include_tables=False) or ""
    except Exception as e:
        log.info("article fetch failed %s: %s", url, e)
        return ""


_STOP = {"the", "and", "for", "with", "that", "this", "from", "after", "over", "into", "about", "says", "say",
         "will", "are", "was", "has", "have", "its", "his", "her", "their", "new", "how", "why", "what"}


def _words(t: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", t.lower()) if len(w) > 2 and w not in _STOP}


def _same_story(a: str, b: str) -> bool:
    """Rough check that two headlines describe the same story."""
    wa, wb = _words(a), _words(b)
    return bool(wa and wb) and len(wa & wb) / min(len(wa), len(wb)) >= 0.4


def fetch_article(item: dict) -> tuple[str, str, str]:
    """(text, source, url) for a headline, trying other outlets if the first is empty."""
    text = _extract(item["url"])
    if len(text) >= MIN_ARTICLE:
        return text, item["source"], item["url"]
    # same story elsewhere (paywall, video page, blocked)
    keywords = " ".join(w for w in re.findall(r"[A-Za-z0-9']+", item["title"]) if w.lower() in _words(w))
    tried = set()
    deadline = time.monotonic() + 8          # don't keep the user waiting
    for q in (keywords, item["title"]):
        for alt in _parse_feed(_bing(q))[:8]:
            host = urlparse(alt["url"]).netloc
            if (alt["url"] in tried or host == urlparse(item["url"]).netloc
                    or not _same_story(item["title"], alt["title"] + " " + alt.get("summary", ""))):
                continue
            left = deadline - time.monotonic()
            if left < 1:
                break
            tried.add(alt["url"])
            t = _extract(alt["url"], timeout=min(5, left))
            if len(t) >= MIN_ARTICLE:
                return t, alt["source"], alt["url"]
    return item.get("summary", ""), item["source"], item["url"]


def _pick(number: int | None, about: str) -> dict | None:
    items = _state["items"]
    if number and 1 <= number <= len(items):
        return items[number - 1]
    if about:
        words = {w for w in re.findall(r"[a-z0-9']+", about.lower()) if len(w) > 2}
        best = max(items, key=lambda it: len(words & set(re.findall(r"[a-z0-9']+", it["title"].lower()))),
                   default=None)
        if best and words & set(re.findall(r"[a-z0-9']+", best["title"].lower())):
            return best
    return None


def make_tools(feeds: dict, default_count: int):
    def news_headlines(topic: str = "", count: int = 0) -> str:
        n = max(1, min(int(count or default_count), 10))
        items = fetch_headlines(feeds, topic, n)
        if not items:
            return f"I couldn't get any {topic or 'news'} headlines right now."
        with _lock:
            _state.update(items=items, topic=topic)
        lines = [f"{i}. {it['title']} ({it['source']})" for i, it in enumerate(items, 1)]
        return ("Headlines" + (f" for {topic}" if topic else "") + ":\n" + "\n".join(lines) +
                "\n\nRead these out briefly: number, headline and source, one per line, no extra commentary. "
                "Then ask which one they'd like to hear more about.")

    def news_article(number: int = 0, about: str = "", mode: str = "summary") -> str:
        with _lock:
            item = _pick(int(number or 0), about)
        if item is None:
            if not about:
                return "Which headline? Give its number or what it was about."
            # not from the last list: find the story by search
            found = _parse_feed(_bing(about))[:1]
            if not found:
                return f"I couldn't find a story about {about}."
            item = found[0]
        if mode == "open":
            if not hand_over(item["url"]):
                webbrowser.open(item["url"])
            return f"Opened \"{item['title']}\" ({item['source']}) in the browser."
        text, source, url = fetch_article(item)
        if source != item["source"] and len(text) >= MIN_ARTICLE:
            text = (f"({item['source']} blocks automated reading; this is the same story from {source}. "
                    f"{item['source']}'s own summary: {item.get('summary', '')})\n\n" + text)
        if not text:
            return f"I couldn't open the article \"{item['title']}\" ({source})."
        if len(text) < MIN_ARTICLE:
            return (f"Article: {item['title']}\nSource: {source}\n\nOnly this short summary is available "
                    f"(the full article couldn't be read): {text}\n\nSay this summary without adding details "
                    "that aren't in it, then offer to open the full article in the browser.")
        full = mode == "full"
        body = text[: MAX_FULL_TEXT if full else MAX_SUMMARY_TEXT]
        how = ("Read this article aloud as written, in plain sentences (no markdown, skip photo captions, "
               "ads and 'read more' lines). If it was cut off, say so at the end."
               if full else
               "Give a spoken overview in 5 to 8 sentences: what happened, who's involved, why it matters, "
               "what's next. Plain sentences, no lists or markdown. Then offer to read the full article.")
        return f"Article: {item['title']}\nSource: {source} ({url})\n\n{body}\n\n{how}"

    return news_headlines, news_article


def register(reg: ToolRegistry, cfg) -> None:
    conf = cfg.raw.get("news", {})
    if not conf.get("enabled", True):
        return
    feeds = {k: list(v) for k, v in DEFAULT_FEEDS.items()}
    feeds.update({k.lower(): list(v) for k, v in conf.get("feeds", {}).items()})
    headlines, article = make_tools(feeds, int(conf.get("count", 5)))
    reg.add(
        "news_headlines",
        "Latest news headlines, numbered. Use for 'what's the news', 'latest updates', 'headlines', "
        "or news on a topic (topics: " + ", ".join(sorted(feeds)) + ", or any search term). "
        "Prefer this over web search for news.",
        params({
            "topic": {"type": "string", "description": "Empty for top stories"},
            "count": {"type": "integer"},
        }),
        headlines,
    )
    reg.add(
        "news_article",
        "Get a news story to summarise or read aloud: a headline from the last news_headlines list "
        "(by number, or words from it), or any story by topic. mode 'summary' (default) for 'tell me more', "
        "'full' for 'read me the article', 'open' to open it in the browser (where the user is signed in to "
        "subscriptions such as the New York Times).",
        params({
            "number": {"type": "integer", "description": "Headline number from the last list"},
            "about": {"type": "string", "description": "Words from the headline, or a topic"},
            "mode": {"type": "string", "enum": ["summary", "full", "open"]},
        }),
        lambda number=0, about="", mode="summary": article(number=number, about=about, mode=mode),
    )
