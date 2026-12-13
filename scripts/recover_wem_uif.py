"""Recover a missing WEM input day from AEMO's solved UIF constraint bounds.

Uses the first (primary) solution of each dispatch ZIP member. It never uses
cleared generation, dispatch caps or persistence as availability.
"""
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import struct
from urllib.request import Request, urlopen
import zipfile
import zlib

from scripts.fetch_wem_availability import COLUMNS, FACILITIES

BASE = "https://data.wa.aemo.com.au/public/market-data/wemde/dispatchSolution/dispatchData/previous/"


def fetch_range(url, start, stop):
    with urlopen(Request(url, headers={"Range": f"bytes={start}-{stop}"}), timeout=90) as response:
        if response.status != 206:
            raise ValueError("AEMO archive did not honour the requested byte range")
        return response.read(), dict(response.headers)


class CentralDirectory(io.RawIOBase):
    def __init__(self, url):
        self.url = url
        with urlopen(Request(url, headers={"Range": "bytes=-65536"}), timeout=90) as response:
            if response.status != 206:
                raise ValueError("Byte-range access required")
            self.tail = response.read()
            self.size = int(response.headers["Content-Range"].split("/")[-1])
            self.etag = response.headers.get("ETag")
        self.offset = self.size-len(self.tail)
        self.position = 0

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        self.position = offset if whence == 0 else self.position+offset if whence == 1 else self.size+offset
        return self.position

    def read(self, size=-1):
        stop = self.size if size < 0 else min(self.size, self.position+size)
        if self.position >= self.offset:
            data = self.tail[self.position-self.offset:stop-self.offset]
        else:
            data, _ = fetch_range(self.url, self.position, stop-1)
        self.position += len(data)
        return data


def primary_solution(url, info):
    for prefix in (131072, 262144, 524288, info.compress_size+1024):
        start = info.header_offset
        data, _ = fetch_range(url, start, start+min(prefix, info.compress_size+1024)-1)
        header = struct.unpack("<4s5H3I2H", data[:30])
        if header[0] != b"PK\x03\x04" or header[3] != 8:
            raise ValueError("Unexpected ZIP member compression")
        payload = data[30+header[-2]+header[-1]:]
        text = zlib.decompressobj(-15).decompress(payload).decode()
        match = re.search(r'"primaryDispatchInterval":"([^"]+)"', text)
        array = text.find('"solutionData":[')
        if not match or array < 0:
            continue
        try:
            solution, _ = json.JSONDecoder().raw_decode(text[array+len('"solutionData":['):])
        except json.JSONDecodeError:
            continue
        if solution["dispatchInterval"] != match.group(1):
            raise ValueError("First solution is not the primary dispatch interval")
        rows = []
        for constraint in solution["constraints"]:
            name = constraint["id"]
            prefix_id = "UnconstrainedInjectionForecast_Constraint_"
            if name.startswith(prefix_id) and name[len(prefix_id):] in FACILITIES:
                if constraint["operator"] != "LessThanOrEqualTo" or constraint["constraintType"] != "Formulation":
                    raise ValueError("Unexpected UIF constraint formulation")
                stamp = solution["dispatchInterval"]
                rows.append([stamp, name[len(prefix_id):], constraint["rightHandSideValue"],
                             "aemo_selected_uif", stamp])
        if len(rows) != len(FACILITIES):
            raise ValueError(f"Expected all independent UIF bounds; found {len(rows)}")
        return rows, dict(member=info.filename, byte_offset=start, prefix_bytes=len(data),
                         prefix_sha256=hashlib.sha256(data).hexdigest())
    raise ValueError(f"Could not decode primary solution in {info.filename}")


def recover(day, destination, intervals=None):
    url = BASE + f"DispatchSolutionReference_{day:%Y%m%d}.zip"
    remote = CentralDirectory(url)
    with zipfile.ZipFile(remote) as archive:
        members = archive.infolist()
    if intervals is not None:
        wanted = set(intervals)
        def timestamp(member):
            stamp = re.search(r"(\d{12})\.json$", member.filename)
            return datetime.strptime(stamp.group(1), "%Y%m%d%H%M").isoformat()+"+08:00" if stamp else None
        members = [member for member in members if timestamp(member) in wanted]
        if len(members) != len(wanted):
            raise ValueError("Some requested primary solutions are absent from the archive")
    rows, sources = [], []
    with ThreadPoolExecutor(max_workers=16) as pool:
        for result, source in pool.map(lambda item: primary_solution(url, item), members):
            rows.extend(result)
            sources.append(source)
    if len(rows) != (len(intervals) if intervals is not None else 288)*len(FACILITIES):
        raise ValueError(f"Incomplete recovered trading day: {len(rows)} rows")
    output = destination / f"uif_{day:%Y%m%d}.csv.gz"
    existing_meta = None
    if intervals is not None:
        existing_meta = json.loads(output.with_suffix(".json").read_text())
        with gzip.open(output, "rt", newline="") as f:
            original = list(csv.reader(f))[1:]
        replacement = {(row[0], row[1]) for row in rows}
        rows.extend(row for row in original if (row[0], row[1]) not in replacement)
    with gzip.open(output, "wt", newline="") as f:
        writer = csv.writer(f); writer.writerow(COLUMNS); writer.writerows(sorted(rows))
    meta = dict(day=str(day), source_url=url, source_etag=remote.etag, source_bytes=remote.size,
                rows=len(rows), extract=output.name, basis="AEMO selected UIF constraint RHS, primary dispatch solutions",
                range_extraction_checksums=sources)
    if existing_meta is not None:
        meta = dict(existing_meta, rows=len(rows), recovery_sources=[meta])
    output.with_suffix(".json").write_text(json.dumps(meta, indent=2))
    print(f"Recovered {len(rows)} independent UIF bounds for {day}", flush=True)


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--day", type=date.fromisoformat, required=True)
    p.add_argument("--destination", type=Path, required=True)
    p.add_argument("--intervals-file", type=Path)
    args = p.parse_args()
    recover(args.day, args.destination, json.loads(args.intervals_file.read_text()) if args.intervals_file else None)
