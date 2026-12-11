# Security policy

Job Search HQ is a self-hosted tool that holds job-search data and an AI sign-in, so security reports are welcome and taken seriously.

## Report a vulnerability

Use GitHub's private reporting: [Report a vulnerability](https://github.com/CarlitosRed/job-search-hq/security/advisories/new). Please do not open a public issue or post details publicly before a fix is available.

Include what you found, the steps to reproduce it with fictional data, and the version or commit. Never send real tracker data, passwords or tokens.

You can expect an acknowledgement within a few days. This is a small project run by volunteers, so fix times vary; we will tell you what we decide.

## Supported versions

Only the latest release and the `main` branch receive fixes.

## In scope

- The local server and its API (login, sessions, lockout, Host and Origin checks, content security policy)
- Saving and backups of tracker data
- How posting text, evidence and drafts are passed to an AI provider
- Document export and download
- Anything that could leak files outside the data folder or let one web page act as the owner

## Out of scope

- Attacks that need the owner's PC or password already
- Problems in a tunnel or HTTPS host you configure yourself (for example the third-party service you choose for phone access)
- Findings from automated scanners with no demonstrated impact
- Social engineering

## Security model in brief

| Piece | How it is handled |
| --- | --- |
| Network | The server listens on `127.0.0.1` only. Remote access goes through a tunnel you control. |
| Login | One password you choose, stored only as a salted scrypt hash outside the repo, with sign-in lockout after repeated failures. |
| Browser | Secure, HttpOnly, SameSite=Strict cookie; exact Host and Origin checks on every write; same-origin content security policy. |
| AI | Drafting runs the AI CLI read-only with tools disabled. The selected provider receives eligible posting data and your evidence. |
| Data | Tracker data, passwords and generated files stay outside Git. Secret scanning and push protection are on for this repository. |

The full list of known limits is in the [README](README.md#safety-model).
