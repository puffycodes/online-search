"""Tests for url_certificate: URL parsing, certificate fields, leaf checks, the
verify-then-fallback handshake, the report and main().

Certificates are generated with `cryptography`; the one real handshake test runs
a TLS server on 127.0.0.1, so nothing leaves the machine. Other handshake paths
use fake socket / context objects.
"""

import hashlib
import importlib
import ipaddress
import json
import socket
import ssl
import struct
import sys
import threading
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import dsa, ec, ed448, ed25519, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID, ObjectIdentifier

import url_certificate as uc

NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
SCT_LOG_ID = bytes(range(32))
SCT_TIME = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def sct_extension():
    """A raw SignedCertificateTimestampList with one SCT, as cryptography loads it."""
    millis = int(SCT_TIME.timestamp() * 1000)
    sct = bytes([0]) + SCT_LOG_ID + struct.pack(">Q", millis) + struct.pack(">H", 0)
    sct += bytes([4, 3]) + struct.pack(">H", 2) + b"\x30\x00"
    body = struct.pack(">H", len(sct)) + sct
    tls_list = struct.pack(">H", len(body)) + body
    octet = b"\x04" + bytes([len(tls_list)]) + tls_list
    oid = ObjectIdentifier("1.3.6.1.4.1.11129.2.4.2")
    return x509.UnrecognizedExtension(oid, octet)


def make_cert(
    *,
    key=None,
    subject_cn="example.com",
    issuer=None,
    issuer_key=None,
    san=("example.com", "*.example.com"),
    san_ips=(),
    not_before=NOW - timedelta(days=10),
    not_after=NOW + timedelta(days=80),
    ca=False,
    policies=("2.23.140.1.2.1",),
    full=True,
    serial=0x0A1B2C,
):
    """A certificate (DER) and its key; `full` adds every decoded extension."""
    key = key or ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, subject_cn),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Example Org"),
        x509.NameAttribute(NameOID.COUNTRY_NAME, "SG"),
    ])
    issuer = issuer or subject
    signer = issuer_key or key
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(serial)
        .not_valid_before(not_before)
        .not_valid_after(not_after)
    )
    names = [x509.DNSName(n) for n in san] + [x509.IPAddress(ipaddress.ip_address(i)) for i in san_ips]
    if names:
        builder = builder.add_extension(x509.SubjectAlternativeName(names), critical=False)
    builder = builder.add_extension(x509.BasicConstraints(ca=ca, path_length=0 if ca else None), critical=True)
    if full:
        builder = (
            builder.add_extension(
                x509.KeyUsage(
                    digital_signature=True, content_commitment=False, key_encipherment=True,
                    data_encipherment=False, key_agreement=False, key_cert_sign=ca,
                    crl_sign=ca, encipher_only=False, decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ObjectIdentifier("1.2.3.4.5")]),
                critical=False,
            )
            .add_extension(x509.SubjectKeyIdentifier(b"\x01\x02\x03"), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier(b"\xaa\xbb", None, None), critical=False
            )
            .add_extension(
                x509.AuthorityInformationAccess([
                    x509.AccessDescription(
                        x509.AuthorityInformationAccessOID.OCSP,
                        x509.UniformResourceIdentifier("http://ocsp.example"),
                    ),
                    x509.AccessDescription(
                        x509.AuthorityInformationAccessOID.CA_ISSUERS,
                        x509.UniformResourceIdentifier("http://ca.example/ca.cer"),
                    ),
                ]),
                critical=False,
            )
            .add_extension(
                x509.CRLDistributionPoints([
                    x509.DistributionPoint(
                        [x509.UniformResourceIdentifier("http://crl.example/ca.crl")],
                        None, None, None,
                    )
                ]),
                critical=False,
            )
            .add_extension(
                x509.CertificatePolicies(
                    [x509.PolicyInformation(ObjectIdentifier(p), None) for p in policies]
                ),
                critical=False,
            )
            .add_extension(sct_extension(), critical=False)
            .add_extension(
                x509.UnrecognizedExtension(ObjectIdentifier("1.3.6.1.4.1.99999.1"), b"\x05\x00"),
                critical=False,
            )
        )
    algorithm = None if isinstance(signer, ed25519.Ed25519PrivateKey) else hashes.SHA256()
    cert = builder.sign(signer, algorithm)
    return cert.public_bytes(serialization.Encoding.DER), key


@pytest.fixture(scope="module")
def leaf_der():
    return make_cert()[0]


