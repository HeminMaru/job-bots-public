# Job bots

Collects job postings from company job boards and job portals into a Postgres database, every few hours. It knows nothing
about candidates: the [job portal](../job-portal/README.md) is a separate project that reads the same database.

- Every job found in the U.S. is saved, whatever its title. For titles in cybersecurity, IT audit and technology risk the description is read too, once,
  and what it asks for is worked out (years, skills, pay, clearance and so on).
- Nothing is fetched twice. Jobs that have closed are marked, and jobs older than 21 days are deleted.
- `bots.toml` says what to look for and `companies.txt` lists extra companies. Both are kept in a private repository
  (see "On GitHub Actions" below); for a run on your own computer, put them next to this README.

## Try it here

    python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
    export DATABASE_URL=postgresql://...
    .venv/bin/python -m jobbots              # one run
    .venv/bin/python -m jobbots --every 3h   # keep going

Tests need an empty Postgres database whose name ends in `_test`: `TEST_DATABASE_URL=... python -m pytest`.

## Host it for free

Limits were read on 2026-12-20 on the pages of [Neon](https://neon.com/docs/introduction/plans),
[Oracle](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm) and
[GitHub](https://docs.github.com/en/billing/concepts/product-billing/github-actions).

### 1. The database, at Neon

Free: 1 GB of storage, 5 GB of traffic a month, and about 400 hours a month awake. It falls asleep when unused. Past a
monthly limit it stops until the next month; nothing is deleted.

1. Create an account and a project at neon.com, in a U.S. region.
2. Put two long passwords in [setup.sql](setup.sql) (do not save them in git) and run it in Neon's SQL editor.
3. Copy the connection address **without** "pooler" in the host. The bots need a direct connection.

### 2. Bring the saved jobs along (optional, once)

    DATABASE_URL=postgresql://bots:... python migrate.py ../job-finder/out/jobs.db

This copies the jobs, the known company boards and the count of Google searches. The old file is only read.

### 3. The bots, on an Oracle Always Free server

1. Create an account at oracle.com/cloud/free and an Ubuntu server of shape VM.Standard.A1.Flex with 1 or 2 OCPUs.
2. Install Docker there, and copy this folder to it.
3. `cp .env.example .env`, fill it in, then `docker compose up -d --build`. `docker compose logs -f` shows each run.

Oracle may take back a server that is nearly idle for 7 days. Nothing is lost, since the jobs are at Neon: make a new one
and repeat this step. Every 3 hours is the default because the database's free hours shrink with every run; look at Neon's
usage page after a few days before making it more often.

**Or on GitHub Actions**, without a server. This repository is public, so its runs cost no minutes; the settings stay
private. [run.yml](.github/workflows/run.yml) fetches `bots.toml` and `companies.txt` from the private repository
`HeminMaru/job-bots` with a read-only deploy key, and runs with `--public-log`, so the logs, which anyone can read,
name no company or site (the notes are kept in the database's `last_run`). Each job board has a bot of its own, in a GitHub job of its own, all
at the same time (`--bot NAME`, one per job); `--bot upkeep` does what they share (deleting jobs past the age limit,
checking which closed, following links to the employer). Bots of different boards may run side by side; the same bot
never runs twice at once. It needs three secrets here:
`DATABASE_URL`, `SERPAPI_KEY` and `SETTINGS_KEY` (the deploy key's private half).

## Google searches

They need a SerpApi key in `SERPAPI_KEY`. At most 7 a day are made, and the database keeps count, so a restart uses none.
**Do not give the key to these bots while the first job finder still uses it**: each keeps its own count, and together they
would pass the 250 a month.

## Adding facts about companies

`companies` has one row for each company, and its `id` stays the same after its jobs are gone. To add facts from another
dataset, put them in a table of their own that refers to `companies (id)`. Find the company of each row by its name:
`jobbots.core.company_key(name)` gives the value to look for in `companies.key`. Different companies can share a name, so
compare the website or state too if the dataset has them. If the rule in `company_key` changes, `_merge_companies` in
`store.py` may join two companies; it must then move their facts as well.

Facts that should also reach companies found later can instead be kept by `company_key`, as `h1b` is.

## Visa sponsors

`h1b` holds how many H-1B visas each employer asked for in the latest year loaded, from the Labor Department's files of
labor condition applications, by every name a company may go by: its own, its trade names, the name in its web
address (from the domain of the employer's mail; nothing else of an address is read), the start of its name and, for
large employers, its initials. Filings under one tax number count once, under each of the employer's names. `open_jobs.sponsor` gives each job what its company's name leads to. The Labor Department's site
refuses programs, so download the files by hand, one for each quarter (the last comes out in November), and
load all of a year's together from your computer:

    pip install openpyxl
    DATABASE_URL=... python -m jobbots.sponsors ~/Downloads/LCA_Disclosure_Data_FY2026_Q*.xlsx

The files name the people who filed; only the totals for each employer are kept. No filing does not mean that an employer
will not sponsor, and a filing does not mean that it sponsors for every job.
