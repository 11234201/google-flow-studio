# Security Policy

## Session & Credential Hygiene

- Browser profiles (`.runtime/chrome-profile`), `gflow-cli` sessions (`.runtime/gflow-home`), cookies, and `.env` files are excluded via `.gitignore`. **Never commit session files, cookies, or tokens.**
- The HTTP REST API binds to `127.0.0.1` by default. Do **not** expose it directly to the public internet without adding authentication and TLS.
- Google Flow Studio strictly relies on user-authenticated browser sessions and pauses jobs (`waiting_for_user`) whenever login, 2FA, or verification is requested. It does not and will not include anti-bot or CAPTCHA bypass mechanisms.

## Reporting a Vulnerability

If you discover a security issue (such as path traversal, command injection, or unintended session exposure), please open a private security advisory on GitHub or contact the repository maintainer before public disclosure.
