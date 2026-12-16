#!/usr/bin/env python3
"""
Read the TLS certificate a web server presents for a given https:// URL,
and report its fields: subject, issuer, validity dates, the names it covers
(Subject Alternative Name), public key, signature algorithm, fingerprints
and decoded extensions, plus whether this machine trusts it, whether it
matches the host, how many days it has left and its validation level.

Only the TLS handshake is made: no HTTP request is sent and no page is
fetched, so robots.txt doesn't apply. The connection is first tried with
verification against the system trust store (plus certifi's Mozilla
bundle when installed, since Windows' store holds only the roots it has
already fetched), so the result says whether a browser-like client would
trust the certificate; if verification fails,
the reason is recorded and the certificate is read again without
verification. A certificate that isn't trusted is still a successful
lookup. Revocation (OCSP / CRL) and Certificate Transparency logs are not
checked; their URLs and the embedded timestamps are only reported.

With --chain, every certificate the server sends is reported (which needs
Python 3.13's SSLSocket.get_unverified_chain(); older Pythons read only the
server's own certificate). With --pem, each reported certificate is also
printed in PEM form.

Needs the `cryptography` package to parse the certificates (the standard
library's ssl.getpeercert() gives only some fields, and only for a
certificate that verifies).

Supports a --json flag for structured output, so this script can be
called as a tool by an agent: it parses stdout instead of a human-
readable report.
"""

import argparse
import hashlib
import ipaddress
import json
import math
import socket
import ssl
from datetime import datetime, timezone
from urllib.parse import urlsplit

from cli_utils import die, positive_int, use_utf8_output, validate_url_scheme

try:
    from cryptography import x509
    from cryptography.hazmat.primitives.asymmetric import dsa, ec, ed448, ed25519, rsa
    from cryptography.hazmat.primitives.serialization import Encoding
    from cryptography.x509.oid import ExtensionOID
except ImportError:  # reported by main() before any connection
    x509 = None

try:
    import certifi
except ImportError:
    certifi = None

TIMEOUT_SECONDS = 10
DEFAULT_PORT = 443
EXPIRY_WARNING_DAYS = 30

# CA/Browser Forum certificate policy OIDs and the validation level each names.
VALIDATION_LEVELS = {
    "2.23.140.1.1": "EV",
    "2.23.140.1.2.1": "DV",
    "2.23.140.1.2.2": "OV",
    "2.23.140.1.2.3": "IV",
}
# Highest level first: a certificate naming several is reported at the highest.
LEVEL_ORDER = ["EV", "OV", "IV", "DV"]

VALIDITY_LABELS = {
    "not_yet_valid": "not yet valid",
    "expired": "expired",
    "expiring_soon": f"expires within {EXPIRY_WARNING_DAYS} days",
    "valid": "valid",
}

KEY_USAGES = [
    ("digital_signature", "digitalSignature"),
    ("content_commitment", "nonRepudiation"),
    ("key_encipherment", "keyEncipherment"),
    ("data_encipherment", "dataEncipherment"),
    ("key_agreement", "keyAgreement"),
    ("key_cert_sign", "keyCertSign"),
    ("crl_sign", "cRLSign"),
]

NO_SAN_NOTE = "no SAN; CN not used for hostname matching"
CHAIN_NOTE = "the certificate chain needs Python 3.13; only the server's certificate was read"
CRYPTOGRAPHY_MISSING = "the cryptography package is required (pip install cryptography)"


class CertificateFetchError(Exception):
    """A connection or TLS handshake failure (not a verification failure)."""


# --- URL --------------------------------------------------------------------


