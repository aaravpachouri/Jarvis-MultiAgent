from agents.search_agent import agent as search


def test_non_http_search_endpoint_is_ignored(monkeypatch):
    seen = {}

    class Boom(Exception):
        pass

    def fake_urlopen(request, timeout=None):
        seen["url"] = request.full_url
        raise Boom

    monkeypatch.setattr(search, "urlopen", fake_urlopen)
    monkeypatch.setenv("JARVIS_SEARCH_ENDPOINT", "file:///etc/passwd")
    try:
        search._fetch_html("hello", timeout=1)
    except Boom:
        pass
    assert seen["url"].startswith(("http://", "https://"))
