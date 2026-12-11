# Job source capabilities

Baseline checked 2026-12-06. CHQ-45 provider checks ran on 2026-12-09.
Live checks used public, read-only requests. Limits in
this table are provider limits where documented. The engine has separate
request budgets.

| Source | Countries or locales | Posting age and limits | Terms and verification |
| --- | --- | --- | --- |
| Himalayas | Remote. Search takes an ISO alpha-2 `country` and includes worldwide jobs. | No documented date cutoff. Sort by `recent` or filter locally using publication dates. Browse pages hold up to 20. Keys allow 60 requests/minute and 10,000/day. Anonymous limits are lower. | Live GETs with `country=CR` and `country=UY` returned HTTP 200 with 20 rows each and different estimated totals (4,541 and 4,278). Preserve the provider Apply URL and visible attribution, remove expired jobs, and keep listings on apps you operate. [API](https://himalayas.app/api), [terms](https://himalayas.app/terms) |
| Workable | Public discovery uses `location` free text. Employer boards are scoped to the employer. | Discovery sends `day_range`. Requests for 0, 1, 14, 30 and 90 all returned HTTP 403 (error 1010). Supported range and filtering semantics are unverified. | Public routes have no documented quota here. Review Workable terms before redistribution. [Terms](https://www.workable.com/terms), [developer docs](https://workable.readme.io/) |
| Careerjet | V4 uses a language-country `locale_code` and optional location. `es_CR` is unverified: needs an API key. The unauthenticated probe returned HTTP 401 before locale validation. | No posting-age parameter in the published list. Up to 100 per page, pages 1–10, or offset up to 999. | Each publisher site requires a key. [Publisher API](https://www.careerjet.com/partners/api/) |
| Adzuna | The published schema lists 19 market codes: `at au be br ca ch de es fr gb in it mx nl nz pl sg us za`. Live coverage is unverified: needs an API key. | `max_days_old` is documented in the endpoint schema. Its upper bound is unverified: needs an API key. Quotas depend on plan. | Display linked attribution. Commercial use can require a licence. [Endpoint schema](https://developer.adzuna.com/swagger/spec/test2.json), [terms](https://developer.adzuna.com/docs/terms_of_service) |
| Jooble | A separate key selects each country's domain. Live regional coverage is unverified: needs an API key. | No request date filter documented. Free plan allows 100 requests per day per regional key, resetting at midnight UTC. | Query through the appropriate regional API. [REST API and limits](https://help.jooble.org/en/support/solutions/articles/60001448238-rest-api-documentation) |
| Jobicy | Remote. The documented `geo` uses a location slug. | The current Jobs API covers the last seven days and caps `count` at 100 per page and requests at one per second per IP. | Attribute Jobicy and follow its polling guidance. Documentation verified, taxonomy not re-probed. [API](https://jobicy.com/jobs-rss-feed) |
| Remotive | Remote. Location is a listing field. | Filter date locally. Poll up to four times per day under the public API terms. | Credit and link to Remotive. Review third-party reposting restrictions. Documentation verified. [API](https://remotive.com/remote-jobs/api) |
| Remote OK | Remote. Geographic eligibility varies by posting. | Local date filter. Provider cap unverified. | Credit and link back. [Feed](https://remoteok.com/api) |
| Arbeitnow | Europe-focused. Country filter unverified. | Local date filter. API client follows pagination. Provider cap unverified. | Review site terms for redistribution. [API](https://www.arbeitnow.com/api) |
| Greenhouse, Lever, Ashby | Individual employer board. Geographic eligibility is posting-specific. | Use dates returned by the board. No shared date-window parameter. Provider quotas unverified. | Public read APIs. Respect board-specific terms. [Greenhouse](https://developers.greenhouse.io/job-board.html), [Lever](https://github.com/lever/postings-api), [Ashby](https://developers.ashbyhq.com/docs/public-job-posting-api) |
| Workday | Individual employer site and location facets offered by that site. | Local date filtering, with engine page and time budgets. API and quotas unverified. | Public career sites may have employer-specific terms. |
| RSS, jobsdato, LinkedIn alerts and employer pages | Coverage depends on the feed, saved alert or employer site. | Local date filtering when publication dates are available. Provider limits unverified. | Review the source's own terms. Alerts and discovery results are lead inputs. |
| LinkedIn guest (`linkedin_guest`) | Searches the selected profile's places and title queries. | Uses the guest search age filter, absolute card or posting dates, at least three seconds between requests, and at most 25 requests per run. | Uses public guest endpoints. Stops for the run on sign-in, CAPTCHA, or provider blocks, including HTTP 429 and 999. |
| Get on Board (`getonbrd`) | LATAM markets and remote listings with stated eligibility. | Uses the public search API and filters the publication timestamp locally. | [Public API overview](https://www.getonbrd.com/user-manual/get-on-board-s-api) |
| Elempleo (`elempleo`) | Uses the provider's country storefronts. | Reads the listing's absolute publication date and location. | Reads public searches and vacancy pages. |
| SuccessFactors, Oracle Recruiting Cloud and Cornerstone | The employer's public career site. | Uses employer publication dates when present. | Reads a board and individual postings. Cornerstone's career-site authorization is held in memory for the run. |
| Amazon Jobs | Searches profile title queries in profile places. | Uses the public search record's publication date. | Reads results and looks up individual postings by their public job ID. |
| Agent and web search | Market specified in the prompt or search query. | Prompt or query constraints guide discovery. Employer confirmation checks the age. | Account-specific access, limits and terms. |

## Select sources for a profile

An existing profile with no `search.sources` uses the earlier dispatch for
its runner. Set `search.sources` to a list of source IDs to choose the exact
set, or to `[]` to turn off optional sources. A source can still need API
credentials, employer boards, feeds or a supported market.

For a new profile, run the following command from the app folder and edit
the resulting profile before searching.

```powershell
python tools/hq-dashboard/search_profile.py --starter examples/profile-example-operations.json --output profile.json
```

When there is no settings file, setup writes a `settings.json` with
`daily_run.times: []` next to the new `profile.json`. Add times there to
enable scheduling. Select a provider on the Search agent settings page
when Automatic has two or no connected providers.

The starter list offers configured boards, Workday, employer careers pages,
Workable, Himalayas, Jobicy, Remotive, Remote OK, Arbeitnow, and RSS. It omits
remote-only feeds when the chosen work modes exclude remote and includes
Get on Board and Elempleo for the home markets each serves. To use LinkedIn
guest search, add `linkedin_guest` to `search.sources`. Previously saved
source lists keep their selections. Copy any
[starter employer board examples](../examples/starter-employer-boards.json)
you want into `search.companies`. To use CafeRemote or another feed, add its
URL to `search_engines.rss_feeds.urls` in your settings.

Use `search_engines.adzuna.markets` or `search_engines.careerjet.locales` to
map a specific place or country to a provider code. For example,
`{"Spain": "es"}` maps Spain to Adzuna's documented market, and
`{"Spain": "es_ES"}` explicitly selects a Careerjet locale. Without a
mapping, these sources derive the market from a country in the profile.
Careerjet's derived locales are unverified. The run reports skipped
markets and provider errors.

Use `search.market_priority` to order preferred markets. An empty list
rotates the starting market between review runs and by date in the legacy runner.
`work_rules.work_modes` accepts remote, hybrid and on-site. An empty list
allows any mode. Postings with an unknown mode remain eligible for review.

Platform read restrictions are separate from the profile owner's
`no_automatic_read_hosts` settings list. New starter profiles begin with
an empty list. Profiles using legacy dispatch keep the earlier bundled
host list until the user sets their own list. Existing per-host safeguards
still apply to public requests.

LinkedIn alerts and guest results, Get on Board, and Elempleo can supply
an approximate date for the review queue when a matching employer posting
cannot be found. These items still pass the profile's date, title, exclusion,
work mode, and place checks. The review card shows **Date not confirmed by
employer**. The owner can add the item by choosing Yes.
