"""Readers for tracking-software exports.

The parsing rules are carried over unchanged from the original Pathfinder (appTrial.py),
so results stay identical. Fixes over the original are marked "FIX".
"""
from __future__ import annotations

import csv
import fnmatch
import io
import math
import os
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Optional

import pandas as pd

from .models import Datapoint, Experiment, Trial

SOFTWARE_LABELS = {
    "ethovision": "EthoVision",
    "anymaze": "ANY-maze",
    "watermaze": "WaterMaze",
    "eztrack": "ezTrack",
    "custom": "Custom columns",
}


class ReadError(Exception):
    """A file could not be read in the chosen format."""


@dataclass
class CustomColumns:
    """Where to find X, Y and time in a file with an unknown layout (0-based)."""
    x_col: int
    y_col: int
    t_col: int
    start_row: int


def _visible(name: str) -> bool:
    # FIX: skip macOS resource forks ("._x.csv") and Excel lock files ("~$x.xlsx")
    return not (name.startswith(".") or name.startswith("~$"))


def _walk(directory: str | os.PathLike, keep: Callable[[str, str], bool]) -> list[str]:
    out = []
    for root, _dirs, files in os.walk(directory):
        for basename in sorted(files):
            full = os.path.join(root, basename)
            if _visible(basename) and keep(basename, full):
                out.append(full)
    return out


def find_files(directory: str | os.PathLike, pattern: str) -> list[str]:
    return _walk(directory, lambda basename, _full: fnmatch.fnmatch(basename, pattern))


def files_for(software: str, path: str | os.PathLike, custom_ext: str = ".csv") -> list[str]:
    """List the data files a file-or-folder path refers to."""
    path = str(path)
    if os.path.isfile(path):
        return [path]
    if software == "ethovision":
        # FIX: the original only read .xlsx. Also take text exports (.csv/.txt) that start with
        # EthoVision's "Number of header lines" row (so stray results files are left alone), unless
        # the same export is also there as .xlsx (then the trial would be counted twice).
        xlsx = find_files(path, "*.xlsx")
        stems = {os.path.splitext(f)[0].lower() for f in xlsx}

        def keep(basename, full):
            if fnmatch.fnmatch(basename, "*.xlsx"):
                return True
            return (basename.lower().endswith(ETHOVISION_TEXT_EXTS) and looks_like_ethovision_text(full)
                    and os.path.splitext(full)[0].lower() not in stems)
        return _walk(path, keep)
    elif software == "custom":
        pattern = "*" + custom_ext  # FIX: original only looked for .csv
    else:
        pattern = "*.csv"
    return find_files(path, pattern)


def _sniff(filename: str):
    with open(filename, newline="") as f:
        return csv.Sniffer().sniff(f.readline())


def _hms_to_seconds(t: str) -> float:
    parts = t.split(":")
    if len(parts) == 3:
        return float(parts[2]) + float(parts[1]) * 60 + float(parts[0]) * 3600
    if len(parts) == 2:
        return float(parts[1]) + float(parts[0]) * 60
    return float(t)


# ---------------------------------------------------------------- EthoVision
ETHOVISION_TEXT_EXTS = (".csv", ".txt")

# Column names, in order of preference. The original read time/X/Y from fixed positions 1/2/3,
# which in a standard export are "Recording time", "X center" and "Y center", so those come first.
_ETHO_TIME = ("recording time", "trial time", "time")
_ETHO_X = ("x center", "x centre")
_ETHO_Y = ("y center", "y centre")

# Labs record the animal in their own "user-defined independent variable", so it can have several names.
# EthoVision's own "Subject name"/"Subject ID" are the arena's subject slot ("Subject 1", 0), not the animal.
_ETHO_ANIMAL_ALIASES = ("MOUSE ID", "MOUSE", "RAT ID", "RAT", "ANIMAL", "ANIMAL NUMBER", "ANIMAL NAME")
_ETHO_DAY = ("DAY",)
_ETHO_TRIAL_ALIASES = ("TRIAL PER DAY", "TRIAL OF DAY", "TRIAL NUMBER")
_ETHO_START = ("START POSITION", "START LOCATION", "START", "RELEASE POSITION")


