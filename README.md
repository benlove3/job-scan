# job_scan

A daily scanner that finds remote Sales Engineer, Solutions Engineer and Technical Account Manager roles matching a personal set of criteria, and sends a desktop notification when new ones appear.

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
3. Removes duplicates across sources, writes `report.html`, and pops up a notification for new matches.

## Setup

```bash
# optional: Himalayas API key (https://himalayas.app/api-keys)
echo '{"himalayas_api_key": "YOUR_KEY"}' > secrets.json && chmod 600 secrets.json

python3 -I test_filters.py           # run the filter tests
python3 -I scan_jobs.py --validate   # check which seed companies have job boards
python3 -I scan_jobs.py --dry-run    # fetch + filter, print results only
python3 -I scan_jobs.py --open       # real run: writes report.html and opens it
```

When run in a terminal, a status line shows which step is running (job boards, Himalayas search and page, other sources, filtering) with counts and elapsed time.

Settings (pay floors, title rules, keywords, Himalayas queries, top-picks count) are in `config.json`.

## Report

`report.html` starts with **Top picks**: a short list ranked by a transparent score. It favors customer-facing technical roles, overlap with your specialties, Colorado connections, realistic pay, fresh listings, and no quota, location or travel caveats. Each pick shows why it scored well. After that come new-since-last-scan roles, all current matches, and matches with no listed pay. Every row shows how long the role has been listed (from the source's posting date, or the date the scan first saw it).

### Optional: run on a schedule (systemd user timer)

```bash
cp systemd/job-scan.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now job-scan.timer
```

Edit the paths in `systemd/job-scan.service` to match where you cloned this.

## Data and terms

Job listings belong to the sites they come from. Himalayas, Remote OK and Remotive allow API use but not republishing their listings, so `report.html` and other generated files are git-ignored and should never be committed or shared.
