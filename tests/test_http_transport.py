"""TLS trust for CCS requests: certificates are verified against the macOS trust store.

A corporate TLS-inspection proxy (Netskope, Zscaler, ...) re-signs traffic with a root CA that
IT installs in the System keychain. OpenSSL's bundled ``/etc/ssl/cert.pem`` never contains it, so
a default ``ssl`` context rejects every intercepted request.
"""

from __future__ import annotations

import ssl
import sys
import urllib.request

import pytest
import truststore

from cc_switcher import http_transport

# conftest replaces probe_anthropic with a no-op for every other test; keep the real one here.
_REAL_PROBE = http_transport.probe_anthropic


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


# --- probing and classifying transport failures ---

import urllib.error  # noqa: E402


def _probe_with(monkeypatch, outcome):
    def fake_open(request, *, timeout):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(http_transport, "open_without_user_agent", fake_open)
    return _REAL_PROBE


def _cert_failure():
    return ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate")


def test_classifier_separates_an_untrusted_proxy_certificate_from_being_offline():
    cert = _cert_failure()
    assert http_transport.classify_transport_error(cert) == "tls_untrusted"
    assert http_transport.classify_transport_error(urllib.error.URLError(cert)) == "tls_untrusted"
    assert http_transport.classify_transport_error(urllib.error.URLError("dns failure")) == "network"
    assert http_transport.classify_transport_error(TimeoutError("slow")) == "network"
    assert http_transport.classify_transport_error(ssl.SSLError("handshake failure")) == "network"
    try:  # a wrapped error: only the __cause__ chain leads to the certificate failure
        try:
            raise cert
        except ssl.SSLCertVerificationError as inner:
            raise OSError("connection failed") from inner
    except OSError as wrapped:
        assert http_transport.classify_transport_error(wrapped) == "tls_untrusted"


def test_probe_treats_any_http_answer_as_reachable_and_trusted(monkeypatch):
    class Closeable:
        closed = False

        def close(self):
            self.closed = True

    response = Closeable()
    _probe_with(monkeypatch, response)()
    assert response.closed
    _probe_with(monkeypatch, urllib.error.HTTPError("https://x/", 403, "Forbidden", {}, None))()


@pytest.mark.parametrize(
    "failure, code",
    [
        (urllib.error.URLError(_cert_failure()), "tls_untrusted"),
        (urllib.error.URLError("dns failure"), "network"),
        (TimeoutError("timed out"), "network"),
        (ConnectionResetError("reset"), "network"),
    ],
)
def test_probe_reports_why_anthropic_cannot_be_reached(monkeypatch, failure, code):
    with pytest.raises(http_transport.NetworkUnavailable) as info:
        _probe_with(monkeypatch, failure)()
    assert info.value.code == code
    assert "CERTIFICATE" not in str(info.value)  # a short sentence, not an SSL dump