def _decode_text(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    head = raw[:200]
    if len(head) > 8 and head[1::2].count(0) > len(head) // 4:  # UTF-16 without a byte-order mark
        return raw.decode("utf-16-le", errors="replace")
    if len(head) > 8 and head[0::2].count(0) > len(head) // 4:
        return raw.decode("utf-16-be", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


_DECIMAL_COMMA = re.compile(r"^\s*[-+]?\d+,\d+\s*$")


def _read_text_rows(filename: str) -> list[list[str]]:
    """Rows of an EthoVision text export (.csv/.txt; comma, semicolon or tab; UTF-8 or UTF-16)."""
    text = _decode_text(Path(filename).read_bytes())
    first = text.split("\n", 1)[0]
    if not first.strip():
        return []
    try:
        dialect = csv.Sniffer().sniff(first, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    # blank rows stay: "Number of header lines" counts them
    rows = list(csv.reader(io.StringIO(text, newline=""), dialect))
    while rows and not any(c.strip() for c in rows[-1]):
        rows.pop()
    if dialect.delimiter != ",":  # European exports write decimals with a comma: "54,69"
        rows = [[c.replace(",", ".") if _DECIMAL_COMMA.match(c) else c for c in r] for r in rows]
    return rows


def _ethovision_rows(filename: str) -> list[list]:
    if filename.lower().endswith(ETHOVISION_TEXT_EXTS):
        try:
            return _read_text_rows(filename)
        except OSError as e:
            raise ReadError(f"Could not open {Path(filename).name}: {e}") from e
    try:
        return pd.read_excel(filename, header=None).values.tolist()
    except Exception as e:  # noqa: BLE001
        raise ReadError(f"Could not open Excel file {Path(filename).name}: {e}") from e


def _cell(row: list, i: int):
    return row[i] if i < len(row) else None


def _label(v) -> str:
    """Normalised metadata/column label: 'Mouse ID:' -> 'MOUSE ID'."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    return str(v).strip().rstrip(":").strip().upper()


def _plain(v):
    """Metadata value as written: a number cell 4993.0 -> 4993, ' 0123 ' -> '0123' (text stays text)."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str):
        return v.strip()
    return v


def _is_number(v) -> bool:
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False


def _find_column(names: list[str], wanted: tuple[str, ...]) -> Optional[int]:
    for w in wanted:
        if w in names:
            return names.index(w)
    return None


def looks_like_ethovision_text(filename: str) -> bool:
    try:
        with open(filename, "rb") as f:
            head = f.read(400)
    except OSError:
        return False
    return "number of header lines" in _decode_text(head).lower()


def read_ethovision(filename: str) -> list[Trial]:
    rows = _ethovision_rows(filename)
    name = Path(filename).name
    if not rows:
        raise ReadError(f"{name} is empty.")

    # "Number of header lines" is normally the first row; its value says where the data starts.
    labelled = _label(_cell(rows[0], 0)).startswith("NUMBER OF HEADER LINES")
    try:
        count = int(float(_cell(rows[0], 1)))  # the original read this cell whatever its label said
    except (TypeError, ValueError):
        count = None

    # FIX: the original took time/X/Y from fixed columns 1/2/3, which silently reads the wrong data
    # when an export has other variables selected or in another order. Find them by name instead.
    name_row = None
    for r in range(min(len(rows), (count if count and count > 0 else 300))):
        labels = [_label(c).lower() for c in rows[r]]
        if _find_column(labels, _ETHO_X) is not None and _find_column(labels, _ETHO_Y) is not None:
            name_row = r
            break
    header_lines = None
    if count is not None and count > 0:
        # an unlabelled count (e.g. a translated label) is trusted when the column names sit right
        # above the data, as EthoVision writes them, or when there are no names to go by
        if labelled or name_row is None or count - name_row in (1, 2):
            header_lines = count
    if header_lines is None and name_row is None:
        raise ReadError(f"{name} does not look like an EthoVision export "
                        "(no 'Number of header lines' row and no 'X center' / 'Y center' columns).")

    if name_row is not None:
        labels = [_label(c).lower() for c in rows[name_row]]
        t_col, x_col, y_col = (_find_column(labels, _ETHO_TIME), _find_column(labels, _ETHO_X),
                               _find_column(labels, _ETHO_Y))
        if t_col is None:
            raise ReadError(f"{name} has no time column ('Recording time' or 'Trial time'). "
                            "Include it when exporting from EthoVision.")
    else:  # very old exports without column names: the original fixed positions
        t_col, x_col, y_col = 1, 2, 3

    if header_lines is not None:
        data_start = header_lines
    else:
        data_start = name_row + 1
        # skip the units row ("s", "s", "cm", "cm") that follows the column names
        if data_start < len(rows) and not any(_is_number(_cell(rows[data_start], c)) for c in (t_col, x_col, y_col)):
            data_start += 1

    trial = Trial(source=filename)
    # the original read labels from rows 1 .. header lines; without that row, everything above the names
    meta_rows = range(1, min(header_lines, len(rows))) if header_lines is not None else range(0, name_row)
    extra: dict[str, object] = {}
    for row in meta_rows:
        key_raw = _cell(rows[row], 0)
        value = _cell(rows[row], 1)
        key = str(key_raw).upper()
        # the original matched these three labels exactly; kept as-is so results don't change
        if key == "TRIAL NAME":
            trial.name = value
        elif key == "ANIMAL ID":
            trial.animal = value
        elif key == "TRIAL":
            trial.trial = value
        if value is None or (isinstance(value, float) and math.isnan(value)) or str(value).strip() == "":
            continue
        k = _label(key_raw)
        for group in (_ETHO_ANIMAL_ALIASES, _ETHO_DAY, _ETHO_TRIAL_ALIASES, _ETHO_START):
            if k in group:
                # the first name in each group wins when an export has several of them
                prev = extra.get(group[0])
                if prev is None or group.index(k) < prev[0]:
                    extra[group[0]] = (group.index(k), value)
    # FIX: labs often keep the animal in a user-defined variable ("Mouse ID") and the day in "Day".
    # The original ignored them, so every trial counted as the same animal. Strategies don't change;
    # trial numbers then count per animal, and Day / Start position columns appear in the results.
    if trial.animal is None and _ETHO_ANIMAL_ALIASES[0] in extra:
        trial.animal = _plain(extra[_ETHO_ANIMAL_ALIASES[0]][1])
    if trial.trial is None and _ETHO_TRIAL_ALIASES[0] in extra:
        trial.trial = _plain(extra[_ETHO_TRIAL_ALIASES[0]][1])
    if _ETHO_DAY[0] in extra:
        try:
            trial.day = int(float(extra[_ETHO_DAY[0]][1]))
        except (TypeError, ValueError):
            trial.day = None
    if _ETHO_START[0] in extra:
        trial.start_position = str(_plain(extra[_ETHO_START[0]][1]))

    for row in range(data_start, len(rows)):
        r = rows[row]
        if isinstance(r, list) and r and all(isinstance(c, str) and not c.strip() for c in r):
            continue  # blank line in a text export
        time, x, y = _cell(r, t_col), _cell(r, x_col), _cell(r, y_col)
        if time == "NaN" or x == "NaN" or y == "NaN":
            trial.corrupted = True
            continue
        try:
            trial.append(Datapoint(float(time), float(x), float(y)))
        except (TypeError, ValueError):
            trial.corrupted = True
    return [trial]


def read_anymaze(filename: str) -> list[Trial]:
    dialect = _sniff(filename)
    columns = defaultdict(list)
    with open(filename) as f:
        reader = csv.reader(f, dialect)
        next(reader)
        for row in reader:
            for i, v in enumerate(row):
                columns[i].append(v)
    trial = Trial(name=os.path.basename(filename), source=filename)
    # NOTE: like the original, the first row after the header is skipped.
    for time, x, y in zip(columns[0][1:], columns[1][1:], columns[2][1:]):
        try:
            trial.append(Datapoint(_hms_to_seconds_strict(time), float(x), float(y)))
        except Exception:  # noqa: BLE001
            trial.corrupted = True
    return [trial]


def _hms_to_seconds_strict(t: str) -> float:
    h, m, s = t.split(":")[0], t.split(":")[1], t.split(":")[2]
    return float(s) + float(m) * 60 + float(h) * 3600


def read_watermaze(filename: str) -> list[Trial]:
    dialect = _sniff(filename)
    columns = defaultdict(list)
    ncols = 0
    with open(filename) as f:
        for row in csv.reader(f, dialect):
            for i, v in enumerate(row):
                columns[i].append(v)
                ncols = i
    trials = []
    for i in range(0, int(round(ncols / 3))):
        c1, c2, c3 = columns[i * 3], columns[1 + i * 3], columns[2 + i * 3]
        trial = Trial(animal=c1[0], source=filename)
        try:
            trial.date = datetime.strptime(c2[0] + " " + c3[0], "%m/%d/%Y %H:%M %p")
        except Exception:  # noqa: BLE001
            trial.date = None
        for x, y, t in zip(c1[2:], c2[2:], c3[2:]):
            if t == "" and x == "" and y == "":
                break
            if t == "NaN" or x == "NaN" or y == "NaN":
                trial.corrupted = True
                continue
            try:
                trial.append(Datapoint(float(t), float(x), float(y)))
            except ValueError:
                trial.corrupted = True
        if len(trial) > 0:
            trials.append(trial)
    return trials


def read_eztrack(filename: str) -> list[Trial]:
    dialect = _sniff(filename)
    with open(filename) as f:
        rows = list(csv.reader(f, dialect))
    cols = {name: i for i, name in enumerate(rows[0])}
    try:
        fps_c, frame_c, x_c, y_c = cols["FPS"], cols["Frame"], cols["X"], cols["Y"]
    except KeyError as e:
        raise ReadError(f"{Path(filename).name} is missing the ezTrack column {e}.") from e
    trial = Trial(name=os.path.basename(filename), source=filename)
    for row in rows[1:]:
        try:
            t = float(row[frame_c]) / float(row[fps_c])
            trial.append(Datapoint(t, float(row[x_c]), float(row[y_c])))
        except Exception:  # noqa: BLE001
            trial.corrupted = True
    return [trial]


def read_table(filename: str) -> pd.DataFrame:
    """Whole file as a header-less table (used by the custom reader and its preview)."""
    if filename.lower().endswith((".xlsx", ".xls")):
        return pd.read_excel(filename, header=None)
    return pd.read_csv(filename, sep=";|,", header=None, engine="python")


def read_custom(filename: str, cols: CustomColumns) -> list[Trial]:
    table = read_table(filename)
    trial = Trial(name=os.path.basename(filename), source=filename)
    for _, row in table.iloc[cols.start_row:].iterrows():
        try:
            x = float(row[cols.x_col])
            y = float(row[cols.y_col])
            t = row[cols.t_col]
            time = _hms_to_seconds(t) if isinstance(t, str) else float(t)
            if not math.isnan(x) and not math.isnan(y):
                trial.append(Datapoint(time, x, y))
        except Exception:  # noqa: BLE001
            trial.corrupted = True
    return [trial]


FLAGS = {  # has_animal_names, has_date_info, has_trial_names
    "ethovision": (True, False, True),
    "anymaze": (False, False, True),
    "watermaze": (True, True, False),
    "eztrack": (False, False, True),
    "custom": (False, False, False),
}


def load_experiment(software: str, path: str | os.PathLike,
                    custom: Optional[CustomColumns] = None,
                    progress: Optional[Callable[[int, int], None]] = None) -> Experiment:
    """Read a file, or every matching file in a folder, into an Experiment."""
    if software not in FLAGS:
        raise ReadError(f"Unknown tracking software '{software}'.")
    if software == "custom" and custom is None:
        raise ReadError("Choose the X, Y and time columns first.")
    ext = os.path.splitext(str(path))[1] or ".csv"
    if software == "custom" and os.path.isdir(path):
        ext = custom_ext_in(path)
    filenames = files_for(software, path, ext)
    if not filenames:
        raise ReadError("No data files were found in this folder.")
    exp = Experiment(name=str(path), software=software)
    exp.has_animal_names, exp.has_date_info, exp.has_trial_names = FLAGS[software]
    for n, fn in enumerate(filenames):
        if progress:
            progress(n, len(filenames))
        try:
            if software == "ethovision":
                trials = read_ethovision(fn)
            elif software == "anymaze":
                trials = read_anymaze(fn)
            elif software == "watermaze":
                trials = read_watermaze(fn)
            elif software == "eztrack":
                trials = read_eztrack(fn)
            else:
                trials = read_custom(fn, custom)
        except ReadError:
            raise
        except Exception as e:  # noqa: BLE001
            raise ReadError(f"Could not read {Path(fn).name} as {SOFTWARE_LABELS[software]} data: {e}") from e
        exp.trials.extend(trials)
    if exp.has_date_info:
        exp.trials.sort(key=lambda t: (t.date is None, t.date or datetime.min))
    if not any(len(t) for t in exp.trials):
        raise ReadError(f"No X/Y positions were found. Is this really {SOFTWARE_LABELS[software]} data?")
    return exp


def custom_ext_in(directory) -> str:
    for ext in (".csv", ".xlsx"):
        if find_files(directory, "*" + ext):
            return ext
    return ".csv"


# ---------------------------------------------------------------- detection
def _first_file(path: str) -> Optional[str]:
    if os.path.isfile(path):
        return path
    for pat in ("*.xlsx", "*.csv"):
        found = find_files(path, pat)
        if found:
            return found[0]
    # .txt only when it is an EthoVision text export (not a README or notes)
    found = [f for f in find_files(path, "*.txt") if looks_like_ethovision_text(f)]
    return found[0] if found else None


def detect_software(path: str | os.PathLike) -> Optional[str]:
    """Guess which program exported this file/folder. Returns a key of SOFTWARE_LABELS or None.

    FIX: the original detectSoftwareType() crashed (undefined names) and its if/else chain
    overwrote ANY-maze and WaterMaze matches with "custom".
    """
    fn = _first_file(str(path))
    if fn is None:
        return None
    ext = os.path.splitext(fn)[1].lower()
    try:
        if ext in (".xlsx", ".xls"):
            sheet = pd.read_excel(fn, header=None, nrows=300)
            if str(sheet.iloc[0, 0]).strip().lower().startswith("number of header lines"):
                return "ethovision"
            # FIX: EthoVision sheets whose first row was edited still have the "X center"/"Y center" names
            for row in sheet.values.tolist():
                labels = [_label(c).lower() for c in row]
                if "x center" in labels and "y center" in labels and _find_column(labels, _ETHO_TIME) is not None:
                    return "ethovision"
            return "custom"
        if looks_like_ethovision_text(fn):  # FIX: EthoVision text exports
            return "ethovision"
        with open(fn, newline="", errors="replace") as f:
            head = f.read(4096)
        dialect = csv.Sniffer().sniff(head.splitlines()[0] if head else ",", delimiters=";,\t")
        rows = list(csv.reader(head.splitlines()[:2], dialect))
        first = [c.strip() for c in rows[0]] if rows else []
        second = [c.strip() for c in rows[1]] if len(rows) > 1 else []
        if {"Time", "Centre posn X", "Centre posn Y"}.issubset(first):
            return "anymaze"
        if {"FPS", "Frame", "X", "Y"}.issubset(first):
            return "eztrack"
        if {"x", "y", "t"}.issubset(second):
            return "watermaze"
        return "custom"
    except Exception:  # noqa: BLE001
        return None


def iter_points(trials: Iterable[Trial]):
    for t in trials:
        yield from t
