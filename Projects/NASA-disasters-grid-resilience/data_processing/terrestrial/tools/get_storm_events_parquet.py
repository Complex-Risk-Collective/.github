"""Get NOAA Storm Events data from NCEI's public Google Cloud copy (Parquet).

Works when the Storm Events CSV website is down. Based on NCEI's notebook:
https://github.com/NCEI-NOAAGov/data-tour-notebooks/tree/github/storm-events-database

Usage:
    pip install duckdb pandas
    python get_storm_events_parquet.py --years 2024 2025 --out storm_events
    # small test: one month, optionally only some event types
    python get_storm_events_parquet.py --years 2024 --months 8 --out test
    python get_storm_events_parquet.py --years 2024 --months 5 6 --event-types Hail "Thunderstorm Wind"

Writes, per year, the details table (one row per event) and the locations
table (extra lat/lon points along tornado/flood paths) as CSV and Parquet.
"""
import argparse
from pathlib import Path

import duckdb

BUCKET = "gs://noaa-ncei-ipg/notebooks/data/stormevents"
DETAILS = f"{BUCKET}/storm_events_database_details/*/*.parquet"
LOCATIONS = f"{BUCKET}/storm_events_database_locations.parquet"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", nargs="+", type=int, default=[2024, 2025])
    ap.add_argument("--out", default="storm_events")
    ap.add_argument("--months", nargs="+", type=int, choices=range(1, 13),
                    help="only these begin months (1-12); default all")
    ap.add_argument("--event-types", nargs="+",
                    help='only these EVENT_TYPE values, e.g. Hail "Flash Flood"')
    ap.add_argument("--no-locations", action="store_true")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect()
    con.sql("INSTALL httpfs; LOAD httpfs;")
    con.sql("SET s3_endpoint='storage.googleapis.com'")

    for year in args.years:
        where = [f"YEAR = {year}"]
        tag = str(year)
        if args.months:
            yms = ", ".join(str(year * 100 + m) for m in args.months)
            where.append(f"BEGIN_YEARMONTH IN ({yms})")
            tag += "_m" + "-".join(f"{m:02d}" for m in args.months)
        if args.event_types:
            types = ", ".join("'" + t.replace("'", "''") + "'" for t in args.event_types)
            where.append(f"EVENT_TYPE IN ({types})")
            tag += "_subset"

        details = con.sql(f"""
            SELECT * FROM read_parquet('{DETAILS}',
                                       hive_partitioning=true, union_by_name=true)
            WHERE {' AND '.join(where)}""")
        df = details.df()
        if df.empty:
            print(f"{tag}: no records found")
            continue
        df.to_csv(out / f"storm_events_details_{tag}.csv", index=False)
        df.to_parquet(out / f"storm_events_details_{tag}.parquet", index=False)
        print(f"{tag}: {len(df):,} events, {df.EVENT_TYPE.nunique()} event types, "
              f"latest begin {df.BEGIN_YEARMONTH.max()}")

        if not args.no_locations:
            con.register("ids", df[["EVENT_ID"]])
            loc = con.sql(f"""
                SELECT l.* FROM read_parquet('{LOCATIONS}', union_by_name=true) l
                JOIN ids USING (EVENT_ID)""").df()
            loc.to_csv(out / f"storm_events_locations_{tag}.csv", index=False)
            print(f"{tag}: {len(loc):,} location points")
            con.unregister("ids")


if __name__ == "__main__":
    main()
