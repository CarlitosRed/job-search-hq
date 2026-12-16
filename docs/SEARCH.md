# Search and To review

The [README](../README.md) has the short version.

Set `search.review_queue` to `true` in your profile and sign in as its owner. The default is `false`. An existing `search.ai_shadow` setting supplies the default when `review_queue` is absent. The daily run records “Jobs reach the tracker only when you say yes” with either setting. With the queue off, the existing board search still supplies re-check snapshots.

New setups start with `daily_run.times: []` for manual search. To schedule a search, set the list to one or more distinct `HH:MM` times in private `settings.json`. Existing installations with the key missing keep the legacy `daily_run.at` time (06:00 by default) or, with review enabled, the 06:00 and 22:00 slots. Set `daily_run.timezone` to `"local"` or an IANA zone such as `"Europe/Madrid"`. A configured legacy `timezone_offset` still applies when `daily_run.timezone` is absent.

```powershell
python -I tools/tracker/daily_run.py --watch
```

Leave the scheduler running while the PC is on, or schedule the same script without `--watch` at each configured time. The default `daily_run.catch_up: "latest"` runs the most recent due slot once and records earlier skipped slots. A catch-up uses the slot's date throughout the run. `daily_run.enabled: false` pauses scheduled runs. Run once with `python -I tools/tracker/daily_run.py --trigger manual` to start a search immediately.

Choose Codex or Claude on the dashboard's **Search agent settings** page or set `ai.provider` in private settings. Automatic uses the only connected provider. With two or zero connections, the setup asks you to choose. The scheduled planner and judge honor an explicit `daily_run.judge_ai`; `null` follows the shared provider. The OpenAI search adapter uses its existing API-key or ChatGPT-plan setup. The Claude adapter uses Claude Code sign-in with WebSearch enabled and accepts `search_engines.agent_search.claude_model` (defaults to `sonnet`). Claude Code supplies estimated spend and observed search counts. The application independently confirms leads from either adapter.

Each run makes one search AI attempt, up to two attempts per profile each day. It uses the profile, evidence, owner choices and skip notes, tracker outcomes and yesterday’s engine counts. The search AI suggests role queries, places, employers and filters. Search runs automatically. Suggested filters take effect after Approve, and Undo approval removes the filter. During an outage the last valid plan can be reused once, then the profile’s lanes and words are used. The judge has a separate budget of up to 20 calls a day. It fills in the score and reasons when it can reach the AI.

### Search engines

Configured boards are a starting set. Public web results, named employers and aggregator leads can surface new employer boards. The search remembers boards whose public API responds and stops using a discovered board after 30 days of errors or empty results. Employer pages that require sign-in or a bot check, or return HTTP 403 or 429, are skipped with a reason. Aggregator leads require independent confirmation from the employer. Engine counts and hidden reasons are saved in `work/search-backlog.sqlite3`.

Copy `search-keys.example.json` to `work/search-keys.json` under your data root and fill in the credentials for the engines you use. The `work/` folder is ignored. Never commit `work/search-keys.json`. Keys in `settings.json` are ignored. When both files supply a credential, the value in `work/search-keys.json` takes precedence. If that file is invalid, the run reports the problem and continues with keyless engines.

Set provider, country, locale, LinkedIn path, and per-engine `enabled` flags in the `search_engines` object in `settings.json`.

```json
{
  "search_engines": {
    "web_search": {"provider": "brave"},
    "adzuna": {"country": "us"},
    "careerjet": {"locale": "en_US"},
    "linkedin": {"path": ""}
  }
}
```

Brave, Adzuna, Jooble and Careerjet are off until their credentials are supplied. Remotive, Remote OK, Arbeitnow, RSS and Atom feeds, jobsdato, employer careers pages, the configured board readers, Workable, Himalayas and Jobicy are enabled for review by default. Set an engine’s `enabled` to `false` to switch it off. Engine IDs include `careers_page`, `configured_boards`, `workday`, `workable_search`, `himalayas`, `jobicy`, `remotive`, `remoteok`, `arbeitnow`, `rss_feeds` and `jobsdato`.

The RSS and Atom engine starts with CafeRemote. To replace or extend the feed list, set `search_engines.rss_feeds.urls` in `settings.json`. Use an empty list to skip feed requests. The engine reads up to six feeds per run. jobsdato uses the planned role and place queries for up to six searches per run. Both use publication dates within the last 14 days to select leads for employer-site confirmation.

The optional `agent_search` engine is off by default. It uses OpenAI web search on the profile's own API account or eligible ChatGPT plan. The employer's posting must pass HQ's review checks before it appears in **To review**. [Set up the search agent](SETUP.md#optional-openai-search-agent).

The LinkedIn reader goes live with the email feature when you provide a local folder of alert `.eml` files, an `.eml` file, or an exported mbox file. The path is empty by default. It reads the export locally and never signs in to or scrapes LinkedIn.

The top-level `no_automatic_read_hosts` setting in private `settings.json` defaults to `["amazon.jobs", "amazon.com", "smartrecruiters.com"]`. It applies to posting links, re-checks, employer careers pages and public board requests. Each entry is a bare host name and covers its subdomains. Set `"no_automatic_read_hosts": []` to allow HQ to attempt public reads from those hosts. Pages that require sign-in, present a bot check or block access are still skipped.

The legacy `search.landing_score` and `search.daily_land_cap` values are still validated for profiles that contain them. The review flow does not use them.

### Replay a copy of the tracker

Point `JOB_SEARCH_HQ_DATA` at a test data folder containing a profile and a migrated SQLite tracker under `work/`. Enable `search.review_queue` in that profile and start the site using the same data root.

```powershell
python -I tools/hq-dashboard/ai_shadow.py --replay --days 14
```

Omit `--days` to consider all active rows. The 14-day filter still applies. Replay reads the saved tracker data, ignores the already-on-tracker rule, uses saved posting status where available and writes only to the review queue. Adding a job that is already a tracker row reuses that row. Skip records a skip. Replay makes no network or AI calls.

A removed or archived job may return once when the employer publishes a new posting. To record a removal separately, use the original link and removal date.

```powershell
python -I tools/hq-dashboard/ai_shadow.py --company "Fable Workshop" --title "Research Analyst" --link "https://example.invalid/posting/1" --removed-on 2026-11-18
```
