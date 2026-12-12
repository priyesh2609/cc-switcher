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


class _CredentialRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A 302 from /usage to outside.test would otherwise forward its bearer;
        # a redirect to /usage?at_wall=1 would bypass the read-only URL guard.
        if any(name.casefold() == "authorization" for name, _ in req.header_items()):
            raise urllib.error.HTTPError(req.full_url, code, "Refusing an authenticated redirect", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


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
