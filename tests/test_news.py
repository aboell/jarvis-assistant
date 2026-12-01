from jarvis.tools import news

FEED = """<?xml version="1.0"?><rss><channel>
<item><title>Army to detonate explosives in Iowa despite court order</title><link>https://bbc.co.uk/a1</link>
<description>Short BBC summary.</description></item>
<item><title>Democrats clinch 258 House seats in record win</title><link>https://www.nytimes.com/x</link>
<description>After sweeping midterm wins, Democrats secured the largest House majority.</description></item>
<item><title>Artificial Intelligence</title><link>https://www.nytimes.com/topic</link></item>
</channel></rss>"""


class Resp:
    def __init__(self, text, status=200):
        self.text, self.status_code = text, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def test_headlines_numbered_and_followup(monkeypatch):
    monkeypatch.setattr(news._http, "get", lambda url, **k: Resp(FEED))
    monkeypatch.setattr(news, "_extract", lambda url, timeout=10: "Body text. " * 100 if "bbc" in url else "")
    headlines, article = news.make_tools({"top": ["https://feed"]}, 5)
    out = headlines()
    assert "1. Army to detonate" in out and "2. Democrats clinch" in out
    assert "Artificial Intelligence (" not in out          # topic page skipped
    assert "Source: BBC" in article(number=1)
    assert "Army to detonate" in article(about="the explosives one in Iowa")


def test_paywalled_story_without_alternative_is_not_padded(monkeypatch):
    monkeypatch.setattr(news._http, "get", lambda url, **k: Resp(FEED))
    monkeypatch.setattr(news, "_extract", lambda url, timeout=10: "")
    headlines, article = news.make_tools({"top": ["https://feed"]}, 5)
    headlines()
    out = article(number=2)
    assert "Only this short summary" in out and "without adding details" in out


def test_same_story():
    assert news._same_story("Democrats Clinch 258 House Seats, a Record",
                            "With 258 seats, Democrats clinch largest House majority since 1992")
    assert not news._same_story("Democrats Clinch 258 House Seats", "Rattlesnake swims through Florida floodwater")


def test_bing_redirect_unwrapped():
    u = "http://www.bing.com/news/apiclick.aspx?ref=FexRss&url=https%3a%2f%2fexample.com%2fstory&c=1"
    assert news._real_url(u) == "https://example.com/story"
