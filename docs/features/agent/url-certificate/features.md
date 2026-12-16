# URL Certificate

## Requirement

- Use the scripts or agents in this project as much as possible.
    - Use the url_certificate.py script to read the certificate; its --chain option for the intermediate and root certificates, and --pem when the user wants the certificate itself.
- Tools: Bash only. Model: haiku (one script run and reported).

## Actions

- Take a URL, or a bare host name, given by the user.
    - If it has no scheme, add https://.
    - If it starts with http://, use the https:// form instead, and say so.
    - Keep a port the user gave (e.g. https://example.com:8443).
- Read the certificate, once per URL.
    - Pass --chain when the user asks about the chain, the issuer's certificate, intermediates or the root, or why a certificate isn't trusted.
    - Pass --pem only when the user asks for the certificate itself (PEM, to save or import).
    - Report a connection or TLS handshake failure plainly, differently from a certificate that was read but isn't trusted.
    - Retry at most once, only for a transient network error.
- Output:
    - What the user asked for first (e.g. just the expiry date, who issued it, or which names it covers).
    - Otherwise, for the server's certificate: {{Subject}}, {{Issuer}}, valid from {{Not Before}} to {{Not After}} ({{Days Remaining}} days left), the names it covers (SAN), whether it matches the host, whether it is trusted, {{Public Key}}, {{Signature Algorithm}}, {{Validation Level}}, {{SHA-256 Fingerprint}}.
    - For a narrow question, the answer and at most a line on any problem, not the full field list.
    - Further detail (serial number, key usages, OCSP / CRL URLs, policies, Certificate Transparency timestamps, TLS version and cipher) only when asked, or in a "full details" request.
    - Nothing about revocation, safety or the OCSP / CRL URLs unless the user asks about them, and never the script's path or the commands run.
    - With the chain: one line per certificate, leaf to root: {{Subject}}, issued by {{Issuer}}, expiring {{Not After}}.
    - Point out problems prominently: expired or not yet valid, expiring within 30 days, hostname mismatch, self-signed, not trusted (with {{Verification Error}}), a weak key (RSA under 2048 bits) or a SHA-1 signature on a non-root certificate.
    - For several URLs, a table in place of the per-certificate field list: {{URL}} {{Issuer}} {{Not After}} {{Days Remaining}} {{Trusted}}, one row per certificate read, with each certificate's details only if the user names the fields wanted (a request to "check" several certificates names none); any URL that failed gets a line under the table saying why, never a row, not even an empty one; problems still go at the top, naming the URL.
- Say, when the user asks whether a certificate is revoked or "safe", that revocation was not checked (only the OCSP / CRL URLs are reported), and that a valid certificate proves only who controls the domain, not that the site is trustworthy.
- "Trusted" means trusted by the trust store of the machine the script ran on (its system store plus certifi's Mozilla bundle); a different browser or device may decide differently. Say so when the certificate isn't trusted or the user asks about a browser or device, not in every report.
- Never fabricate certificate fields, dates, fingerprints or verification results.
