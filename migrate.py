"""Copy the jobs, boards and the count of paid searches from the first job finder's SQLite file. Run it once, on an empty database.

    DATABASE_URL=... python migrate.py ../job-finder/out/jobs.db
"""

import os
import sqlite3
import sys
from datetime import date
from pathlib import Path

from psycopg.types.json import Jsonb

from jobbots.scope import load_scope
from jobbots.store import Store, _clean

JOBS = ("job_url", "title", "company", "location", "posted", "posted_at", "apply_url", "source", "origin", "detail_url",
        "description", "first_seen", "last_seen", "link_day", "closed")


def main(path: str) -> None:
    old = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    scope = load_scope(Path(__file__).with_name("bots.toml"))
    store = Store(os.environ["DATABASE_URL"], date.today())
    new = store.db
    if new.execute("SELECT EXISTS (SELECT 1 FROM jobs) AS x").fetchone()["x"]:
        sys.exit("the new database already has jobs")
    with new.transaction():
        ids = store._company_ids({_clean(name) for (name,) in old.execute("SELECT DISTINCT company FROM jobs")})
        columns = ["company_id" if c == "company" else c for c in JOBS]
        with new.cursor().copy(f"COPY jobs ({', '.join(columns)}, fits) FROM STDIN") as copy:
            for row in old.execute(f"SELECT {', '.join(JOBS)} FROM jobs"):
                if scope.covers(row[3]):
                    values = {c: _clean(x) if isinstance(x, str) else x for c, x in zip(JOBS, row, strict=True)}
                    if values["apply_url"] == values["job_url"]:
                        values["apply_url"] = None
                    values["company"] = ids[values["company"]]
                    copy.write_row((*values.values(), scope.wants(row[1])))
        for table, columns in (("boards", "origin, system, slug, host, company, interest, seen"), ("reads", "origin, at, back_at, tag"),
                               ("too_old", "job_url, day"), ("searches", "day, title, found")):
            with new.cursor().copy(f"COPY {table} ({columns}) FROM STDIN") as copy:
                for row in old.execute(f"SELECT {columns} FROM {table}"):
                    copy.write_row(row)
        # Lists already read need not be read again because the field is now a little wider.
        wanted = [scope.titles, scope.exclude, scope.locations, scope.workday_searches, scope.workday_quick]
        new.execute("INSERT INTO notes VALUES ('wanted', %s)", (Jsonb(wanted),))
    for table in ("jobs", "boards", "reads", "searches"):
        print(f"{new.execute(f'SELECT count(*) AS n FROM {table}').fetchone()['n']:,} {table}")
    store.close()


if __name__ == "__main__":
    main(sys.argv[1])
