# Tests and repository map

## Repository map

- `tools/hq-dashboard/server.py`: the protected local server and API; `write_queue.py`: durable spreadsheet saves;
  `ai_tasks.py`: the typed task queue and Codex worker; `pc_files.py`: CV, cover-letter and report downloads and Word export; `docx_export.py`: the Word converters and marker rules; `cv_onepage.py`: one-page trimmer; `cv_layout.py`: the shared CV Word style.
- `tools/tracker/`: the page source (`index.html`) and the plain tracker server; `port_tracker.py --backend pc` builds the page the server serves.
- `tools/hq-dashboard/hosted/`: page pieces, including styles, views, `tools.js`, `lead-policy.js`, `pc-data.js` and `pc-tools.js`.

## Tests

```powershell
python -I tools/hq-dashboard/test_ai_tasks.py
python -I tools/hq-dashboard/test_cv_onepage.py
python -I tools/hq-dashboard/test_pc_server.py
python -I tools/hq-dashboard/test_job_search.py
python -I tools/hq-dashboard/test_lead_policy.py
python -I tools/hq-dashboard/test_lead_ranker.py
python -I tools/hq-dashboard/test_link_fetch.py
node tools/hq-dashboard/test_importance.js
python -I tools/hq-dashboard/test_profile.py
python -I tools/hq-dashboard/test_rubric_versions.py
python -I tools/hq-dashboard/test_data_root.py
python -I tools/hq-dashboard/test_cv_quality.py
python -I tools/hq-dashboard/test_cv_fix.py
python -I tools/hq-dashboard/test_strong_cv.py
python -I tools/hq-dashboard/test_state_path.py
python -I tools/hq-dashboard/test_search_profile.py
python -I tools/hq-dashboard/test_daily_search.py
python -I tools/hq-dashboard/test_discovery_sources.py
python -I tools/hq-dashboard/test_ai_shadow.py
python -I tools/hq-dashboard/test_review_search.py
python -I tools/hq-dashboard/test_board_reads.py
python -I tools/tracker/test_store.py
python -I tools/tracker/test_stages.py
python -I tools/tracker/test_rounds.py
python -I tools/tracker/test_fresh.py
python -I tools/tracker/test_archive.py
python -I tools/tracker/test_age_rollover.py
python -I tools/tracker/test_migrations.py
python -I tools/tracker/test_land_search.py
python -I tools/tracker/test_daily_run.py
python -I tools/tracker/test_recheck.py
python -I tools/tracker/test_judge.py
```

The suites use fictional fixtures and never call a live model. First run `python tools/hq-dashboard/port_tracker.py --backend pc`. Node is needed for the JavaScript suite. The two browser cases need Playwright, WebKit, and Git for Windows OpenSSL at the fixed path described in [SETUP.md](SETUP.md#5-build-the-page-and-run-tests); CV fitting needs Windows Arial fonts. Runtime validation of this documentation change is Unverified.
