"""scripts/install.sh must work behind a TLS-inspecting proxy such as Netskope.

uv ships its own CA bundle, so unless it is told to use the macOS trust store it fails with
``invalid peer certificate: UnknownIssuer`` whenever the proxy re-signs HTTPS.
"""
from __future__ import annotations

import re
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "install.sh"


def test_uv_is_told_to_use_the_system_trust_store_before_it_runs():
    text = SCRIPT.read_text()
    export = re.search(r'^: "\$\{UV_SYSTEM_CERTS:=1\}"\nexport UV_SYSTEM_CERTS$', text, re.MULTILINE)
    assert export, "install.sh must default UV_SYSTEM_CERTS to 1 (an explicit value still wins)"
    first_uv_use = min(match.start() for match in re.finditer(r"^\s*(?:uv tool|brew install uv|curl .*astral\.sh)", text, re.MULTILINE))
    assert export.start() < first_uv_use

