<h1 align="center">Job Search HQ</h1>

<p align="center"><strong>A self-hosted job-search desk with evidence-checked AI drafts. You approve every line.</strong></p>

<p align="center">[![tests](https://github.com/CarlitosRed/job-search-hq/actions/workflows/tests.yml/badge.svg)](https://github.com/CarlitosRed/job-search-hq/actions/workflows/tests.yml) [![release](https://img.shields.io/github/v/release/CarlitosRed/job-search-hq)](https://github.com/CarlitosRed/job-search-hq/releases) [![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)</p>

<p align="center"><img src="docs/assets/overview.png" alt="Job Search HQ overview: stage counts and a pipeline summary, shown with fictional demo data" width="900"></p>

<p align="center"><a href="SETUP.md">Setup</a> · <a href="docs/design/try-it.md">Try it with demo data</a> · <a href="docs/ARCHITECTURE.md">Architecture</a> · <a href="CHANGELOG.md">Changelog</a> · <a href="SECURITY.md">Security</a></p>

## Why it exists

Most job tools want your data and apply for you. Job Search HQ keeps your leads, evidence and drafts on your own PC, uses the AI sign-in you already have, and never sends anything on its own. Every factual claim in a CV or cover letter draft must trace to a piece of evidence you wrote, and you review the draft before you use it.

> Built by two people, each directing AI agents (Claude and Codex), with a human owner who set the goals and approved every change. The code is small on purpose, and it ships with offline tests that use only fictional data.

## What you get

- **Board, list, overview and contacts** over your tracker, with durable saves and visible conflicts.
- **Search and review.** Public employer systems, web search and job feeds feed a newest-first To review list of open postings from the last 14 days. Jobs reach the tracker only when you say yes. [Details](docs/SEARCH.md)
- **Scores and reasons.** Each job gets a 1.0 to 5.0 score with quoted reasons and the evidence behind them.
- **Evidence-checked drafts.** One-page CV and cover-letter drafts that cite your own `verified` or `stated` evidence. The app checks that cited evidence exists; a human reviews every line. [Details](docs/FEATURES.md)
- **Clean Word documents** you can download on your phone.
- **No auto-apply, no sending.** You press the buttons.

## Quick start

```powershell
python -m pip install --require-hashes -r requirements.txt
python tools/hq-dashboard/port_tracker.py --backend pc
python tools/hq-dashboard/server.py
```

Then open `http://127.0.0.1:8770`. [SETUP.md](SETUP.md) covers Python 3.12, a fictional demo workbook, setting your password, optional HTTPS phone access, backups and known gaps.

## Safety model

| Piece | How it is handled |
| --- | --- |
| Network | Server listens on `127.0.0.1` only. Remote access is through a tunnel you control (Tailscale Funnel is described in `SETUP.md`). |
| Login | One password you choose, stored only as a salted scrypt hash outside the repo; sign-in lockout after repeated failures, scoped per client address; `--unlock` clears it locally. |
| Browser | Secure, HttpOnly, SameSite=Strict cookie; exact Host and Origin checks on every write; a content security policy (same-origin resources only, inline scripts allowed because the page is one file); no directory serving. |
| AI | Drafting uses the Codex CLI in read-only mode with shell, plugins, hooks and web search disabled. The scheduled planner and judge use the selected CLI and its local sign-in, with tools disabled. The selected provider receives eligible posting data and evidence. The optional search agent sends filtered search queries to the provider selected in AI settings. |
| Data | The tracker data (`work/`), passwords and generated files live outside Git. Your real `evidence/` files and `rules.md` are git-ignored too; only the fictional `*-example-*` files and `rules.example.md` are tracked. |

Known limits: one pending edit at a time; a changed tracker produces a conflict message instead of merging;
AI tasks that were running at a restart are marked interrupted rather than rerun (queued tasks can still run);
page fit uses font metrics and needs visual review in Word or Pages.

## Docs

| | |
| --- | --- |
| [SETUP.md](SETUP.md) | Install, password, phone access, backups |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Components and data boundaries |
| [docs/FEATURES.md](docs/FEATURES.md) | Every feature in detail |
| [docs/SEARCH.md](docs/SEARCH.md) | Search engines, review queue, scheduling |
| [docs/TESTING.md](docs/TESTING.md) | Repository map and test commands |
| [docs/design/](docs/design/README.md) | Screens, stages, API |

## Contributing

Design and UI work is welcome. [CONTRIBUTING.md](CONTRIBUTING.md) says which files are safe to change and which need the owner. Found a bug or have an idea? Open an [issue](../../issues/new/choose). Security problems: see [SECURITY.md](SECURITY.md).

## License

MIT. Use it, change it, tell me what broke.