def parse_target(url):
    """Return (host, port) from an https:// URL.

    Raises ValueError for an http:// URL (it has no certificate; the message
    suggests the https:// form), a URL with no host, or a bad port. An IPv6
    literal comes back without its brackets.
    """
    parts = urlsplit(url)
    if parts.scheme.lower() == "http":
        suggestion = "https://" + url.split("://", 1)[1]
        raise ValueError(f"an http:// URL has no certificate; try {suggestion}")
    host = parts.hostname
    if not host:
        raise ValueError(f"URL has no host: {url}")
    try:
        port = parts.port
    except ValueError:
        raise ValueError(f"URL has an invalid port: {url}") from None
    return host, port or DEFAULT_PORT


def connect_host(host):
    """The host in the form the TLS connection and SAN matching use.

    An IP stays as it is; a name is lower-cased, loses a trailing dot, and an
    internationalized name becomes its ASCII (punycode) form, as in a SAN.
    """
    host = host.rstrip(".").lower()
    if is_ip(host):
        return host
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        return host


def host_port(host, port):
    """host:port for messages, with an IPv6 address in brackets."""
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def is_ip(host):
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


# --- TLS handshake ----------------------------------------------------------


def trust_context():
    """The verifying context: the system trust store, plus certifi's if installed.

    Windows loads only the roots it already holds (it fetches others on first
    use), so the system store alone calls many valid chains untrusted;
    certifi's Mozilla bundle, installed with requests, fills that gap.
    """
    context = ssl.create_default_context()
    if certifi is not None:
        context.load_verify_locations(cafile=certifi.where())
    return context


def handshake(host, port, timeout, verify):
    """Connect to host:port, complete a TLS handshake, and read the session.

    SNI is set to `host`. With `verify`, trust_context()'s trust store and the
    hostname check apply, and a failure raises ssl.SSLCertVerificationError; without
    it, any certificate is accepted. Returns {tls_version, cipher, chain,
    chain_complete}: `chain` is the DER bytes of the certificates the server
    sent, leaf first (only the leaf before Python 3.13, when `chain_complete`
    is False). Other failures propagate as OSError / ssl.SSLError.
    """
    if verify:
        context = trust_context()
    else:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=timeout) as sock:
        with context.wrap_socket(sock, server_hostname=host) as tls:
            cipher = tls.cipher()
            if hasattr(tls, "get_unverified_chain"):
                chain = [bytes(der) for der in tls.get_unverified_chain() or []]
                chain_complete = True
            else:
                chain = []
                chain_complete = False
            if not chain:
                leaf = tls.getpeercert(binary_form=True)
                chain = [leaf] if leaf else []
            return {
                "tls_version": tls.version(),
                "cipher": cipher[0] if cipher else None,
                "chain": chain,
                "chain_complete": chain_complete,
            }


def verification_reason(exc):
    """The short reason of an ssl.SSLCertVerificationError."""
    return getattr(exc, "verify_message", None) or getattr(exc, "reason", None) or str(exc)


def read_certificates(host, port, timeout=TIMEOUT_SECONDS):
    """Handshake with verification, falling back to none if it fails.

    Returns handshake()'s dict plus `trusted` and `verification_error`.
    Raises CertificateFetchError for a connection failure or a handshake that
    fails for any reason other than verification.
    """
    try:
        session = handshake(host, port, timeout, verify=True)
        session.update(trusted=True, verification_error=None)
        return session
    except ssl.SSLCertVerificationError as exc:
        reason = verification_reason(exc)
    except (OSError, ssl.SSLError) as exc:
        raise CertificateFetchError(connection_error(exc, host, port, timeout)) from None
    try:
        session = handshake(host, port, timeout, verify=False)
    except (OSError, ssl.SSLError) as exc:
        raise CertificateFetchError(connection_error(exc, host, port, timeout)) from None
    session.update(trusted=False, verification_error=reason)
    return session


def connection_error(exc, host, port, timeout):
    """A plain message for a connection or handshake failure."""
    target = host_port(host, port)
    if isinstance(exc, socket.gaierror):
        return f"could not resolve {host}: {exc.strerror or exc}"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return f"connection to {target} timed out after {timeout} s"
    if isinstance(exc, ssl.SSLError):
        return f"TLS handshake with {target} failed: {exc.reason or exc}"
    return f"could not connect to {target}: {exc.strerror or exc}"