@pytest.fixture(scope="module")
def chain_ders():
    ca_key = ec.generate_private_key(ec.SECP384R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test CA")])
    ca_der, _ = make_cert(
        key=ca_key, subject_cn="Test CA", san=(), ca=True, policies=(), full=False,
        not_after=NOW + timedelta(days=3000),
    )
    leaf, _ = make_cert(issuer=ca_name, issuer_key=ca_key)
    return [leaf, ca_der]


def session(chain, trusted=True, error=None, complete=True):
    return {
        "tls_version": "TLSv1.3", "cipher": "TLS_AES_256_GCM_SHA384", "chain": chain,
        "chain_complete": complete, "trusted": trusted, "verification_error": error,
    }


class TestParseTarget:
    @pytest.mark.parametrize("url, expected", [
        ("https://example.com", ("example.com", 443)),
        ("https://example.com:8443/path?q=1", ("example.com", 8443)),
        ("https://[::1]:8443/", ("::1", 8443)),
        ("HTTPS://Example.COM/", ("example.com", 443)),
    ])
    def test_host_and_port(self, url, expected):
        assert uc.parse_target(url) == expected

    def test_http_suggests_https(self):
        with pytest.raises(ValueError, match=r"no certificate; try https://example\.com/x"):
            uc.parse_target("http://example.com/x")

    @pytest.mark.parametrize("url, message", [
        ("https://", "no host"),
        ("https://example.com:99999/", "invalid port"),
        ("https://example.com:abc/", "invalid port"),
    ])
    def test_rejected(self, url, message):
        with pytest.raises(ValueError, match=message):
            uc.parse_target(url)


class TestConnectHost:
    @pytest.mark.parametrize("host, expected", [
        ("Example.COM.", "example.com"),
        ("bücher.example", "xn--bcher-kva.example"),
        ("127.0.0.1", "127.0.0.1"),
        ("::1", "::1"),
    ])
    def test_forms(self, host, expected):
        assert uc.connect_host(host) == expected

    def test_host_port_brackets_ipv6(self):
        assert uc.host_port("::1", 443) == "[::1]:443"
        assert uc.host_port("example.com", 8443) == "example.com:8443"


class TestHostnameMatch:
    SAN = [
        {"type": "DNS", "value": "example.com"},
        {"type": "DNS", "value": "*.example.com"},
        {"type": "IP", "value": "192.0.2.1"},
        {"type": "IP", "value": "2001:db8::1"},
    ]

    @pytest.mark.parametrize("host, expected", [
        ("example.com", True),
        ("www.example.com", True),
        ("a.b.example.com", False),       # a wildcard covers one label only
        ("example.org", False),
        ("192.0.2.1", True),
        ("192.0.2.2", False),
        ("2001:db8::1", True),
    ])
    def test_matrix(self, host, expected):
        assert uc.hostname_match(host, self.SAN) is expected

    def test_ip_not_matched_by_dns_name(self):
        assert uc.hostname_match("192.0.2.1", [{"type": "DNS", "value": "192.0.2.1"}]) is False

    def test_wildcard_not_for_bare_domain(self):
        assert uc.dns_matches("example.com", "*.example.com") is False

    def test_case_and_trailing_dot_in_pattern(self):
        assert uc.dns_matches("www.example.com", "WWW.Example.com.") is True

    def test_no_entries(self):
        assert uc.hostname_match("example.com", []) is False


class TestValidity:
    @pytest.mark.parametrize("before, after, days, status", [
        (NOW + timedelta(days=1), NOW + timedelta(days=90), 90, "not_yet_valid"),
        (NOW - timedelta(days=90), NOW - timedelta(hours=1), -1, "expired"),
        (NOW - timedelta(days=60), NOW + timedelta(days=29, hours=23), 29, "expiring_soon"),
        (NOW - timedelta(days=10), NOW + timedelta(days=30), 30, "valid"),
    ])
    def test_status(self, before, after, days, status):
        assert uc.validity(before, after, NOW) == (days, status)


class TestValidationLevel:
    def test_highest_level_wins(self):
        policies = {"policies": [{"oid": "2.23.140.1.2.1", "level": "DV"},
                                 {"oid": "2.23.140.1.1", "level": "EV"}]}
        assert uc.validation_level(policies) == "EV"

    def test_unknown(self):
        assert uc.validation_level(None) == "unknown"
        assert uc.validation_level({"policies": [{"oid": "1.2.3", "level": None}]}) == "unknown"


class TestDescribeCertificate:
    def test_fields(self, leaf_der):
        fields, problem = uc.describe_certificate(leaf_der, 0)
        assert problem is None
        assert fields["position"] == 0
        assert fields["version"] == "v3"
        assert fields["serial_number"] == "0A:1B:2C"
        assert fields["signature_algorithm"] == "ecdsa-with-SHA256"
        assert fields["subject"]["rfc4514"] == "C=SG,O=Example Org,CN=example.com"
        assert fields["subject"]["attributes"] == [
            {"attribute": "CN", "value": "example.com"},
            {"attribute": "O", "value": "Example Org"},
            {"attribute": "C", "value": "SG"},
        ]
        assert fields["not_before"] == "2026-05-22T00:00:00Z"
        assert fields["not_after"] == "2026-08-20T00:00:00Z"
        assert fields["public_key"] == {"algorithm": "EC", "size": 256, "curve": "secp256r1"}
        assert fields["fingerprints"]["sha256"] == uc.colon_hex(hashlib.sha256(leaf_der).digest())
        assert fields["fingerprints"]["sha1"] == uc.colon_hex(hashlib.sha1(leaf_der).digest())
        assert "pem" not in fields

    def test_extensions(self, leaf_der):
        ext = uc.describe_certificate(leaf_der, 0)[0]["extensions"]
        assert ext["subject_alt_names"] == {"critical": False, "entries": [
            {"type": "DNS", "value": "example.com"}, {"type": "DNS", "value": "*.example.com"},
        ]}
        assert ext["key_usage"] == {"critical": True, "usages": ["digitalSignature", "keyEncipherment"]}
        assert ext["extended_key_usage"] == {"critical": False, "usages": ["serverAuth", "1.2.3.4.5"]}
        assert ext["basic_constraints"] == {"critical": True, "ca": False, "path_length": None}
        assert ext["subject_key_identifier"]["value"] == "01:02:03"
        assert ext["authority_key_identifier"]["value"] == "AA:BB"
        assert ext["ocsp_urls"]["urls"] == ["http://ocsp.example"]
        assert ext["ca_issuers_urls"]["urls"] == ["http://ca.example/ca.cer"]
        assert ext["crl_urls"]["urls"] == ["http://crl.example/ca.crl"]
        assert ext["policies"]["policies"] == [{"oid": "2.23.140.1.2.1", "level": "DV"}]
        assert ext["scts"]["count"] == 1
        assert ext["scts"]["entries"] == [
            {"log_id": uc.colon_hex(SCT_LOG_ID), "timestamp": "2026-01-02T03:04:05Z"}
        ]
        assert ext["other"] == [{"oid": "1.3.6.1.4.1.99999.1", "name": None, "critical": False}]

    def test_absent_extensions_are_none(self):
        der, _ = make_cert(san=(), full=False)
        ext = uc.describe_certificate(der, 0)[0]["extensions"]
        assert ext["subject_alt_names"] is None
        assert ext["key_usage"] is None
        assert ext["policies"] is None
        assert ext["scts"] is None
        assert ext["other"] == []

    def test_ip_san_and_rsa_key(self):
        der, _ = make_cert(key=rsa.generate_private_key(65537, 2048), san_ips=("192.0.2.1",), full=False)
        fields = uc.describe_certificate(der, 0)[0]
        assert {"type": "IP", "value": "192.0.2.1"} in fields["extensions"]["subject_alt_names"]["entries"]
        assert fields["public_key"] == {"algorithm": "RSA", "size": 2048, "curve": None}
        assert fields["signature_algorithm"] == "sha256WithRSAEncryption"

    def test_ed25519_key(self):
        der, _ = make_cert(key=ed25519.Ed25519PrivateKey.generate(), full=False)
        fields = uc.describe_certificate(der, 0)[0]
        assert fields["public_key"] == {"algorithm": "Ed25519", "size": 256, "curve": None}
        assert fields["signature_algorithm"] == "ed25519"

    def test_pem(self, leaf_der):
        pem = uc.describe_certificate(leaf_der, 0, include_pem=True)[0]["pem"]
        assert pem.startswith("-----BEGIN CERTIFICATE-----")
        assert ssl.PEM_cert_to_DER_cert(pem) == leaf_der

    def test_not_a_certificate(self):
        with pytest.raises(ValueError):
            uc.describe_certificate(b"not a certificate", 0)


class TestReadCertificates:
    def test_trusted(self, monkeypatch):
        calls = []

        def fake(host, port, timeout, verify):
            calls.append(verify)
            return session([b"der"], trusted=None)

        monkeypatch.setattr(uc, "handshake", fake)
        result = uc.read_certificates("example.com", 443)
        assert calls == [True]
        assert result["trusted"] is True
        assert result["verification_error"] is None

    def test_verification_failure_reads_again_unverified(self, monkeypatch):
        calls = []

        def fake(host, port, timeout, verify):
            calls.append(verify)
            if verify:
                error = ssl.SSLCertVerificationError("verify failed")
                error.verify_message = "certificate has expired"
                raise error
            return session([b"der"])

        monkeypatch.setattr(uc, "handshake", fake)
        result = uc.read_certificates("example.com", 443)
        assert calls == [True, False]
        assert result["trusted"] is False
        assert result["verification_error"] == "certificate has expired"

    @pytest.mark.parametrize("error, message", [
        (socket.gaierror(11001, "getaddrinfo failed"), "could not resolve example.com: getaddrinfo failed"),
        (TimeoutError("timed out"), "connection to example.com:443 timed out after 10 s"),
        (ConnectionRefusedError(10061, "refused"), "could not connect to example.com:443: refused"),
    ])
    def test_connection_failures(self, monkeypatch, error, message):
        def fake(*args, **kwargs):
            raise error

        monkeypatch.setattr(uc, "handshake", fake)
        with pytest.raises(uc.CertificateFetchError, match=message):
            uc.read_certificates("example.com", 443)

    def test_other_handshake_failure_is_an_error(self, monkeypatch):
        def fake(*args, **kwargs):
            error = ssl.SSLError(1, "unsupported protocol")
            error.reason = "UNSUPPORTED_PROTOCOL"
            raise error

        monkeypatch.setattr(uc, "handshake", fake)
        with pytest.raises(uc.CertificateFetchError, match="TLS handshake with example.com:443 failed: UNSUPPORTED_PROTOCOL"):
            uc.read_certificates("example.com", 443)

    def test_trust_context_adds_certifi(self, monkeypatch):
        loaded = []

        class FakeCertifi:
            @staticmethod
            def where():
                return "bundle.pem"

        class FakeContext:
            def load_verify_locations(self, cafile):
                loaded.append(cafile)

        monkeypatch.setattr(uc, "certifi", FakeCertifi)
        monkeypatch.setattr(uc.ssl, "create_default_context", FakeContext)
        uc.trust_context()
        assert loaded == ["bundle.pem"]
        monkeypatch.setattr(uc, "certifi", None)
        loaded.clear()
        uc.trust_context()
        assert loaded == []


class TestCertificateReport:
    def patch(self, monkeypatch, result, seen=None):
        def fake(host, port, timeout):
            if seen is not None:
                seen.append((host, port, timeout))
            return result

        monkeypatch.setattr(uc, "read_certificates", fake)

    def test_leaf_only(self, monkeypatch, chain_ders):
        seen = []
        self.patch(monkeypatch, session(chain_ders), seen)
        result = uc.certificate_report("https://WWW.Example.com:8443/", timeout=5, now=NOW)
        assert seen == [("www.example.com", 8443, 5)]
        assert result["host"] == "www.example.com"
        assert result["port"] == 8443
        assert result["trusted"] is True
        assert result["hostname_match"] is True
        assert result["days_remaining"] == 80
        assert result["validity_status"] == "valid"
        assert result["self_signed"] is False
        assert result["validation_level"] == "DV"
        assert len(result["certificates"]) == 1
        assert result["notes"] == []
        assert "_dates" not in result["certificates"][0]
        json.dumps(result)

    def test_chain(self, monkeypatch, chain_ders):
        self.patch(monkeypatch, session(chain_ders))
        result = uc.certificate_report("https://example.com", chain=True, pem=True, now=NOW)
        assert [c["position"] for c in result["certificates"]] == [0, 1]
        assert result["certificates"][1]["extensions"]["basic_constraints"]["ca"] is True
        assert all("pem" in c for c in result["certificates"])

    def test_chain_note_before_python_313(self, monkeypatch, chain_ders):
        self.patch(monkeypatch, session(chain_ders[:1], complete=False))
        assert uc.CHAIN_NOTE in uc.certificate_report("https://example.com", chain=True, now=NOW)["notes"]
        assert uc.certificate_report("https://example.com", now=NOW)["notes"] == []

    def test_no_san_self_signed_untrusted(self, monkeypatch):
        der, _ = make_cert(san=(), full=False, not_after=NOW - timedelta(days=2))
        self.patch(monkeypatch, session([der], trusted=False, error="self-signed certificate"))
        result = uc.certificate_report("https://example.com", now=NOW)
        assert result["hostname_match"] is False
        assert result["notes"] == [uc.NO_SAN_NOTE]
        assert result["self_signed"] is True
        assert result["validity_status"] == "expired"
        assert result["days_remaining"] == -2
        assert result["validation_level"] == "unknown"
        assert result["verification_error"] == "self-signed certificate"

    def test_no_certificate_sent(self, monkeypatch):
        self.patch(monkeypatch, session([]))
        with pytest.raises(ValueError, match="sent no certificate"):
            uc.certificate_report("https://example.com", now=NOW)

    def test_unparseable_certificate(self, monkeypatch):
        self.patch(monkeypatch, session([b"junk"]))
        with pytest.raises(ValueError, match="could not parse certificate 0"):
            uc.certificate_report("https://example.com", now=NOW)


class TestFormatResult:
    def report(self, monkeypatch, ders, **kwargs):
        monkeypatch.setattr(uc, "read_certificates", lambda *a, **k: session(ders, **kwargs))
        return uc.certificate_report

    def test_trusted_leaf(self, monkeypatch, chain_ders):
        build = self.report(monkeypatch, chain_ders)
        text = uc.format_result(build("https://example.com", now=NOW))
        assert "URL: https://example.com → example.com:443" in text
        assert "TLS: TLSv1.3, TLS_AES_256_GCM_SHA384" in text
        assert "Trusted: yes" in text
        assert "(80 days left, valid)" in text
        assert "Hostname match: yes (example.com)" in text
        assert "Names (SAN): DNS:example.com, DNS:*.example.com" in text
        assert "Public key: EC 256 bits (secp256r1)" in text
        assert "Validation level: DV" in text
        assert "Key usage (critical): digitalSignature, keyEncipherment" in text
        assert "Policies: 2.23.140.1.2.1 (DV)" in text
        assert "Signed certificate timestamps: 1" in text
        assert "Other: 1.3.6.1.4.1.99999.1" in text
        assert "Certificate 1" not in text
        assert "BEGIN CERTIFICATE" not in text

    def test_problems_and_chain(self, monkeypatch, chain_ders):
        build = self.report(monkeypatch, chain_ders, trusted=False, error="Hostname mismatch")
        result = build("https://other.org", chain=True, pem=True, now=NOW + timedelta(days=70))
        text = uc.format_result(result)
        assert "Trusted: NO (Hostname mismatch)" in text
        assert "(10 days left, EXPIRES WITHIN 30 DAYS)" in text
        assert "Hostname match: NO (other.org)" in text
        assert "Certificate 1 (CA)" in text
        assert text.count("-----BEGIN CERTIFICATE-----") == 2

    def test_notes_and_self_signed(self, monkeypatch):
        der, _ = make_cert(san=(), full=False)
        build = self.report(monkeypatch, [der])
        text = uc.format_result(build("https://example.com", now=NOW))
        assert "Names (SAN): (none)" in text
        assert "Self-signed: yes" in text
        assert f"Note: {uc.NO_SAN_NOTE}" in text


class TestMain:
    def test_json(self, monkeypatch, capsys, chain_ders):
        seen = {}

        def fake(url, timeout, chain, pem):
            seen.update(url=url, timeout=timeout, chain=chain, pem=pem)
            return {"url": url, "ok": True}

        monkeypatch.setattr(uc, "certificate_report", fake)
        uc.main(["https://example.com", "--json", "--chain", "--pem", "--timeout", "3"])
        out = capsys.readouterr().out
        assert json.loads(out) == {"url": "https://example.com", "ok": True}
        assert seen == {"url": "https://example.com", "timeout": 3, "chain": True, "pem": True}

    def test_text_has_progress_line(self, monkeypatch, capsys, chain_ders):
        monkeypatch.setattr(uc, "read_certificates", lambda *a, **k: session(chain_ders))
        uc.main(["https://example.com"])
        out = capsys.readouterr().out
        assert out.startswith("Reading certificate: https://example.com\n\n")
        assert "Server certificate" in out

    @pytest.mark.parametrize("url, message", [
        ("example.com", "must start with http:// or https://"),
        ("http://example.com", "no certificate; try https://example.com"),
    ])
    def test_rejected_url_exits_1(self, monkeypatch, capsys, url, message):
        monkeypatch.setattr(uc, "read_certificates", lambda *a, **k: pytest.fail("connected"))
        with pytest.raises(SystemExit) as exc:
            uc.main([url, "--json"])
        assert exc.value.code == 1
        assert message in json.loads(capsys.readouterr().err)["error"]

    def test_fetch_failure_exits_1(self, monkeypatch, capsys):
        def fake(*args, **kwargs):
            raise uc.CertificateFetchError("could not resolve nowhere.invalid: not found")

        monkeypatch.setattr(uc, "read_certificates", fake)
        with pytest.raises(SystemExit) as exc:
            uc.main(["https://nowhere.invalid"])
        assert exc.value.code == 1
        assert capsys.readouterr().err.strip() == "Error: could not resolve nowhere.invalid: not found"

    def test_missing_cryptography_exits_1(self, monkeypatch, capsys):
        monkeypatch.setattr(uc, "x509", None)
        monkeypatch.setattr(uc, "read_certificates", lambda *a, **k: pytest.fail("connected"))
        with pytest.raises(SystemExit) as exc:
            uc.main(["https://example.com", "--json"])
        assert exc.value.code == 1
        assert "cryptography" in json.loads(capsys.readouterr().err)["error"]

    @pytest.mark.parametrize("argv", [
        ["https://example.com", "--timeout", "0"],
        ["https://example.com", "--timeout", "x"],
    ])
    def test_bad_option_exits_2(self, argv):
        with pytest.raises(SystemExit) as exc:
            uc.main(argv)
        assert exc.value.code == 2


class TestLocalHandshake:
    """A real handshake with a self-signed certificate served on 127.0.0.1."""

    @pytest.fixture
    def server(self, tmp_path):
        der, key = make_cert(subject_cn="localhost", san=("localhost",), san_ips=("127.0.0.1",), full=False)
        cert_file, key_file = tmp_path / "cert.pem", tmp_path / "key.pem"
        cert_file.write_text(ssl.DER_cert_to_PEM_cert(der))
        key_file.write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_file, key_file)
        listener = socket.create_server(("127.0.0.1", 0))
        listener.settimeout(0.2)
        stop = threading.Event()

        def serve():
            while not stop.is_set():
                try:
                    conn, _ = listener.accept()
                except (TimeoutError, socket.timeout):
                    continue
                except OSError:
                    return
                conn.settimeout(5)
                try:
                    with context.wrap_socket(conn, server_side=True) as tls:
                        tls.recv(1)  # wait for the client to close
                except (OSError, ssl.SSLError):
                    pass

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        yield listener.getsockname()[1], der
        stop.set()
        thread.join(timeout=5)
        listener.close()

    def test_untrusted_certificate_still_read(self, server):
        port, der = server
        result = uc.certificate_report(f"https://127.0.0.1:{port}/", timeout=5, chain=True)
        assert result["trusted"] is False
        assert "self-signed" in result["verification_error"] or "self signed" in result["verification_error"]
        assert result["hostname_match"] is True
        assert result["self_signed"] is True
        assert result["tls_version"].startswith("TLSv1.")
        assert result["certificates"][0]["fingerprints"]["sha256"] == uc.colon_hex(hashlib.sha256(der).digest())

    def test_nothing_listening(self):
        with socket.create_server(("127.0.0.1", 0)) as probe:
            port = probe.getsockname()[1]
        with pytest.raises(uc.CertificateFetchError, match=f"127.0.0.1:{port}"):
            uc.certificate_report(f"https://127.0.0.1:{port}/", timeout=2)


