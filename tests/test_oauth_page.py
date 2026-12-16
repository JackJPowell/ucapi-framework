"""Self-contained callback HTML, CSP, and escaped integration labels."""

import base64
import hashlib
import re
from html.parser import HTMLParser

import pytest

from ucapi_framework import OAuthCallbackOptions, OAuthCallbackSession
from ucapi_framework._oauth_page import PAGE_CSP, render_callback_page


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.attributes = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attributes.extend(attrs)


@pytest.mark.parametrize("received", [False, True])
def test_complete_document_with_no_external_assets_or_scripts(received):
    html = render_callback_page(
        "Daikin OneCTA",
        "Sign-in received" if received else "Authorization was denied",
        "Return to setup.",
        received=received,
    )
    page = Page()
    page.feed(html)
    assert html.startswith("<!doctype html>") and html.rstrip().endswith("</html>")
    assert {"html", "head", "body", "main", "h1", "h2", "style"} <= set(page.tags)
    assert (
        "script" not in page.tags and "link" not in page.tags and "img" not in page.tags
    )
    assert not any(
        name in ("href", "src") or name.startswith("on") for name, _ in page.attributes
    )
    assert ("name", "viewport") in page.attributes
    assert "prefers-color-scheme: dark" in html and "max-width: 600px" in html
    assert "Daikin OneCTA" in html and "Remote Connect" in html


def test_stylesheet_is_permitted_by_exact_csp_hash():
    html = render_callback_page(
        "Integration", "Sign-in received", "Return to setup.", received=True
    )
    match = re.search(r"<style>(.*?)</style>", html, flags=re.DOTALL)
    assert match is not None
    style = match.group(1)
    digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
    assert f"style-src 'sha256-{digest}'" in PAGE_CSP
    assert "default-src 'none'" in PAGE_CSP and "'unsafe-inline'" not in PAGE_CSP


def test_dynamic_page_text_is_escaped():
    label = '<img src=x onerror="alert(1)">'
    html = render_callback_page(
        label, "<script>bad</script>", "</style><script>bad</script>"
    )
    page = Page()
    page.feed(html)
    assert "img" not in page.tags and "script" not in page.tags
    assert "&lt;img" in html and "&lt;script&gt;" in html


@pytest.mark.parametrize("status", [200, 400, 403, 410])
def test_browser_responses_are_html_with_existing_security_headers(status):
    session = OAuthCallbackSession(OAuthCallbackOptions(integration_name="Daikin"))
    response = session._browser_response(
        "Sign-in received",
        "Return to integration setup and click Continue.",
        status=status,
        received=status == 200,
    )
    assert response.status == status and response.content_type == "text/html"
    assert response.charset == "utf-8"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["Content-Security-Policy"] == PAGE_CSP
    assert response.text is not None
    assert session.state not in response.text and session._proof not in response.text
