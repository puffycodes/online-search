#!/usr/bin/env python3
"""
Shared helpers for the command-line entry-point scripts in this repo:
uniform error exits, URL-scheme validation and charset-aware decoding of
fetched pages, the ``positive_int`` argparse
``type``, ``.env`` loading and API-key lookup, HTTP errors that keep the
provider's reason and messages with API keys redacted, and the result-list
formatting/printing shared by the ``web_search_*.py`` scripts that
return a flat list of results, and the check the chart scripts make
before ``--show`` that matplotlib can open a window.

Not a CLI itself - this module is imported, not run.
"""

import argparse
import json
import os
import sys

ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")


def load_dotenv(path=ENV_FILE):
    """Populate os.environ from a simple KEY=VALUE .env file.

    Existing environment variables are never overwritten, so real env
    vars always take precedence over .env values. Missing files are
    silently ignored.
    """
    try:
        with open(path, encoding="utf-8") as env_file:
            lines = env_file.readlines()
    except FileNotFoundError:
        return

    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'\"")
        os.environ.setdefault(key, value)


def format_result(row):
    """Render a {rank, title, url, snippet} record as a text block."""
    lines = [
        f"{row['rank']}. {row['title']}",
        f"   {row['url']}",
        f"   {row['snippet']}",
    ]
    return "\n".join(lines)


def print_results(rows, as_json):
    """Print a list of {rank, title, url, snippet} records.

    With ``as_json``, prints the list as a JSON array; otherwise prints
    ``"No results found."`` for an empty list, or each row through
    ``format_result()`` separated by a blank line.
    """
    if as_json:
        print(json.dumps(rows, indent=2))
        return

    if not rows:
        print("No results found.")
        return

    for row in rows:
        print(format_result(row))
        print()