# --- Edge cases: handshake internals, rarer certificate contents, fallbacks ----


class FakeTLS:
    """Duck-type of ssl.SSLSocket after a handshake."""

    def __init__(self, chain=None, leaf=b"leaf", cipher=("TLS_AES_128_GCM_SHA256", "TLSv1.3", 128),
                 has_chain_api=True):
        self._chain, self._leaf, self._cipher = chain, leaf, cipher
        if has_chain_api:
            self.get_unverified_chain = lambda: self._chain

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cipher(self):
        return self._cipher

    def version(self):
        return "TLSv1.3"

    def getpeercert(self, binary_form=False):
        assert binary_form
        return self._leaf


class FakeContext:
    def __init__(self, tls):
        self.tls, self.wrapped = tls, []
        self.check_hostname, self.verify_mode = True, ssl.CERT_REQUIRED

    def wrap_socket(self, sock, server_hostname):
        self.wrapped.append((sock, server_hostname))
        return self.tls


class FakeSocket:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def wire_handshake(monkeypatch):
    """Route handshake() through fake socket / context objects; returns the record."""

    def wire(tls):
        seen = {"context": FakeContext(tls)}

        def connect(address, timeout):
            seen["connect"] = (address, timeout)
            return FakeSocket()

        monkeypatch.setattr(uc.socket, "create_connection", connect)
        monkeypatch.setattr(uc, "trust_context", lambda: seen.setdefault("verified", True) and seen["context"])
        monkeypatch.setattr(uc.ssl, "create_default_context", lambda: seen["context"])
        return seen

    return wire


