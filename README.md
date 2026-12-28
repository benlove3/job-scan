# job_scan

A daily scanner that finds remote Sales Engineer, Solutions Engineer and Technical Account Manager roles matching a personal set of criteria, and tracks applications with follow-up reminders.

Built with [Claude Code](https://claude.com/claude-code). Python standard library only.

## What it does

1. Pulls postings from public job APIs:
   - company job boards on **Greenhouse**, **Ashby** and **Lever** (starting list in `companies_seed.json`; new boards are discovered automatically)
   - the **Himalayas** remote-jobs search API (free API key)
   - **Remote OK** and **Remotive**
2. Filters each posting:
   - **Title:** Sales/Solutions Engineer family, Technical Account Manager and similar. Skips management and very senior levels.
   - **Location:** fully remote and open to a given state (Colorado here). Checks state lists, region names in titles, and "must reside in…" wording in descriptions.
   - **Pay:** top of the stated range at or above a floor (handles hourly rates and `$150K`-style amounts).
   - **Quota:** drops roles with an individual sales quota; flags team quotas and commission tied to individual targets.
   - **Drug tests and clearances:** drops roles that require a drug test or a government security clearance (including Public Trust); roles that only prefer or mention one are kept but flagged and ranked lower.
   - **Himalayas-specific:** stricter title rules, a higher pay floor, and an experience-keyword match.
3. Removes duplicates across sources and writes `report.html`, marking roles that are new since the last scan. The only desktop notification is the follow-up reminder (see below); new roles and source errors show in the terminal summary, the report and `scan.log`.

## Setup

```bash
# optional: Himalayas API key (https://himalayas.app/api-keys)
echo '{"himalayas_api_key": "YOUR_KEY"}' > secrets.json && chmod 600 secrets.json

python3 -I test_filters.py           # run the Python tests
node test_report.js                  # run the report page's JavaScript tests (optional; needs Node)
python3 -I scan_jobs.py --validate   # check which seed companies have job boards
python3 -I scan_jobs.py --dry-run    # fetch + filter, print results only
python3 -I scan_jobs.py --open --serve   # real run, then serve the interactive report (recommended)
python3 -I scan_jobs.py --serve          # serve the existing report without scanning
python3 -I scan_jobs.py --open           # real run, open report.html directly (read-only)
```

When run in a terminal, a status line shows progress with counts and elapsed time. The report header shows when the scan ran and how long it took.

All sources are fetched at the same time, since they're different servers: company boards (`board_workers` at once, default 12), Himalayas, Remote OK and Remotive.

Himalayas paces itself to its published limits for API-key holders: 60 requests a minute and 10,000 a day (https://himalayas.app/api). By default it uses `himalayas_requests_per_minute` (50), and responses served from Himalayas' cache don't count. If Himalayas returns a short `Retry-After`, the scan waits that long. If the wait is long (the daily allowance is used up), it skips Himalayas for that run. Without a key it pauses `himalayas_delay_seconds` between requests, because those limits aren't published. Greenhouse, Lever and Ashby don't publish a limit for reading job listings.

Finding companies: the scan checks each company on the seed list (`companies_seed.json`) against Greenhouse, Lever and Ashby. On every run it also probes up to `max_discovery_probes` new companies taken from relevant aggregator postings. Himalayas gives a company slug; for Remote OK and Remotive the board name is guessed from the company name. Companies marked "no board" are re-checked once their last check is `recheck_no_board_days` old (default 30), up to `recheck_per_run` (default 25) per run, because companies switch job systems. A board that starts returning "not found" is re-checked in the same run.

Settings (pay floors, title rules, keywords, Himalayas queries, top-picks count, pacing) are in `config.json`.

## Report

### Interactive tracking

With `--serve`, the report opens at `http://127.0.0.1:8765/` (local only; Ctrl+C stops it) and becomes a tracker:

- **Status** on every role (Interested, Applied, Interviewing, Offer, Rejected, Withdrawn), with a dated history. Applied roles stay listed under **My applications** even after the posting disappears.
- **Follow-ups:** marking a role Applied starts a countdown (7 days by default, adjustable in Settings). Due follow-ups show at the top of the page and trigger a desktop notification on the next scan. **Find contacts** shows any recruiter name or email in the posting, search links to check yourself, a copyable research request for Claude, and a follow-up email draft. Nothing scrapes LinkedIn or people-search sites.
- **Notes** on each role, saved automatically.
- **Hide** roles you don't want: they leave every section and stop triggering alerts (unhide them from the Hidden section).
- **Filter and search** by text, status, company and source; new-only and has-pay toggles. Filters are kept in the page address, so a filtered view can be bookmarked.
- **Sort any table by clicking a column header** (role, company, location, pay, listed date, score, notes, source, status, and the dates in Follow-ups and My applications). Click again to reverse, and a third time to return to that table's default order. Each table sorts on its own, blanks always go last, and ties go to the higher score. Sorts are kept in the page address too.
- **Ranking panel:** a 0×–3× slider for each part of the score. Top picks re-rank instantly, and the next scan uses the same weights.
- **Dark mode** toggle (follows the system setting until you choose).

Everything you set is saved in `tracker.json` (git-ignored). Opening `report.html` directly as a file still works, but read-only.

### Sections

`report.html` starts with **Top picks**: a short list ranked by a transparent score. It favors customer-facing technical roles, overlap with your specialties, Colorado connections, realistic pay, fresh listings, and no quota, location or travel caveats. Each pick shows why it scored well. Once you mark a role **Applied** (or move it further along: Interviewing, Offer, Rejected, Withdrawn), it leaves Top picks and the next-best role takes its place. It stays in My applications and the full lists. After that come new-since-last-scan roles, all current matches, and matches with no listed pay. Every row shows how long the role has been listed (from the source's posting date, or the date the scan first saw it).

### Optional: run on a schedule (systemd user timer)

```bash
cp systemd/job-scan.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now job-scan.timer
```

Edit the paths in `systemd/job-scan.service` to match where you cloned this.

## Data and terms

Job listings belong to the sites they come from. Himalayas, Remote OK and Remotive allow API use but not republishing their listings, so `report.html` and other generated files are git-ignored and should never be committed or shared.
