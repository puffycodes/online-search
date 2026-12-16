# URL Certificate

## Requirement

- Reuse the shared modules in this project (rather than copying their logic) as much as possible.
- Use cli_utils.py's validate_url_scheme(), use_utf8_output(), die() and its argparse types.
- Use the standard library's ssl and socket to make the TLS connection, and the cryptography package to parse the certificates (ssl.getpeercert() gives only some fields, and only for a certificate that verifies).
    - If cryptography isn't installed, fail with an error naming the package.
- Read the certificate from the TLS handshake only: send no HTTP request and fetch no page, so robots.txt doesn't apply.

## Actions

- Run as python3 url_certificate.py from the repo root.
- Take:
    - {{URL}}: must start with http:// or https://; anything else is rejected before any connection.
        - An http:// URL fails with an error saying it has no certificate and suggesting the https:// form.
        - The host and port come from the URL (default port 443). An IPv6 literal in brackets is allowed.
    - A connection timeout in seconds (default: 10).
    - An optional --chain flag (off by default): report every certificate the server sends, not just the server's own (leaf) certificate.
    - An optional --pem flag (off by default): also output each reported certificate in PEM form.
- Connect to {{Host}}:{{Port}} with SNI set to {{Host}}, and complete the TLS handshake.
    - First try with verification against the default trust store (ssl.create_default_context()), plus certifi's Mozilla bundle when certifi is installed (Windows' store holds only the roots it has already fetched, so on its own it calls many valid chains untrusted), so the result says whether a browser-like client would trust the certificate.
    - If verification fails, record {{Verification Error}} (the ssl error's reason, e.g. "certificate has expired", "self-signed certificate", "Hostname mismatch"), connect again without verification and still read the certificates. A certificate that fails verification is a successful lookup, not an error exit.
    - A connection failure (DNS, timeout, refused, reset) or a TLS handshake that fails for any reason other than verification (e.g. no shared protocol) is an error.
    - Read the chain the server sent with SSLSocket.get_unverified_chain() (Python 3.13+). On older Python, read only the leaf with getpeercert(binary_form=True) and, with --chain, add a note that the chain needs Python 3.13.
    - Also record the negotiated {{TLS Version}} and {{Cipher}}.
- For each certificate reported, extract:
    - {{Version}} (v1/v2/v3).
    - {{Serial Number}}, as colon-separated hex.
    - {{Signature Algorithm}}, by name (e.g. sha256WithRSAEncryption, ecdsa-with-SHA256), with the OID when it has no name.
    - {{Issuer}} and {{Subject}}: each as the RFC 4514 string and as a list of {attribute, value} in order (CN, O, OU, L, ST, C and any others, by short name when one exists).
    - {{Not Before}} and {{Not After}}, in UTC ISO 8601.
    - {{Public Key}}: the algorithm (RSA, EC, Ed25519, Ed448, DSA), the size in bits, and the curve name for EC.
    - {{SHA-256 Fingerprint}} and {{SHA-1 Fingerprint}} of the DER bytes, as colon-separated hex.
    - {{Extensions}}, each with its critical flag; known ones decoded, unknown ones listed by OID with their critical flag only:
        - Subject Alternative Name: DNS names, IP addresses and any other entries, by type.
        - Key Usage: the usages that are set.
        - Extended Key Usage: by name (serverAuth, clientAuth, …) or OID.
        - Basic Constraints: ca true/false and path length.
        - Subject Key Identifier and Authority Key Identifier, as hex.
        - Authority Information Access: the OCSP responder URLs and the CA Issuers URLs.
        - CRL Distribution Points: the URLs.
        - Certificate Policies: the policy OIDs, with the validation level named for the CA/Browser Forum ones (2.23.140.1.2.1 DV, 2.23.140.1.2.2 OV, 2.23.140.1.2.3 IV, 2.23.140.1.1 EV).
        - Signed Certificate Timestamps: the count, and for each its log ID (hex) and timestamp (UTC).
    - Anything the certificate doesn't contain is left empty (null in JSON), never guessed.
- For the leaf certificate, also work out:
    - {{Days Remaining}}: whole days from now until Not After (negative once expired), and a status: not yet valid, expired, expires within 30 days, or valid.
    - {{Hostname Match}}: whether {{Host}} matches a SAN entry (DNS names, with a wildcard matching exactly one leftmost label; IP addresses for an IP host). The subject CN is not used for matching; say so when the certificate has no SAN.
    - {{Self-Signed}}: issuer equals subject.
    - {{Validation Level}}: DV / OV / IV / EV from the policies (the highest one named), or unknown.
- Check nothing beyond what the handshake gives: no OCSP or CRL request (revocation status is not checked; the URLs are reported for the user to follow), and no Certificate Transparency log lookup.
- Output:
    - {{URL}} → {{Host}}:{{Port}}, {{TLS Version}}, {{Cipher}}
    - Trusted: yes, or no with {{Verification Error}}.
    - For the leaf: {{Subject}}, {{Issuer}}, {{Not Before}} – {{Not After}} ({{Days Remaining}} days, status), {{Hostname Match}}, the SAN list, {{Public Key}}, {{Signature Algorithm}}, {{Serial Number}}, {{SHA-256 Fingerprint}}, {{Validation Level}}, then the other extensions.
    - With --chain: each further certificate in order, with its position and whether it is a CA, in a shorter form (Subject, Issuer, validity, key, fingerprint).
    - With --pem: each reported certificate's PEM after its fields.
    - With --json: {url, host, port, tls_version, cipher, trusted, verification_error, hostname_match, days_remaining, validity_status, self_signed, validation_level, certificates: [{position, version, serial_number, signature_algorithm, issuer, subject, not_before, not_after, public_key: {algorithm, size, curve}, fingerprints: {sha256, sha1}, extensions: {subject_alt_names, key_usage, extended_key_usage, basic_constraints, subject_key_identifier, authority_key_identifier, ocsp_urls, ca_issuers_urls, crl_urls, policies, scts, other}, pem}], notes}.
        - certificates holds only the leaf without --chain; pem is present only with --pem.
        - notes is a list (e.g. the Python-3.13 chain note, "no SAN; CN not used for hostname matching").
- Support a --json option:
    - With it, skip any progress line and print the result as a single JSON value on stdout.
    - Without it, print a human-readable report.
- Write stdout and stderr as UTF-8 on every platform, so non-ASCII text (°, accents, CJK, emoji) neither garbles nor crashes the script when output is piped on Windows.
- On failure:
    - A runtime or data failure exits with code 1, with the error on stderr: {"error": "..."} with --json, or "Error: ..." without.
    - An invalid option value exits with code 2, before any network call.
