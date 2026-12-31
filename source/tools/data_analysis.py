import asyncio
import csv
from dataclasses import dataclass
import json
import math
from pathlib import Path
import subprocess
from typing import Annotated

from pydantic import Field

from source.tools.file_ops import _resolve_safe_path
from source.tools.registry import tool

GO_BINARY = Path(__file__).resolve().parents[2] / "build" / "jnexus-aggregate"
GO_THRESHOLD = 256 * 1024
SPACE = " \t\r\n\v\f"
Column = Annotated[str, Field(min_length=1, max_length=128)]
Columns = Annotated[list[Column], Field(min_length=1, max_length=16)]


def _table(root, path):
    _, target = _resolve_safe_path(root, path)
    if target.suffix.lower() not in (".csv", ".tsv"):
        raise ValueError("Expected a .csv or .tsv file.")
    if not target.is_file():
        raise FileNotFoundError("Table not found.")
    if target.stat().st_size > 128 * 1024**2:
        raise ValueError("Table exceeds 128 MiB.")
    return target


def _rows(stream, target):
    delimiter = "\t" if target.suffix.lower() == ".tsv" else ","
    try:
        reader = csv.reader(stream, delimiter=delimiter, strict=True)
        header = [s.strip(SPACE) for s in next((r for r in reader if r), [])]
        if (not header or len(header) > 128 or len(set(header)) != len(header)
                or any(not s or len(s.encode()) > 128 for s in header)):
            raise ValueError("Expected 1–128 unique nonempty column names, each <=128 bytes.")
        yield header
        for row in reader:
            if not row:
                continue
            if len(row) != len(header) or any(len(s.encode()) > 65536 for s in row):
                raise ValueError(f"Invalid width or oversized cell near line {reader.line_num}.")
            yield row
    except (csv.Error, UnicodeDecodeError) as exc:
        raise ValueError("Malformed CSV/TSV or invalid UTF-8.") from exc


def _number(cell):
    if not cell.isascii() or "_" in cell:
        return None
    try:
        value = float(cell)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


@dataclass
class _Stats:
    n: int = 0
    missing: int = 0
    text: int = 0
    low: float = math.inf
    high: float = -math.inf
    mean: float = 0
    m2: float = 0

    def add(self, cell):
        if not cell:
            self.missing += 1
            return
        value = _number(cell)
        if value is None:
            self.text += 1
            return
        self.low = min(self.low, value)
        self.high = max(self.high, value)
        self.n += 1
        delta = value - self.mean
        self.mean += delta / self.n
        self.m2 += delta * (value - self.mean)

    def result(self):
        if not math.isfinite(self.m2):
            raise ValueError("Numeric overflow in profile.")
        kind = "mixed" if self.text else "numeric"
        if not self.n:
            kind = "text" if self.text else "empty"
        return dict(kind=kind, missing=self.missing, numeric=self.n, non_numeric=self.text,
                    min=self.low if self.n else None, max=self.high if self.n else None,
                    mean=self.mean if self.n else None,
                    sample_std=math.sqrt(self.m2 / (self.n - 1)) if self.n > 1 else None)


def _scan(target, operation, columns, limit=0, offset=0):
    with target.open(encoding="utf-8-sig", newline=None) as stream:
        rows = _rows(stream, target)
        header = next(rows)
        selected = columns or header[:16]
        if len(set(selected)) != len(selected) or not set(selected).issubset(header):
            raise ValueError("Select distinct existing columns.")
        indices = [header.index(name) for name in selected]
        total = 0
        if operation == "preview":
            sample = []
            clipped = False
            for total, row in enumerate(rows, 1):
                if total <= offset:
                    continue
                if len(sample) == limit:
                    break
                clipped |= any(len(row[i]) > 120 for i in indices)
                sample.append([row[i][:120] for i in indices])
            return dict(header=header, columns=selected, rows=sample, offset=offset,
                        has_more=total > offset + limit, cells_clipped=clipped)
        if operation == "profile":
            stats = {name: _Stats() for name in selected}
            for total, row in enumerate(rows, 1):
                for i, stat in zip(indices, stats.values()):
                    stat.add(row[i].strip(SPACE))
            return dict(rows=total, column_count=len(header),
                        columns={k: v.result() for k, v in stats.items()})

        ix, iy = indices
        n = 0
        mx = my = xx = yy = xy = 0.0
        for total, row in enumerate(rows, 1):
            x, y = _number(row[ix].strip(SPACE)), _number(row[iy].strip(SPACE))
            if x is None or y is None:
                continue
            n += 1
            dx, dy = x - mx, y - my
            mx += dx / n
            my += dy / n
            xx += dx * (x - mx)
            yy += dy * (y - my)
            xy += dx * (y - my)
        if not all(map(math.isfinite, (xx, yy, xy))):
            raise ValueError("Numeric overflow in Pearson correlation.")
        r = xy / math.sqrt(xx) / math.sqrt(yy) if xx and yy else None
        return dict(rows=total, n=n, skipped=total - n, r=r)


