"""Acquire independent WEM UIF telemetry from AEMO's public dispatch-case archive.

Standalone acquisition only. Raw daily ZIPs are parsed incrementally; compact
daily extracts and source checksums allow interrupted runs to resume.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from datetime import date, timedelta
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
from urllib.request import urlopen
import zipfile

BASE = "https://data.wa.aemo.com.au/public/market-data/wemde/caseInputData/previous/"
HEADER = re.compile(rb'"dispatchInterval":"([^"]+)","primaryDispatchInterval":"([^"]+)"')
SIGNAL = re.compile(rb'\{"tag":"([^".]+)\.energy\.unconstrainedIFScada"[^{}]+\}')
FACILITIES = (
    "ALBANY_WF1", "ALINTA_WWF", "BADGINGARRA_WF1", "EDWFMAN_WF1",
    "FLATROCKS_WF1", "GRASMERE_WF1", "GREENOUGH_RIVER_PV1",
    "INVESTEC_COLLGAR_WF1", "MERSOLAR_PV1", "MWF_MUMBIDA_WF1",
    "WARRADARGE_WF1", "YANDIN_WF1", "SBSOLAR1_CUNDERDIN_PV1",
)
COLUMNS = ["timestamp", "facility_code", "available_mw", "quality", "as_at"]


def extract_stream(stream):
    """Read telemetry arrays without materialising the large constraint trees."""
    buf = b""
    stamp = None
    while True:
        chunk = stream.read(1024 * 1024)
        if chunk:
            buf += chunk
        while True:
            if stamp is None:
                match = HEADER.search(buf)
                if not match:
                    buf = buf[-256:]
                    break
                stamp = match.group(1) if match.group(1) == match.group(2) else b""
                buf = buf[match.end():]
            start = buf.find(b'"scada":[')
            if start < 0:
                break
            end = buf.find(b'],"constraintLookUp"', start)
            if end < 0:
                break
            if stamp:
                for match in SIGNAL.finditer(buf, start, end):
                    code = match.group(1).decode()
                    if code in FACILITIES:
                        signal = json.loads(match.group())
                        yield [stamp.decode(), code, signal["value"],
                               signal["qualityFlag"], signal["asAtTimeStamp"]]
            buf = buf[end+2:]
            stamp = None
        if not chunk:
            if stamp is not None:
                raise ValueError("Incomplete telemetry array in dispatch archive")
            return


def acquire_day(day, destination, existing_raw=None):
    output = destination / f"uif_{day:%Y%m%d}.csv.gz"
    audit = output.with_suffix(".json")
    if output.exists() and audit.exists():
        return json.loads(audit.read_text())
    name = f"ReferenceDispatchCase_{day:%Y%m%d}.zip"
    source = BASE + name
    raw = existing_raw / name if existing_raw else None
    if raw and raw.exists():
        data = raw.read_bytes()
    else:
        with urlopen(source, timeout=90) as response:
            data = response.read()
    count = 0
    temporary = output.with_suffix(".tmp")
    with gzip.open(temporary, "wt", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(COLUMNS)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for member in archive.namelist():
                if member.endswith(".json"):
                    with archive.open(member) as stream:
                        for row in extract_stream(stream):
                            writer.writerow(row)
                            count += 1
    if count < 12 * 288:
        raise ValueError(f"Too few UIF records in {name}: {count}")
    temporary.replace(output)
    record = dict(day=str(day), source_url=source, sha256=hashlib.sha256(data).hexdigest(),
                  source_bytes=len(data), rows=count, extract=output.name)
    audit.write_text(json.dumps(record, indent=2))
    return record


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--year", type=int, default=2025)
    p.add_argument("--workers", type=int, default=16)
    p.add_argument("--destination", type=Path, required=True)
    p.add_argument("--existing-raw", type=Path)
    args = p.parse_args()
    args.destination.mkdir(parents=True, exist_ok=True)
    first, last = date(args.year-1, 12, 31), date(args.year, 12, 31)
    days = [first + timedelta(days=n) for n in range((last-first).days+1)]
    records, failures = [], []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(acquire_day, d, args.destination, args.existing_raw): d for d in days}
        for future in as_completed(futures):
            day = futures[future]
            try:
                records.append(future.result())
            except Exception as exc:
                failures.append(dict(day=str(day), error=str(exc)))
            (args.destination / "acquisition.json").write_text(json.dumps(
                dict(year=args.year, records=sorted(records, key=lambda x: x["day"]), failures=failures), indent=2))
            if len(records) % 5 == 0 or failures:
                print(f"{len(records)}/{len(days)} daily UIF archives extracted; failures={len(failures)}", flush=True)
    if failures:
        raise SystemExit("Some acquisition days failed; see acquisition.json")


if __name__ == "__main__":
    main()
