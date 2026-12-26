import httpx
import pytest

from cybernews import fetch as fetch_module
from cybernews.fetch import USER_AGENT, FetchError, fetch, original_address


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    real = fetch_module.resolve
    monkeypatch.setattr(
        fetch_module, "resolve", lambda host: ["93.184.216.34"] if host.endswith("example.com") else real(host)
    )


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def status_client(code):
    return client(lambda r: httpx.Response(code, text="no"))


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://192.168.1.1/",
        "http://[::1]/",
        "http://169.254.169.254/",
        "http://[::ffff:127.0.0.1]/",
        "http://0.0.0.0/",
        "file:///etc/hosts",
    ],
)
def test_unsafe_addresses_are_refused(url):
    with pytest.raises(FetchError) as e:
        fetch(url)
    assert e.value.reason in {"unsafe_address", "unsupported"}


def test_redirect_to_private_address_is_refused():
    c = client(lambda r: httpx.Response(302, headers={"location": "http://10.0.0.1/"}))
    with pytest.raises(FetchError, match="private"):
        fetch("https://example.com/", client=c)


def test_name_that_resolves_to_a_private_address_is_refused(monkeypatch):
    monkeypatch.setattr(fetch_module, "resolve", lambda host: ["93.184.216.34", "10.0.0.5"])
    with pytest.raises(FetchError, match="private"):
        fetch("https://example.com/", client=status_client(200))


def test_connects_to_the_checked_address_under_the_original_name():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, headers={"content-type": "text/html"}, text="hi")

    result = fetch("https://news.example.com/a?b=1", client=client(handler))
    [request] = seen
    assert request.url.host == "93.184.216.34"
    assert request.headers["host"] == "news.example.com"
    assert request.extensions["sni_hostname"] == "news.example.com"
    assert request.headers["user-agent"] == USER_AGENT
    assert (result.url, result.content_type, result.body) == ("https://news.example.com/a?b=1", "text/html", b"hi")


def test_relative_redirect_is_followed():
    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "/new"})
        return httpx.Response(200, text="moved")

    assert fetch("https://example.com/old", client=client(handler)).url == "https://example.com/new"


def test_endless_redirects_stop():
    with pytest.raises(FetchError):
        fetch("https://example.com/", client=client(lambda r: httpx.Response(302, headers={"location": "/"})))


@pytest.mark.parametrize(
    "code,reason", [(401, "blocked"), (403, "blocked"), (429, "blocked"), (451, "blocked"), (404, "not_found"), (500, "network")]
)
def test_error_statuses(code, reason):
    with pytest.raises(FetchError) as e:
        fetch("https://example.com/", client=status_client(code))
    assert e.value.reason == reason


def test_large_file_is_refused(monkeypatch):
    monkeypatch.setattr(fetch_module, "MAX_BYTES", 10)
    with pytest.raises(FetchError) as e:
        fetch("https://example.com/", client=client(lambda r: httpx.Response(200, content=b"x" * 11)))
    assert e.value.reason == "too_large"


def test_timeout_is_explained():
    def slow(request):
        raise httpx.ReadTimeout("slow")

    with pytest.raises(FetchError) as e:
        fetch("https://example.com/", client=client(slow))
    assert e.value.reason == "timeout"


def test_unknown_site_is_explained(monkeypatch):
    def unknown(host):
        raise OSError("no such host")

    monkeypatch.setattr(fetch_module, "resolve", unknown)
    with pytest.raises(FetchError) as e:
        fetch("https://example.com/")
    assert e.value.reason == "network"


@pytest.mark.parametrize("error", [httpx.ConnectTimeout, httpx.ConnectError])
def test_next_address_is_tried_if_the_first_does_not_answer(monkeypatch, error):
    monkeypatch.setattr(fetch_module, "resolve", lambda host: ["2606:2800:220:1::1", "93.184.216.34"])

    def handler(request):
        if ":" in request.url.host:
            raise error("no route")
        return httpx.Response(200, text="hi")

    assert fetch("https://example.com/", client=client(handler)).body == b"hi"


def test_slow_download_that_keeps_moving_is_allowed(monkeypatch):
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(fetch_module.time, "monotonic", lambda: next(clock))

    def chunks():
        for _ in range(8):
            yield b"x"

    assert len(fetch("https://example.com/", client=client(lambda r: httpx.Response(200, content=chunks()))).body) == 8


def test_address_with_accents_is_read():
    seen = []

    def answer(request):
        seen.append((request.headers["host"], request.extensions["sni_hostname"]))
        return httpx.Response(200, text="ok")

    assert fetch("https://m\u00fcnchen.example.com/nachr\u00edcht", client=client(answer)).body == b"ok"
    assert seen == [("xn--mnchen-3ya.example.com",) * 2]


def test_impossible_address_is_explained():
    with pytest.raises(FetchError) as e:
        fetch("https://a\u2028b.example.com/")
    assert e.value.reason == "unsupported"


def test_accents_typed_as_separate_marks_are_understood():
    c = client(lambda r: httpx.Response(200, text=r.headers["host"]))
    assert fetch("https://mu\u0308nchen.example.com/", client=c).body == b"xn--mnchen-3ya.example.com"


APPLE = """<html><head><title>Story</title></head><body><script>
function redirectToUrlAfterTimeout(url, timeout) { setTimeout(function() { redirectToUrl(url) }, timeout) }
redirectToUrlAfterTimeout("%s", 0);</script></body></html>"""


def apple_news(monkeypatch, address):
    monkeypatch.setattr(fetch_module, "resolve", lambda host: ["10.0.0.5"] if host == "inside.example" else ["93.184.216.34"])

    def handler(request):
        html = {"content-type": "text/html"}
        if request.headers["host"] == "apple.news":
            return httpx.Response(200, headers=html, text=APPLE % address)
        return httpx.Response(200, headers=html, text="the article")

    return client(handler)


def test_apple_news_link_leads_to_the_original_article(monkeypatch):
    c = apple_news(monkeypatch, "https://www.example.com/story")
    result = fetch("https://apple.news/Abc", client=c)
    assert (result.url, result.body) == ("https://www.example.com/story", b"the article")
    assert original_address("https://apple.news/Abc", c) == "https://www.example.com/story"
    assert original_address("https://example.com/x", c) == "https://example.com/x"


def test_apple_news_link_to_a_private_address_is_refused(monkeypatch):
    with pytest.raises(FetchError, match="private"):
        fetch("https://apple.news/Abc", client=apple_news(monkeypatch, "http://inside.example/"))


def test_apple_news_article_without_an_original_keeps_its_address(monkeypatch):
    c = apple_news(monkeypatch, "applenews:///Abc")
    assert original_address("https://apple.news/Abc", c) == "https://apple.news/Abc"
    broken = client(lambda r: httpx.Response(500))
    assert original_address("https://apple.news/Abc", broken) == "https://apple.news/Abc"


def test_only_apple_news_pages_can_forward_that_way(monkeypatch):
    monkeypatch.setattr(fetch_module, "resolve", lambda host: ["93.184.216.34"])
    page = client(lambda r: httpx.Response(200, headers={"content-type": "text/html"}, text=APPLE % "https://www.example.com/story"))
    assert fetch("https://other.example.com/", client=page).url == "https://other.example.com/"