@tool(max_retries=0)
async def csv_preview(path: str, columns: Columns | None = None,
                      limit: Annotated[int, Field(ge=1, le=20)] = 5,
                      offset: Annotated[int, Field(ge=0)] = 0, *, allowed_root):
    """Preview UTF-8 CSV/TSV records and full header. Defaults to first 16 columns, 120 chars per cell."""
    return await asyncio.to_thread(_scan, _table(allowed_root, path), "preview", columns, limit, offset)


@tool(max_retries=0)
async def csv_profile(path: str, columns: Columns | None = None, *, allowed_root):
    """Profile CSV/TSV columns (default first 16). Count blanks, text and finite numbers. Stats use numbers only."""
    return await asyncio.to_thread(_scan, _table(allowed_root, path), "profile", columns)


@tool(max_retries=0)
async def csv_pearson(path: str, x: Column, y: Column, *, allowed_root):
    """Pearson correlation of two distinct CSV/TSV columns. Skip incomplete or nonnumeric pairs."""
    return await asyncio.to_thread(_scan, _table(allowed_root, path), "pearson", [x, y])


def _aggregate(target, group_by, value, limit):
    if target.stat().st_size >= GO_THRESHOLD and GO_BINARY.is_file():
        args = [str(GO_BINARY), target.suffix[1:].lower(), group_by, value or "", str(limit)]
        with target.open("rb") as stream:
            try:
                result = subprocess.run(args, stdin=stream, capture_output=True, timeout=12)
            except subprocess.TimeoutExpired as exc:
                raise TimeoutError from exc
            except OSError:
                pass  # Missing execute permission or incompatible binary. Use Python.
            else:
                if result.returncode:
                    raise ValueError("Go CSV aggregation failed. Check format, columns, values and limits.")
                return dict(engine="go", **json.loads(result.stdout))

    groups = {}
    total = 0
    with target.open(encoding="utf-8-sig", newline=None) as stream:
        rows = _rows(stream, target)
        header = next(rows)
        key_index = header.index(group_by)
        value_index = header.index(value) if value else None
        for total, row in enumerate(rows, 1):
            key = row[key_index]
            if len(key.encode()) > 256:
                raise ValueError("Group key exceeds 256 bytes.")
            if key not in groups:
                if len(groups) >= 10000:
                    raise ValueError("More than 10000 groups.")
                groups[key] = dict(key=key, count=0, n=0, sum=None, mean=None, min=None, max=None)
            group = groups[key]
            group["count"] += 1
            if value_index is None:
                continue
            cell = row[value_index].strip(SPACE)
            if not cell:
                continue
            number = _number(cell)
            if number is None:
                raise ValueError(f"Invalid number in data record {total}.")
            group["n"] += 1
            group["sum"] = (group["sum"] or 0.0) + number
            if not math.isfinite(group["sum"]):
                raise ValueError("Group sum overflow.")
            group["min"] = number if group["min"] is None else min(group["min"], number)
            group["max"] = number if group["max"] is None else max(group["max"], number)
    output = list(groups.values())[:limit]
    for group in output:
        if group["n"]:
            group["mean"] = group["sum"] / group["n"]
    return dict(engine="python", rows=total, group_count=len(groups),
                groups=output, truncated=len(groups) > limit)


@tool(max_retries=0)
async def csv_group_agg(path: str, group_by: Column, value: Column | None = None,
                        limit: Annotated[int, Field(ge=1, le=100)] = 20, *, allowed_root):
    """Count CSV/TSV records per key in first-seen order (max 10000 groups). Optional numeric value adds n/sum/mean/min/max. Skip blanks, reject other invalid numbers."""
    return await asyncio.to_thread(_aggregate, _table(allowed_root, path), group_by, value, limit)
