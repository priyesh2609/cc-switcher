"""HTTP transport for CCS requests without a User-Agent header."""

from __future__ import annotations

import ssl
import urllib.error
import urllib.request


def _tls_context() -> ssl.SSLContext:
    """A verifying TLS context backed by the macOS trust store (Keychain).

    OpenSSL's bundled ``/etc/ssl/cert.pem`` lacks root CAs that IT installs in the
    Keychain, such as a TLS-inspection proxy's (Netskope, Zscaler), so the default
    context fails every intercepted request. truststore asks Security.framework,
    which honours those roots. Without truststore, fall back to the stdlib default.
    """
    try:
        import truststore
    except ImportError:
        return ssl.create_default_context()
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


# A host Claude Code's renewal talks to. Any HTTP answer from it proves DNS, routing and TLS all work.
ANTHROPIC_PROBE_URL = "https://platform.claude.com/"

_UNAVAILABLE = {
    "tls_untrusted": (
        "HTTPS to Anthropic presented a certificate this Mac does not trust. Usual causes: a TLS-inspecting proxy "
        "such as Netskope (ask IT to install its root certificate in the System keychain), a captive-portal "
        "login page, or a wrong system clock."
    ),
    "network": "Could not reach Anthropic.",
}


class NetworkUnavailable(Exception):
    """Anthropic cannot be reached over verified HTTPS right now. ``code`` is ``tls_untrusted`` or ``network``."""

    def __init__(self, code: str) -> None:
        self.code = code if code in _UNAVAILABLE else "network"
        super().__init__(_UNAVAILABLE[self.code])


def classify_transport_error(exc: BaseException) -> str:
    """``tls_untrusted`` for a certificate the system does not trust, else ``network``.

    The two read very differently to a person: the first is fixed once by trusting the proxy's root
    CA, the second by getting online. Only certificate-verification failures count as the first;
    any other TLS or socket error is treated as plain network trouble.
    """
    seen: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in seen and len(seen) < 4:
        if isinstance(current, ssl.SSLCertVerificationError):
            return "tls_untrusted"
        seen.append(current)
        reason = current.reason if isinstance(current, urllib.error.URLError) else None
        current = reason if isinstance(reason, BaseException) else (current.__cause__ or current.__context__)
    return "network"


class _CredentialRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A 302 from /usage to outside.test would otherwise forward its bearer;
        # a redirect to /usage?at_wall=1 would bypass the read-only URL guard.
        if any(name.casefold() == "authorization" for name, _ in req.header_items()):
            raise urllib.error.HTTPError(req.full_url, code, "Refusing an authenticated redirect", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def probe_anthropic(*, url: str = ANTHROPIC_PROBE_URL, timeout: float = 5.0) -> None:
    """Return quietly if ``url`` answers over verified HTTPS; raise ``NetworkUnavailable`` otherwise.

    Sends no credentials. An HTTP error status (403, 404 ...) still proves the connection works.
    """
    request = urllib.request.Request(url, method="HEAD")
    try:
        response = open_without_user_agent(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        except Exception:  # pragma: no cover - defensive
            pass
        return
    except Exception as exc:
        raise NetworkUnavailable(classify_transport_error(exc)) from None
    close = getattr(response, "close", None)
    if callable(close):
        close()


def open_without_user_agent(request: urllib.request.Request, *, timeout: float):
    """Open a request without urllib's default Python-version User-Agent.

    A fresh opener retains urllib's normal proxy handling and verifies TLS against
    the system trust store (see ``_tls_context``), but refuses redirects carrying
    credentials. It does not add its default
    ``Python-urllib/<version>`` header and removes any caller-supplied User-Agent.
    """
    for name, _ in request.header_items():
        if name.casefold() == "user-agent":
            request.remove_header(name)
    opener = urllib.request.build_opener(
        _CredentialRedirectHandler(), urllib.request.HTTPSHandler(context=_tls_context())
    )
    opener.addheaders = []
    return opener.open(request, timeout=timeout)
