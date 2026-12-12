"""TLS trust for CCS requests: certificates are verified against the macOS trust store.

A corporate TLS-inspection proxy (Netskope, Zscaler, ...) re-signs traffic with a root CA that
IT installs in the System keychain. OpenSSL's bundled ``/etc/ssl/cert.pem`` never contains it, so
a default ``ssl`` context rejects every intercepted request.
"""

from __future__ import annotations

import ssl
import sys
import urllib.request

import truststore

from cc_switcher import http_transport


def _capture_https_handler(monkeypatch) -> dict:
    captured: dict = {}

    def fake_open(self, request, data=None, timeout=None):
        captured["handlers"] = list(self.handlers)
        return "response"

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", fake_open)
    request = urllib.request.Request("https://api.anthropic.com/api/oauth/usage")
    assert http_transport.open_without_user_agent(request, timeout=5) == "response"
    https = [h for h in captured["handlers"] if isinstance(h, urllib.request.HTTPSHandler)]
    assert len(https) == 1
    return https[0]


def test_https_is_verified_against_the_system_trust_store(monkeypatch):
    handler = _capture_https_handler(monkeypatch)
    context = handler._context
    assert isinstance(context, truststore.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_falls_back_to_verified_default_context_without_truststore(monkeypatch):
    monkeypatch.setitem(sys.modules, "truststore", None)  # import raises ImportError
    handler = _capture_https_handler(monkeypatch)
    context = handler._context
    assert type(context) is ssl.SSLContext
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
