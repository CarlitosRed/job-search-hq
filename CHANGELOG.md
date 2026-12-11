# Changelog

All notable changes to Job Search HQ. Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow [Semantic Versioning](https://semver.org/).

## [1.1.0] - 2026-12-10

A month of work since the first release: a broader and safer search, a simpler score, more documents, and a refreshed interface.

### Added
- **Search anywhere.** Public web search, job feeds and aggregators now feed a **To review** queue. Jobs reach the tracker only when you say yes. Newer sources: Workable, Himalayas, Jobicy, RSS and Atom feeds, and employer career pages read through Workday, Ashby, Lever and Workable.
- **AI-planned search** with approvable filters, a daily-run scheduler, a separate budget for the judge, and an optional agent search paid by your own AI account. Postings older than 14 days are left out.
- **Simple 1 to 5 score** for each job, with a clear action (Apply now, Worth applying, Only with a reason, Worth a look, Skip) and quoted reasons. The judge can use Codex or Claude.
- **Review against your evidence:** each job is marked fit, stretch or out of reach.
- **Documents:** revise a draft with feedback, interview stories, outreach drafts, answers for application forms, and a job report with a score and a fake-posting check. Two career tasks can run at once.
- **Weekly applications target** on the Overview.
- **Interface refresh:** light and dark theme, a centered header, a two-column list with independent scrolling, and a chart switch on the Overview.
- A local context server for agents working on the project.

### Changed
- Search keys now live in `work/search-keys.json`, never in `settings.json`.
- Sign-in lockout is scoped per client address, so the owner can still sign in.
- Unreviewed scan finds move out of the tracker into an Old list.
- Sites that do not allow automatic reading are skipped, with a reason.

### Fixed
- Several flaky browser and launcher tests, and a race at test teardown.
- Safer saves and backups, one-page CV fitting, and paused-search notices.
- A task claimed while the app stops now returns to the queue.

### Security
- The agent credential folder is locked to the owner and system accounts on Windows.
- Secret scanning and push protection are enabled for the repository.

## [1.0.0] - 2026-11-06

First public release: a self-hosted job-search desk with an Excel-backed board, evidence-checked AI drafts, one-page CV tools and clean document downloads. Offline tests use fictional data only.

[1.1.0]: https://github.com/CarlitosRed/job-search-hq/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/CarlitosRed/job-search-hq/releases/tag/v1.0.0