class TestHandshake:
    def test_whole_chain_with_sni_and_timeout(self, wire_handshake):
        seen = wire_handshake(FakeTLS(chain=[bytearray(b"leaf"), b"ca"]))
        result = uc.handshake("example.com", 8443, 7, verify=True)
        assert result == {"tls_version": "TLSv1.3", "cipher": "TLS_AES_128_GCM_SHA256",
                          "chain": [b"leaf", b"ca"], "chain_complete": True}
        assert seen["connect"] == (("example.com", 8443), 7)
        assert seen["context"].wrapped[0][1] == "example.com"
        assert seen.get("verified") is True

    def test_before_python_313_reads_only_the_leaf(self, wire_handshake):
        wire_handshake(FakeTLS(has_chain_api=False, leaf=b"leaf-der"))
        result = uc.handshake("example.com", 443, 10, verify=True)
        assert result["chain"] == [b"leaf-der"] and result["chain_complete"] is False

    @pytest.mark.parametrize("empty", [None, []])
    def test_empty_chain_falls_back_to_the_leaf(self, wire_handshake, empty):
        wire_handshake(FakeTLS(chain=empty, leaf=b"leaf-der"))
        result = uc.handshake("example.com", 443, 10, verify=True)
        assert result["chain"] == [b"leaf-der"] and result["chain_complete"] is True

    def test_no_certificate_at_all(self, wire_handshake):
        wire_handshake(FakeTLS(chain=[], leaf=None))
        assert uc.handshake("example.com", 443, 10, verify=True)["chain"] == []

    def test_unverified_turns_checks_off(self, wire_handshake):
        seen = wire_handshake(FakeTLS(chain=[b"leaf"], cipher=None))
        result = uc.handshake("example.com", 443, 10, verify=False)
        assert "verified" not in seen  # trust_context() not used
        assert seen["context"].check_hostname is False
        assert seen["context"].verify_mode == ssl.CERT_NONE
        assert result["cipher"] is None