def use_utf8_output():
    """Write stdout and stderr as UTF-8, whatever the platform's default.

    On Windows, Python writes piped or redirected output in the ANSI code
    page (cp1252), which garbles characters such as the degree sign in a
    UTF-8 reader and raises UnicodeEncodeError (crashing the script) on any
    character cp1252 lacks, e.g. Japanese text or emoji. Called first thing
    in every script's main(). A stream that can't be reconfigured (one
    replaced by a test harness, say) is left alone.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):
            pass


def die(message, as_json=False):
    """Print an error to stderr and exit the process non-zero.

    With ``as_json`` the error is emitted as ``{"error": message}`` so an
    agent parsing the script's output gets structured data; otherwise it is
    a plain ``Error: <message>`` line.
    """
    if as_json:
        print(json.dumps({"error": message}), file=sys.stderr)
    else:
        print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def require_env(name, script, as_json=False):
    """Return the environment variable ``name``, or exit via ``die()`` if unset.

    Used for the web-search API keys; call ``load_dotenv()`` first so a key in
    ``.env`` counts. ``script`` names the file whose docstring explains how to
    obtain the key.
    """
    value = os.environ.get(name)
    if not value:
        die(
            f"{name} environment variable must be set. "
            f"See the module docstring in {script} for how to obtain one.",
            as_json,
        )
    return value


def redact(message, secret):
    """``message`` with every occurrence of ``secret`` replaced by ``<redacted>``.

    For API keys that can end up in an error message - in a request URL
    (SerpApi sends its key as a query parameter) or echoed by a provider.
    """
    return message.replace(secret, "<redacted>") if secret else message


def http_error_detail(response):
    """The provider's own reason for a failed request, or None.

    Reads a JSON body's ``error`` / ``message`` / ``detail`` field (a string,
    a ``{code, detail, message}`` object as Brave sends, or a list of
    validation errors), else a short non-HTML text body.
    """
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        for key in ("error", "message", "detail"):
            value = payload.get(key)
            if isinstance(value, dict):
                parts = [str(value[k]) for k in ("code", "type", "detail", "message") if value.get(k)]
                if parts:
                    return ": ".join(dict.fromkeys(parts))
            elif isinstance(value, list) and value:
                return "; ".join(
                    str(item.get("msg", item)) if isinstance(item, dict) else str(item)
                    for item in value[:3]
                )
            elif value:
                return str(value)
    text = (getattr(response, "text", "") or "").strip()
    if text and not text.startswith("<"):
        return text[:200]
    return None


def raise_for_status(response):
    """``response.raise_for_status()``, but keeping the provider's reason.

    requests' own message is just "422 Client Error: ... for url: ...", which
    drops what the API said ("SUBSCRIPTION_TOKEN_INVALID: The provided
    subscription token is invalid.", a rate-limit notice, ...). When the body
    carries a reason, the same exception type is raised as
    "HTTP <status>: <reason>"; otherwise the original error propagates.
    """
    try:
        response.raise_for_status()
    except Exception as exc:
        detail = http_error_detail(response)
        if not detail:
            raise
        raise type(exc)(f"HTTP {response.status_code}: {detail}", response=response) from None


def validate_url_scheme(url, as_json=False):
    """Exit via ``die()`` unless ``url`` starts with ``http://`` or ``https://``.

    Shared by the ``url_*.py`` scripts, which all take a URL positional and
    reject a bare domain/path before making any request.
    """
    if not url.startswith(("http://", "https://")):
        die(f"URL must start with http:// or https://, got: {url}", as_json)


def response_text(response):
    """The body of a ``requests`` response as text, decoded correctly.

    When the ``Content-Type`` header names no charset, ``requests`` decodes
    any ``text/*`` body as ISO-8859-1 (the old HTTP default), so a UTF-8
    page served as plain ``text/html`` comes out garbled ("—" becomes
    "\\xe2\\x80\\x94", shown as "â€”" by most viewers).
    In that case the encoding ``requests`` detects from the bytes is used
    instead. A charset the server does name is left alone. Shared by the
    ``url_*.py`` scripts that read a page's body.
    """
    content_type = (getattr(response, "headers", None) or {}).get("Content-Type") or ""
    detected = getattr(response, "apparent_encoding", None)
    if "charset=" not in content_type.lower() and detected:
        response.encoding = detected
    return response.text


# matplotlib's built-in backends that can't open a window (its
# BackendFilter.NON_INTERACTIVE list, as of matplotlib 3.11).
NON_INTERACTIVE_BACKENDS = frozenset({"agg", "cairo", "pdf", "pgf", "ps", "svg", "template"})
MATPLOTLIB_MISSING = "matplotlib is required (pip install matplotlib)"


def show_unavailable():
    """Why ``--show`` can't open a chart window here, or ``None`` if it can.

    With no display (a headless server, SSH without X forwarding), matplotlib
    falls back to its non-interactive Agg backend, and ``plt.show()`` only
    warns ("FigureCanvasAgg is non-interactive, and thus cannot be shown")
    and shows nothing. Asking matplotlib which backend it picked lets the
    chart scripts refuse ``--show`` up front, before fetching any prices.
    Shared by ``stock_candlestick_chart.py`` and ``stock_rebased_chart.py``.
    """
    try:
        import matplotlib
    except ImportError:
        return MATPLOTLIB_MISSING
    backend = matplotlib.get_backend().lower()
    if backend in NON_INTERACTIVE_BACKENDS:
        return (
            f"--show needs a display, but matplotlib is using its non-interactive "
            f"{backend!r} backend (no display found, or set by MPLBACKEND); "
            f"leave out --show to write the chart to a PNG instead"
        )
    return None


def positive_int(value):
    """argparse ``type`` for an integer that must be 1 or greater."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"expected an integer, got {value!r}")
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be a positive integer, got {number}")
    return number


def non_negative_int(value):
    """argparse ``type`` for an integer that must be 0 or greater."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"expected an integer, got {value!r}")
    if number < 0:
        raise argparse.ArgumentTypeError(f"must be 0 or greater, got {number}")
    return number


def bounded_int(maximum):
    """argparse ``type`` for an integer from 1 to ``maximum``."""
    def check(value):
        number = positive_int(value)
        if number > maximum:
            raise argparse.ArgumentTypeError(f"must be at most {maximum}, got {number}")
        return number
    return check
