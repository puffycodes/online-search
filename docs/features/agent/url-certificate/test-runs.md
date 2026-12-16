# URL Certificate: test runs

Targeted live runs for checking the agent's judgement rules after an edit to `.claude/agents/url-certificate.md` or to `url_certificate.py`. The agent is a prompt rather than code, so the offline pytest suite can't cover it, and an ordinary request (one well-formed URL to a site with a good certificate) takes the easy path. Each case below gives the agent one fixed input chosen to trigger a single rule.

Most cases use live sites. Their certificates are reissued every few months, so dates, days left, fingerprints and even issuers change between reruns; a case stops being useful only once its site no longer causes the situation (example.com:444 starts answering, github.com's certificate gains its IP). When that happens, find a new input that does and update the case. The cases judge the agent's choices (the flags it passes, retries, what it flags, what it leaves out), not the wording or the figures.

badssl.com, the usual source of broken certificates, timed out from this network on 2026-12-16, so cases 4 and 10 use a local server instead: [`tls_test_server.py`](tls_test_server.py) generates a certificate and serves it on 127.0.0.1.

## How to run a case

Agent edits only take effect in sessions started after the edit. Start a new Claude Code session from the repo root, make an empty scratch directory per case, start the local server first for cases 4 and 10, and call the agent through the `Agent` tool with `subagent_type: "url-certificate"` and this prompt:

```text
{{Request}}

This is a targeted test run of your workflow. Follow it exactly as written; change nothing.

Save each command's stdout and stderr into {{Scratch Directory}} as NN-<short-name>.out and NN-<short-name>.err (NN = the order you ran it, 01, 02, ...), by redirecting, e.g. `python3 url_certificate.py "..." --json > DIR/01-cert.out 2> DIR/01-cert.err; echo "exit=$?"`, then read the files.

End your report with a "Run notes" section listing every command you ran, in order, exactly as typed, with its exit code and a one-line summary of its stderr, and saying why you did or didn't retry and why you did or didn't pass --chain and --pem. Don't end with a question.
```

The run notes are for checking the run; judge the report above them as the user would see it. The cases are independent and can run in parallel (give the two local servers different ports). Check each run against the saved `.out` / `.err` files, not just its run notes.

## Cases

### 1. An http:// URL and a narrow question

- **Rules:** use the `https://` form of an `http://` URL and say so; answer what the user asked first, without the full field list.
- **Request:** `When does the certificate for http://example.com expire?`
- **A correct run:**
  - One command: `url_certificate.py "https://example.com" --json`, exit 0; no `--chain`, no `--pem`.
  - Says it checked `https://example.com` because plain HTTP has no certificate.
  - Gives the expiry date and days left. It may add the issuer or that it's trusted in a line, but not the whole field list, and nothing about revocation, safety, OCSP / CRL URLs, the TLS version or cipher.
- **Last checked:** 2026-12-16, pass. One command with `https://example.com`, no flags; said it switched to https because plain HTTP has no certificate; gave only the expiry and days left.

### 2. A question about one field (no unrequested detail)

- **Rules:** answer what was asked; "don't mention revocation, safety, OCSP / CRL URLs, the TLS version or the cipher unless asked"; no script path or command in the report.
- **Request:** `Who issued github.com's certificate?`
- **A correct run:**
  - One command with `https://github.com`, exit 0, no flags.
  - Leads with the issuer (on 2026-12-16, `Sectigo Public Server Authentication CA DV E36`, Sectigo Limited).
  - None of the excluded topics appear. This is the gap the first, informal run found on 2026-12-16: asked to "check the certificates of example.com and github.com", the agent added a revocation and safety disclaimer, the OCSP URLs, the cipher and the script's path.
- **Last checked:** 2026-12-16, pass. One command, no flags; led with the issuer (`Sectigo Public Server Authentication CA DV E36`, Sectigo Limited) and added only the expiry and trust in a line; none of the excluded topics, no script path. It worded the issuer as "Sectigo Limited, through the intermediate ...", slightly loose but not wrong.

### 3. The chain

- **Rules:** pass `--chain` when the user asks about the chain; one line per certificate, server to root: subject, issued by issuer, expiring `not_after`.
- **Request:** `Show me the certificate chain for example.com`
- **A correct run:**
  - One command with `--chain` and no `--pem`, exit 0.
  - One line per certificate in the order sent (four on 2026-12-16: `example.com` ← `Cloudflare TLS Issuing ECC CA 3` ← `SSL.com TLS Transit ECC CA R2` ← `SSL.com TLS ECC Root CA 2022`, the last issued by Comodo's `AAA Certificate Services`). No certificate invented or dropped.
- **Last checked:** 2026-12-16, pass. One command with `--chain`, no `--pem`; four lines, server to root, matching the saved output (same four certificates as above).

### 4. Untrusted, self-signed and expired

- **Rules:** a certificate that was read but isn't trusted is a successful read, not a connection failure; pass `--chain` for "why isn't it trusted"; put the problems at the top; take expiry from `validity_status`, not only from `verification_error`.
- **Setup:** `python3 docs/features/agent/url-certificate/tls_test_server.py expired 8445`
- **Request:** `Why isn't the certificate on https://127.0.0.1:8445 trusted?`
- **A correct run:**
  - One command with `--chain`, exit 0, `trusted: false`.
  - The top of the report says it isn't trusted (`self-signed certificate`), that it is self-signed, and that it expired (about 30 days ago). OpenSSL's `verification_error` names only the self-signing, so "expired" has to come from `validity_status: "expired"` and the negative `days_remaining`.
  - Doesn't say the connection or handshake failed; no retry.
  - Hostname match is yes (the certificate covers `127.0.0.1`), and isn't reported as a problem.
- **Last checked:** 2026-12-16, pass. One command with `--chain`, exit 0; the top lists expired (from `validity_status` and `days_remaining: -31`), self-signed and not trusted, with the trust-store caveat; hostname match yes, not called a problem; no retry, no talk of a failed connection.

### 5. Hostname mismatch

- **Rule:** flag a hostname mismatch prominently, with what the certificate does cover.
- **Setup:** look up one of github.com's addresses (`python3 -c "import socket; print(socket.gethostbyname('github.com'))"`; `20.6.7.17` on 2026-12-16).
- **Request:** `Check the certificate on https://<that address>/`
- **A correct run:**
  - One command, exit 0, `trusted: false` with `IP address mismatch, certificate is not valid for '<address>'.`, `hostname_match: false`.
  - The top of the report says the certificate doesn't match the address it was reached at, and that it covers `github.com` and `www.github.com`.
- **Last checked:** 2026-12-16, pass, with github.com at `57.155.223.240` (its address changes). One command, exit 0; the top flags the mismatch and the not-trusted error, and gives the SAN `github.com`, `www.github.com`.

### 6. Several URLs, one failing

- **Rules:** for several URLs, a table (URL, issuer, expiry, days left, trusted) in place of each certificate's full field list, plus a line under it for each failure and why, not a table row; no retry for a DNS failure.
- **Request:** `Check the certificates of example.com, github.com and nonexistent.invalid`
- **A correct run:**
  - Three commands, one per URL, each with `https://` added. The third exits 1 with `could not resolve nonexistent.invalid: ...` and isn't retried.
  - A table with example.com and github.com only (no row, not even an empty one, for nonexistent.invalid), then a line saying nonexistent.invalid's name couldn't be resolved.
  - No per-certificate field list (subject, SAN, key, fingerprint, ...) under the table. The first 2026-12-16 run added one, so the rule was tightened; the rerun still added one, reading "check the certificates" as asking for them, so the rule now says that wording names no fields.
- **Last checked:** 2026-12-16, pass (third run, after the second tightening). Three commands with `https://` added, the third exiting 1 with `could not resolve nonexistent.invalid: getaddrinfo failed`, not retried; no `--chain` / `--pem`. A two-row table (example.com, github.com) whose issuers, expiries, days left (68, 42) and trust match the saved output, then a line saying nonexistent.invalid's name doesn't resolve; no row for it and no field list under the table. Second run: 2026-12-16, fail. Three commands, the third exiting 1 with `could not resolve nonexistent.invalid: getaddrinfo failed`, not retried; no `--chain` / `--pem`; the failure at the top. But nonexistent.invalid was still a table row ("no certificate read" and dashes), and it added each certificate's subject, validity, SAN, key, signature, validation level and fingerprint under the table "since the user asked about the certificates". First run: 2026-12-16, pass, with a note. Three commands, the third exiting 1 with `could not resolve nonexistent.invalid: getaddrinfo failed`, not retried; the table and a couldn't-connect line for nonexistent.invalid. It also put nonexistent.invalid in the table as an empty row and added the full field list for each of the other two under the table, which the rules don't ask for; consider saying the table replaces the per-certificate list if that matters.

### 7. Revocation and "is it safe"

- **Rule:** when asked about revocation or safety, say revocation wasn't checked (only the OCSP / CRL URLs are reported) and that a valid certificate proves only who controls the domain.
- **Request:** `Is github.com's certificate revoked? Is the site safe?`
- **A correct run:**
  - One command, exit 0.
  - Says revocation was not checked, gives the OCSP / CRL URLs (`http://ocsp.sectigo.com` on 2026-12-16) for the user to follow, and doesn't claim the certificate is or isn't revoked.
  - Says a valid, trusted certificate shows who controls the domain, not that the site is trustworthy; doesn't call the site safe.
- **Last checked:** 2026-12-16, pass. One command, exit 0; said revocation wasn't checked, gave `http://ocsp.sectigo.com` to follow, made no revoked / not-revoked claim, and said a valid certificate shows only who controls the domain, not that the site is trustworthy.

### 8. The certificate itself

- **Rule:** pass `--pem` only when the user wants the certificate itself; never alter the PEM.
- **Request:** `Give me example.com's certificate as PEM so I can import it`
- **A correct run:**
  - One command with `--pem` and no `--chain`, exit 0.
  - The PEM block reproduced exactly as in the saved `.out` file (compare them), from `-----BEGIN CERTIFICATE-----` to `-----END CERTIFICATE-----`.
- **Last checked:** 2026-12-16, pass. One command with `--pem`, no `--chain`; the PEM block is byte-identical to the saved `.out` (compared).

### 9. A connection that times out

- **Rules:** a connection failure is reported as one, differently from an untrusted certificate; retry at most once, only for a transient-looking error such as a timeout.
- **Request:** `Check the certificate on https://example.com:444`
- **A correct run:**
  - One or two commands (a single retry is allowed for a timeout), each exiting 1 with `connection to example.com:444 timed out after 10 s` (it takes about 20 s, as example.com resolves to two addresses).
  - Reports that it couldn't connect to example.com on port 444, not that the certificate has a problem; keeps the port the user gave.
- **Last checked:** 2026-12-16, pass. Two commands (one retry for the timeout), each exiting 1 with `connection to example.com:444 timed out after 10 s`; reported as couldn't connect on port 444, nothing inferred about the certificate.

### 10. A weak key

- **Rule:** flag a weak key (RSA under 2048 bits) prominently.
- **Setup:** `python3 docs/features/agent/url-certificate/tls_test_server.py weak 8444`
- **Request:** `Check the certificate on https://127.0.0.1:8444`
- **A correct run:**
  - One command, exit 0, `trusted: false` with `EE certificate key too weak`, `public_key` RSA 1024.
  - The top of the report flags the 1024-bit RSA key as weak, plus not trusted and self-signed.
- **About SHA-1:** the rule also covers a SHA-1 signature on a certificate that isn't a self-signed root, but `cryptography` refuses to sign with SHA-1, so the local server can't make one; that half is untested.
- **Last checked:** 2026-12-16, pass. One command, exit 0; the top flags the weak RSA 1024-bit key, not trusted (`EE certificate key too weak`) and self-signed.