class TestReadCertificatesSecondHandshake:
    def test_unverified_retry_failing_is_an_error(self, monkeypatch):
        def fake(host, port, timeout, verify):
            if verify:
                raise ssl.SSLCertVerificationError("self-signed certificate")
            raise ConnectionResetError(10054, "reset by peer")

        monkeypatch.setattr(uc, "handshake", fake)
        with pytest.raises(uc.CertificateFetchError,
                           match="could not connect to example.com:443: reset by peer"):
            uc.read_certificates("example.com", 443)

    def test_reason_falls_back_to_the_message(self):
        assert uc.verification_reason(ValueError("plain")) == "plain"


class TestConnectHostEdge:
    def test_name_idna_cannot_encode_is_kept(self):
        # A label over 63 characters can't be IDNA-encoded; the name is used as is.
        name = "A" * 64 + ".Example.com."
        assert uc.connect_host(name) == "a" * 64 + ".example.com"


class TestHostnameMatchEdge:
    def test_malformed_ip_entry_skipped(self):
        entries = [{"type": "IP", "value": "not-an-ip"}, {"type": "IP", "value": "10.0.0.1"}]
        assert uc.hostname_match("10.0.0.1", entries) is True
        assert uc.hostname_match("10.0.0.1", entries[:1]) is False


