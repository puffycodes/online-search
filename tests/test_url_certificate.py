"""Tests for url_certificate: URL parsing, certificate fields, leaf checks, the
verify-then-fallback handshake, the report and main().

Certificates are generated with `cryptography`; the one handshake test runs a
TLS server on 127.0.0.1, so nothing leaves the machine.
"""

import hashlib
import ipaddress
import json
import socket
import ssl
import struct
import threading
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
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