# --- Certificate fields -----------------------------------------------------


def colon_hex(data):
    """Bytes as upper-case colon-separated hex, e.g. "0A:1B"."""
    return ":".join(f"{byte:02X}" for byte in data)


def serial_hex(serial):
    """A serial number as colon-separated hex of its big-endian bytes."""
    length = max(1, (serial.bit_length() + 7) // 8)
    return colon_hex(serial.to_bytes(length, "big"))


def oid_name(oid):
    """An OID's short name when cryptography knows one, else its dotted form."""
    name = getattr(oid, "_name", None)
    return name if name and name != "Unknown OID" else oid.dotted_string


def iso_utc(moment):
    """A datetime as UTC ISO 8601 with a Z (a naive one is taken as UTC)."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def name_fields(name):
    """An x509.Name as {rfc4514, attributes: [{attribute, value}]} in order."""
    attributes = []
    for rdn in name.rdns:
        for attr in rdn:
            short = attr.rfc4514_attribute_name
            if short == attr.oid.dotted_string:
                short = oid_name(attr.oid)
            value = attr.value if isinstance(attr.value, str) else colon_hex(attr.value)
            attributes.append({"attribute": short, "value": value})
    return {"rfc4514": name.rfc4514_string(), "attributes": attributes}


def validity_dates(cert):
    """(not_before, not_after) as aware UTC datetimes."""
    before = getattr(cert, "not_valid_before_utc", None) or cert.not_valid_before
    after = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after
    return (
        before if before.tzinfo else before.replace(tzinfo=timezone.utc),
        after if after.tzinfo else after.replace(tzinfo=timezone.utc),
    )


def public_key_fields(cert):
    """{algorithm, size, curve} of the certificate's public key."""
    try:
        key = cert.public_key()
    except (ValueError, TypeError, NotImplementedError):
        return {"algorithm": oid_name(cert.public_key_algorithm_oid), "size": None, "curve": None}
    if isinstance(key, rsa.RSAPublicKey):
        return {"algorithm": "RSA", "size": key.key_size, "curve": None}
    if isinstance(key, ec.EllipticCurvePublicKey):
        return {"algorithm": "EC", "size": key.key_size, "curve": key.curve.name}
    if isinstance(key, ed25519.Ed25519PublicKey):
        return {"algorithm": "Ed25519", "size": 256, "curve": None}
    if isinstance(key, ed448.Ed448PublicKey):
        return {"algorithm": "Ed448", "size": 456, "curve": None}
    if isinstance(key, dsa.DSAPublicKey):
        return {"algorithm": "DSA", "size": key.key_size, "curve": None}
    return {"algorithm": type(key).__name__, "size": getattr(key, "key_size", None), "curve": None}


def general_name(entry):
    """A GeneralName as {type, value}."""
    if isinstance(entry, x509.DNSName):
        return {"type": "DNS", "value": entry.value}
    if isinstance(entry, x509.IPAddress):
        return {"type": "IP", "value": str(entry.value)}
    if isinstance(entry, x509.RFC822Name):
        return {"type": "email", "value": entry.value}
    if isinstance(entry, x509.UniformResourceIdentifier):
        return {"type": "URI", "value": entry.value}
    if isinstance(entry, x509.DirectoryName):
        return {"type": "DirName", "value": entry.value.rfc4514_string()}
    if isinstance(entry, x509.RegisteredID):
        return {"type": "RID", "value": entry.value.dotted_string}
    if isinstance(entry, x509.OtherName):
        return {"type": "otherName", "value": entry.type_id.dotted_string}
    return {"type": type(entry).__name__, "value": str(getattr(entry, "value", entry))}


def uri_values(names):
    return [n.value for n in names or [] if isinstance(n, x509.UniformResourceIdentifier)]


def key_usages(value):
    usages = [label for attr, label in KEY_USAGES if getattr(value, attr)]
    if value.key_agreement:  # only readable then; cryptography raises otherwise
        if value.encipher_only:
            usages.append("encipherOnly")
        if value.decipher_only:
            usages.append("decipherOnly")
    return usages


def empty_extensions():
    keys = [
        "subject_alt_names", "key_usage", "extended_key_usage", "basic_constraints",
        "subject_key_identifier", "authority_key_identifier", "ocsp_urls",
        "ca_issuers_urls", "crl_urls", "policies", "scts",
    ]
    result = dict.fromkeys(keys)
    result["other"] = []
    return result


def extension_fields(cert):
    """The decoded extensions, each with its critical flag (None if absent).

    Returns (extensions, problem): `problem` is a message when the extensions
    couldn't be parsed at all (then every field is None), else None.
    """
    result = empty_extensions()
    try:
        extensions = list(cert.extensions)
    except ValueError as exc:
        return result, f"extensions could not be parsed: {exc}"
    for ext in extensions:
        critical, value = ext.critical, ext.value
        oid = ext.oid
        if oid == ExtensionOID.SUBJECT_ALTERNATIVE_NAME:
            result["subject_alt_names"] = {
                "critical": critical, "entries": [general_name(n) for n in value],
            }
        elif oid == ExtensionOID.KEY_USAGE:
            result["key_usage"] = {"critical": critical, "usages": key_usages(value)}
        elif oid == ExtensionOID.EXTENDED_KEY_USAGE:
            result["extended_key_usage"] = {
                "critical": critical, "usages": [oid_name(u) for u in value],
            }
        elif oid == ExtensionOID.BASIC_CONSTRAINTS:
            result["basic_constraints"] = {
                "critical": critical, "ca": value.ca, "path_length": value.path_length,
            }
        elif oid == ExtensionOID.SUBJECT_KEY_IDENTIFIER:
            result["subject_key_identifier"] = {
                "critical": critical, "value": colon_hex(value.digest),
            }
        elif oid == ExtensionOID.AUTHORITY_KEY_IDENTIFIER:
            key_id = value.key_identifier
            result["authority_key_identifier"] = {
                "critical": critical, "value": colon_hex(key_id) if key_id else None,
            }
        elif oid == ExtensionOID.AUTHORITY_INFORMATION_ACCESS:
            ocsp, issuers = [], []
            for desc in value:
                method = desc.access_method.dotted_string
                if method == "1.3.6.1.5.5.7.48.1":
                    ocsp.extend(uri_values([desc.access_location]))
                elif method == "1.3.6.1.5.5.7.48.2":
                    issuers.extend(uri_values([desc.access_location]))
            result["ocsp_urls"] = {"critical": critical, "urls": ocsp}
            result["ca_issuers_urls"] = {"critical": critical, "urls": issuers}
        elif oid == ExtensionOID.CRL_DISTRIBUTION_POINTS:
            urls = []
            for point in value:
                urls.extend(uri_values(point.full_name))
            result["crl_urls"] = {"critical": critical, "urls": urls}
        elif oid == ExtensionOID.CERTIFICATE_POLICIES:
            policies = []
            for policy in value:
                dotted = policy.policy_identifier.dotted_string
                policies.append({"oid": dotted, "level": VALIDATION_LEVELS.get(dotted)})
            result["policies"] = {"critical": critical, "policies": policies}
        elif oid == ExtensionOID.PRECERT_SIGNED_CERTIFICATE_TIMESTAMPS:
            entries = [
                {"log_id": colon_hex(sct.log_id), "timestamp": iso_utc(sct.timestamp)}
                for sct in value
            ]
            result["scts"] = {"critical": critical, "count": len(entries), "entries": entries}
        else:
            name = oid_name(oid)
            result["other"].append({
                "oid": oid.dotted_string,
                "name": name if name != oid.dotted_string else None,
                "critical": critical,
            })
    return result, None


def describe_certificate(der, position, include_pem=False):
    """Every reported field of one DER certificate, as a dict.

    Raises ValueError if the bytes aren't a certificate cryptography can parse.
    Returns (fields, problem), where `problem` is an extension-parsing note or None.
    """
    cert = x509.load_der_x509_certificate(der)
    not_before, not_after = validity_dates(cert)
    extensions, problem = extension_fields(cert)
    try:
        version = cert.version.name
    except x509.InvalidVersion:
        version = None
    fields = {
        "position": position,
        "version": version,
        "serial_number": serial_hex(cert.serial_number),
        "signature_algorithm": oid_name(cert.signature_algorithm_oid),
        "issuer": name_fields(cert.issuer),
        "subject": name_fields(cert.subject),
        "not_before": iso_utc(not_before),
        "not_after": iso_utc(not_after),
        "public_key": public_key_fields(cert),
        "fingerprints": {
            "sha256": colon_hex(hashlib.sha256(der).digest()),
            "sha1": colon_hex(hashlib.sha1(der).digest()),
        },
        "extensions": extensions,
    }
    if include_pem:
        fields["pem"] = cert.public_bytes(Encoding.PEM).decode("ascii")
    fields["_self_signed"] = cert.issuer == cert.subject
    fields["_dates"] = (not_before, not_after)
    return fields, problem


# --- Leaf checks ------------------------------------------------------------


def validity(not_before, not_after, now):
    """(days_remaining, status) for a certificate at `now`."""
    days = math.floor((not_after - now).total_seconds() / 86400)
    if now < not_before:
        status = "not_yet_valid"
    elif now > not_after:
        status = "expired"
    elif days < EXPIRY_WARNING_DAYS:
        status = "expiring_soon"
    else:
        status = "valid"
    return days, status


def dns_matches(host, pattern):
    """Whether `host` matches a SAN DNS name; a "*" label matches exactly one leftmost label."""
    pattern = pattern.rstrip(".").lower()
    if pattern == host:
        return True
    if not pattern.startswith("*."):
        return False
    first, _, rest = host.partition(".")
    return bool(first) and bool(rest) and rest == pattern[2:]


def hostname_match(host, san_entries):
    """Whether `host` (from connect_host()) matches a SAN entry.

    DNS entries are matched for a name (never for an IP), IP entries for an
    IP. The subject CN is not used.
    """
    if is_ip(host):
        address = ipaddress.ip_address(host)
        for entry in san_entries:
            if entry["type"] == "IP":
                try:
                    if ipaddress.ip_address(entry["value"]) == address:
                        return True
                except ValueError:
                    continue
        return False
    return any(entry["type"] == "DNS" and dns_matches(host, entry["value"]) for entry in san_entries)


def validation_level(policies):
    """DV / OV / IV / EV from the certificate policies, or "unknown"."""
    levels = {p["level"] for p in (policies or {}).get("policies", []) if p["level"]}
    for level in LEVEL_ORDER:
        if level in levels:
            return level
    return "unknown"


# --- Whole lookup -----------------------------------------------------------


def certificate_report(url, timeout=TIMEOUT_SECONDS, chain=False, pem=False, now=None):
    """Read and describe the certificate(s) for `url`.

    Raises ValueError for a URL without a certificate (http://, no host, bad
    port) or a certificate that can't be parsed, and CertificateFetchError for
    a connection or handshake failure.
    """
    host, port = parse_target(url)
    target = connect_host(host)
    session = read_certificates(target, port, timeout=timeout)
    if not session["chain"]:
        raise ValueError(f"{host_port(target, port)} sent no certificate")
    now = now or datetime.now(timezone.utc)
    notes = []
    if chain and not session["chain_complete"]:
        notes.append(CHAIN_NOTE)

    ders = session["chain"] if chain else session["chain"][:1]
    certificates = []
    for position, der in enumerate(ders):
        try:
            fields, problem = describe_certificate(der, position, include_pem=pem)
        except ValueError as exc:
            raise ValueError(f"could not parse certificate {position}: {exc}") from None
        if problem:
            notes.append(f"certificate {position}: {problem}")
        certificates.append(fields)

    leaf = certificates[0]
    days, status = validity(*leaf["_dates"], now)
    san = leaf["extensions"]["subject_alt_names"]
    if san is None:
        notes.append(NO_SAN_NOTE)
    match = hostname_match(target, san["entries"] if san else [])
    self_signed = leaf["_self_signed"]
    for fields in certificates:
        del fields["_self_signed"], fields["_dates"]

    return {
        "url": url,
        "host": target,
        "port": port,
        "tls_version": session["tls_version"],
        "cipher": session["cipher"],
        "trusted": session["trusted"],
        "verification_error": session["verification_error"],
        "hostname_match": match,
        "days_remaining": days,
        "validity_status": status,
        "self_signed": self_signed,
        "validation_level": validation_level(leaf["extensions"]["policies"]),
        "certificates": certificates,
        "notes": notes,
    }


# --- Report -----------------------------------------------------------------


def yes_no(flag):
    return "yes" if flag else "no"


def crit(ext):
    return " (critical)" if ext and ext.get("critical") else ""


def format_key(key):
    text = key["algorithm"]
    if key["size"]:
        text += f" {key['size']} bits"
    if key["curve"]:
        text += f" ({key['curve']})"
    return text


def format_san(san):
    return ", ".join(f"{e['type']}:{e['value']}" for e in san["entries"]) or "(empty)"


def extension_lines(ext):
    """The report lines for the extensions after the SAN."""
    lines = []
    if ext["key_usage"]:
        lines.append(f"Key usage{crit(ext['key_usage'])}: {', '.join(ext['key_usage']['usages']) or '(none)'}")
    if ext["extended_key_usage"]:
        eku = ext["extended_key_usage"]
        lines.append(f"Extended key usage{crit(eku)}: {', '.join(eku['usages']) or '(none)'}")
    if ext["basic_constraints"]:
        bc = ext["basic_constraints"]
        text = f"CA {str(bc['ca']).lower()}"
        if bc["path_length"] is not None:
            text += f", path length {bc['path_length']}"
        lines.append(f"Basic constraints{crit(bc)}: {text}")
    if ext["subject_key_identifier"]:
        ski = ext["subject_key_identifier"]
        lines.append(f"Subject key identifier{crit(ski)}: {ski['value']}")
    if ext["authority_key_identifier"]:
        aki = ext["authority_key_identifier"]
        lines.append(f"Authority key identifier{crit(aki)}: {aki['value'] or '(none)'}")
    if ext["ocsp_urls"] and ext["ocsp_urls"]["urls"]:
        lines.append(f"OCSP: {', '.join(ext['ocsp_urls']['urls'])}")
    if ext["ca_issuers_urls"] and ext["ca_issuers_urls"]["urls"]:
        lines.append(f"CA issuers: {', '.join(ext['ca_issuers_urls']['urls'])}")
    if ext["crl_urls"]:
        lines.append(f"CRL{crit(ext['crl_urls'])}: {', '.join(ext['crl_urls']['urls']) or '(none)'}")
    if ext["policies"]:
        policies = ", ".join(
            f"{p['oid']} ({p['level']})" if p["level"] else p["oid"]
            for p in ext["policies"]["policies"]
        )
        lines.append(f"Policies{crit(ext['policies'])}: {policies}")
    if ext["scts"]:
        lines.append(f"Signed certificate timestamps: {ext['scts']['count']}")
        for sct in ext["scts"]["entries"]:
            lines.append(f"  log {sct['log_id']} at {sct['timestamp']}")
    for other in ext["other"]:
        label = f"{other['name']} ({other['oid']})" if other["name"] else other["oid"]
        lines.append(f"Other: {label}{' critical' if other['critical'] else ''}")
    return lines


def format_result(result):
    lines = [
        f"URL: {result['url']} → {host_port(result['host'], result['port'])}",
        f"TLS: {result['tls_version']}, {result['cipher']}",
    ]
    if result["trusted"]:
        lines.append("Trusted: yes")
    else:
        lines.append(f"Trusted: NO ({result['verification_error']})")

    leaf = result["certificates"][0]
    status = VALIDITY_LABELS[result["validity_status"]]
    if result["validity_status"] != "valid":
        status = status.upper()
    lines += [
        "",
        "Server certificate",
        f"  Subject: {leaf['subject']['rfc4514']}",
        f"  Issuer: {leaf['issuer']['rfc4514']}",
        f"  Valid: {leaf['not_before']} – {leaf['not_after']} "
        f"({result['days_remaining']} days left, {status})",
        f"  Hostname match: {'yes' if result['hostname_match'] else 'NO'} ({result['host']})",
    ]
    san = leaf["extensions"]["subject_alt_names"]
    lines.append(f"  Names (SAN){crit(san)}: {format_san(san) if san else '(none)'}")
    if result["self_signed"]:
        lines.append("  Self-signed: yes")
    lines += [
        f"  Public key: {format_key(leaf['public_key'])}",
        f"  Signature algorithm: {leaf['signature_algorithm']}",
        f"  Serial number: {leaf['serial_number']}",
        f"  SHA-256 fingerprint: {leaf['fingerprints']['sha256']}",
        f"  Validation level: {result['validation_level']}",
    ]
    extras = extension_lines(leaf["extensions"])
    if extras:
        lines.append("  Extensions:")
        lines += [f"    {line}" for line in extras]
    if leaf.get("pem"):
        lines += ["", leaf["pem"].rstrip()]

    for cert in result["certificates"][1:]:
        bc = cert["extensions"]["basic_constraints"]
        role = "CA" if bc and bc["ca"] else "not a CA"
        lines += [
            "",
            f"Certificate {cert['position']} ({role})",
            f"  Subject: {cert['subject']['rfc4514']}",
            f"  Issuer: {cert['issuer']['rfc4514']}",
            f"  Valid: {cert['not_before']} – {cert['not_after']}",
            f"  Public key: {format_key(cert['public_key'])}",
            f"  SHA-256 fingerprint: {cert['fingerprints']['sha256']}",
        ]
        if cert.get("pem"):
            lines += ["", cert["pem"].rstrip()]

    if result["notes"]:
        lines.append("")
        lines += [f"Note: {note}" for note in result["notes"]]
    return "\n".join(lines)


# --- CLI --------------------------------------------------------------------


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Read and report the TLS certificate a server presents for an https:// URL."
    )
    parser.add_argument("url", help="URL whose certificate to read, e.g. https://example.com")
    parser.add_argument(
        "--timeout",
        type=positive_int,
        default=TIMEOUT_SECONDS,
        help=f"Connection timeout in seconds (default: {TIMEOUT_SECONDS})",
    )
    parser.add_argument(
        "--chain",
        action="store_true",
        help="Report every certificate the server sends, not just its own.",
    )
    parser.add_argument(
        "--pem",
        action="store_true",
        help="Also output each reported certificate in PEM form.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output machine-readable JSON on stdout instead of a human-readable report.",
    )
    return parser.parse_args(argv)


def main(argv=None):
    use_utf8_output()
    args = parse_args(argv)

    validate_url_scheme(args.url, args.json)
    try:
        parse_target(args.url)
    except ValueError as exc:
        die(str(exc), args.json)
    if x509 is None:
        die(CRYPTOGRAPHY_MISSING, args.json)

    if not args.json:
        print(f"Reading certificate: {args.url}\n")

    try:
        result = certificate_report(args.url, timeout=args.timeout, chain=args.chain, pem=args.pem)
    except (CertificateFetchError, ValueError) as exc:
        die(str(exc), args.json)

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(format_result(result))


if __name__ == "__main__":
    main()