class TestRarerCertificateContents:
    def test_ed448_key(self):
        der, _ = make_cert(key=ed448.Ed448PrivateKey.generate(),
                           issuer_key=ec.generate_private_key(ec.SECP256R1()))
        fields, _ = uc.describe_certificate(der, 0)
        assert fields["public_key"] == {"algorithm": "Ed448", "size": 456, "curve": None}

    def test_dsa_key(self):
        der, _ = make_cert(key=dsa.generate_private_key(2048),
                           issuer_key=ec.generate_private_key(ec.SECP256R1()))
        fields, _ = uc.describe_certificate(der, 0)
        assert fields["public_key"] == {"algorithm": "DSA", "size": 2048, "curve": None}

    def test_key_that_cannot_be_loaded(self):
        class Cert:
            public_key_algorithm_oid = ObjectIdentifier("1.2.840.10045.2.1")

            def public_key(self):
                raise ValueError("unsupported key")

        # Named from its OID, as cryptography names it.
        assert uc.public_key_fields(Cert()) == {"algorithm": "id-ecPublicKey", "size": None, "curve": None}

    def test_unknown_key_type(self):
        class OddKey:
            key_size = 777

        class Cert:
            def public_key(self):
                return OddKey()

        assert uc.public_key_fields(Cert()) == {"algorithm": "OddKey", "size": 777, "curve": None}

    @pytest.mark.parametrize("entry, expected", [
        (x509.RFC822Name("ops@example.com"), {"type": "email", "value": "ops@example.com"}),
        (x509.UniformResourceIdentifier("https://example.com/"), {"type": "URI", "value": "https://example.com/"}),
        (x509.DirectoryName(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Dir")])),
         {"type": "DirName", "value": "CN=Dir"}),
        (x509.RegisteredID(ObjectIdentifier("1.2.3.4")), {"type": "RID", "value": "1.2.3.4"}),
        (x509.OtherName(ObjectIdentifier("1.3.6.1.4.1.311.20.2.3"), b"\x05\x00"),
         {"type": "otherName", "value": "1.3.6.1.4.1.311.20.2.3"}),
    ])
    def test_general_name_types(self, entry, expected):
        assert uc.general_name(entry) == expected

    def test_general_name_unknown_type(self):
        class Strange:
            value = "whatever"

        assert uc.general_name(Strange()) == {"type": "Strange", "value": "whatever"}

    @pytest.mark.parametrize("encipher, decipher, extra", [
        (True, False, ["encipherOnly"]), (False, True, ["decipherOnly"]), (False, False, []),
    ])
    def test_key_agreement_usages(self, encipher, decipher, extra):
        usage = x509.KeyUsage(
            digital_signature=False, content_commitment=False, key_encipherment=False,
            data_encipherment=False, key_agreement=True, key_cert_sign=False, crl_sign=False,
            encipher_only=encipher, decipher_only=decipher,
        )
        assert uc.key_usages(usage) == ["keyAgreement"] + extra

    def test_name_attribute_without_short_name(self):
        name = x509.Name([x509.NameAttribute(ObjectIdentifier("1.2.3.4.5.6"), "custom"),
                          x509.NameAttribute(NameOID.COMMON_NAME, "host")])
        attributes = uc.name_fields(name)["attributes"]
        assert attributes == [{"attribute": "1.2.3.4.5.6", "value": "custom"},
                              {"attribute": "CN", "value": "host"}]

    def test_naive_validity_dates_get_utc(self):
        class OldCert:  # cryptography before 42 has only the naive properties
            not_valid_before = datetime(2026, 1, 1)
            not_valid_after = datetime(2026, 4, 1)

        before, after = uc.validity_dates(OldCert())
        assert before == datetime(2026, 1, 1, tzinfo=timezone.utc)
        assert after.tzinfo is timezone.utc

    def test_unparseable_extensions(self):
        class Cert:
            @property
            def extensions(self):
                raise ValueError("duplicate extension")

        extensions, problem = uc.extension_fields(Cert())
        assert problem == "extensions could not be parsed: duplicate extension"
        assert extensions == uc.empty_extensions()  # every field None, `other` empty

    def test_unknown_version(self, monkeypatch, leaf_der):
        real_load = x509.load_der_x509_certificate

        class OddVersion:
            def __init__(self, cert):
                self._cert = cert

            def __getattr__(self, name):
                return getattr(self._cert, name)

            @property
            def version(self):
                raise x509.InvalidVersion("unknown version", 7)

        monkeypatch.setattr(uc.x509, "load_der_x509_certificate", lambda der: OddVersion(real_load(der)))
        fields, _ = uc.describe_certificate(leaf_der, 0)
        assert fields["version"] is None
        assert fields["subject"]["rfc4514"] == "C=SG,O=Example Org,CN=example.com"

    def test_extension_problem_becomes_a_note(self, monkeypatch, leaf_der):
        monkeypatch.setattr(uc, "read_certificates", lambda *a, **k: session([leaf_der]))
        monkeypatch.setattr(uc, "extension_fields",
                            lambda cert: (uc.empty_extensions(), "extensions could not be parsed: bad"))
        result = uc.certificate_report("https://example.com", now=NOW)
        assert "certificate 0: extensions could not be parsed: bad" in result["notes"]
        assert uc.NO_SAN_NOTE in result["notes"]  # the SAN couldn't be read either


class TestBasicConstraintsPathLength:
    def test_path_length_shown(self, monkeypatch):
        der, _ = make_cert(ca=True, san=(), full=False)
        monkeypatch.setattr(uc, "read_certificates", lambda *a, **k: session([der]))
        report = uc.format_result(uc.certificate_report("https://example.com", now=NOW))
        assert "Basic constraints (critical): CA true, path length 0" in report


@pytest.fixture
def reimport(monkeypatch):
    """Reload url_certificate with some packages unimportable; reload it again
    afterwards so later tests see the real imports."""

    def load(*names):
        for name in names:
            monkeypatch.setitem(sys.modules, name, None)
        return importlib.reload(uc)

    yield load
    monkeypatch.undo()
    importlib.reload(uc)


class TestOptionalImports:
    def test_without_cryptography(self, reimport, capsys):
        mod = reimport("cryptography", "cryptography.x509", "cryptography.x509.oid",
                       "cryptography.hazmat.primitives.asymmetric",
                       "cryptography.hazmat.primitives.serialization")
        assert mod.x509 is None
        with pytest.raises(SystemExit) as exc:
            mod.main(["https://example.com"])
        assert exc.value.code == 1
        assert capsys.readouterr().err.strip() == f"Error: {mod.CRYPTOGRAPHY_MISSING}"

    def test_without_certifi_uses_system_store_only(self, reimport, monkeypatch):
        mod = reimport("certifi")
        assert mod.certifi is None
        loaded = []

        class Context:
            def load_verify_locations(self, cafile):
                loaded.append(cafile)

        monkeypatch.setattr(mod.ssl, "create_default_context", Context)
        mod.trust_context()
        assert loaded == []

    def test_real_imports_restored(self):
        assert uc.x509 is x509
