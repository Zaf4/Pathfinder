"""Additions over the original program: EthoVision layouts/metadata, entropy, pool-scaled distance limits.

None of these may change the published results with default settings; tests/test_golden.py and
tests/test_real_data.py check that.
"""
import csv
import math
from pathlib import Path

import pytest

from pathfinder.core.analysis import analyze, resolve_geometry, result_rows
from pathfinder.core.entropy import entropy
from pathfinder.core.heatmap import day_numbers, paths_figure
from pathfinder.core.params import DISTANCE_FIELDS, MazeSetup, StrategyParams
from pathfinder.core.readers import detect_software, files_for, load_experiment, read_ethovision

FIX = Path(__file__).parent / "fixtures"
REAL = FIX / "real_overall2019" / "acquisition"

# A short swim: (time, x, y)
SWIM = [(i * 0.5, 50 - i * 2.0, -30 + i * 1.5) for i in range(40)]


def _meta(mouse, day, trial, start, header_lines):
    """Metadata rows like EthoVision XT 17 with user-defined variables (Mouse ID, Day, ...)."""
    rows = [["Number of header lines:", str(header_lines)],
            ["Experiment", "MWM_Batch1_Acq"],
            ["Trial name", f"Trial     {trial + 2}"],
            ["Trial ID", "2"],
            ["Arena name", "Arena 1"],
            ["Subject name", "Subject 1"],
            ["Subject ID", "0"],
            ["User-defined Independent Variable", ""],
            ["Mouse ID", str(mouse)],
            ["Start position", start],
            ["Trial per day", str(trial)],
            ["Day", str(day)]]
    return rows


def write_xlsx(path, mouse=4993, day=1, trial=1, start="E", columns=None, units=True, header_row=True):
    import openpyxl
    columns = columns or ["Trial time", "Recording time", "X center", "Y center", "Area", "Velocity"]
    extra = 2 if units else 1
    meta = _meta(mouse, day, trial, start, 0)
    header_lines = len(meta) + 1 + extra  # + empty row + names (+ units)
    meta[0][1] = header_lines
    wb = openpyxl.Workbook()
    ws = wb.active
    if not header_row:
        meta = meta[1:]
    for r in meta:
        ws.append(r)
    ws.append([])
    ws.append(columns)
    if units:
        ws.append(["s" if "time" in c.lower() else "cm" for c in columns])
    for t, x, y in SWIM:
        vals = {"trial time": t + 12.84, "recording time": t, "x center": x, "y center": y, "area": 15.0,
                "velocity": 10.0, "x nose": x + 1, "y nose": y + 1}
        ws.append([vals.get(c.lower(), 0) for c in columns])
    ws.append(["-", "-", "-", "-", "-", "-"][:len(columns)])  # a missed sample, as EthoVision writes it
    wb.save(path)


def write_text(path, delimiter=";", encoding="utf-8", mouse=12, day=2, trial=3):
    meta = _meta(mouse, day, trial, "N", 0)
    meta[0][1] = str(len(meta) + 3)
    columns = ["Trial time", "Recording time", "X center", "Y center"]
    lines = meta + [[""], columns, ["s", "s", "cm", "cm"]]
    lines += [[f"{t + 5}", f"{t}", f"{x}", f"{y}"] for t, x, y in SWIM]
    with open(path, "w", newline="", encoding=encoding) as f:
        w = csv.writer(f, delimiter=delimiter, quoting=csv.QUOTE_ALL)
        for r in lines:
            w.writerow(r)


# ---------------------------------------------------------------- EthoVision
def test_user_defined_metadata(tmp_path):
    f = tmp_path / "Raw data-MWM-Trial     3 - 4993.xlsx"
    write_xlsx(f)
    assert detect_software(str(f)) == "ethovision"
    [t] = read_ethovision(str(f))
    assert t.animal == "4993"          # from "Mouse ID" (not EthoVision's "Subject ID" 0), text as written
    assert t.day == 1 and t.trial == "1" and t.start_position == "E"
    assert t.name == "Trial     3"
    assert len(t) == len(SWIM) and t.corrupted  # the "-" row is skipped
    assert t.points[0].time == 0 and t.points[0].x == SWIM[0][1]  # Recording time, X/Y center


def test_columns_found_by_name_in_any_order(tmp_path):
    f = tmp_path / "a.xlsx"
    # no Recording time, and X/Y center are not in columns 2/3
    write_xlsx(f, columns=["X nose", "Y nose", "Trial time", "Area", "X center", "Y center"])
    [t] = read_ethovision(str(f))
    assert [(p.x, p.y) for p in t.points] == [(x, y) for _, x, y in SWIM]
    assert t.points[0].time == pytest.approx(12.84)


def test_missing_time_column_is_a_clear_error(tmp_path):
    from pathfinder.core.readers import ReadError
    f = tmp_path / "a.xlsx"
    write_xlsx(f, columns=["X center", "Y center", "Area"])
    with pytest.raises(ReadError, match="time column"):
        read_ethovision(str(f))


def test_no_header_lines_row(tmp_path):
    f = tmp_path / "a.xlsx"
    write_xlsx(f, header_row=False)
    assert detect_software(str(f)) == "ethovision"
    [t] = read_ethovision(str(f))
    assert len(t) == len(SWIM)  # the units row was skipped, not read as data
    assert t.animal == "4993" and t.day == 1


@pytest.mark.parametrize("delimiter,encoding,ext", [(";", "utf-8", ".txt"), (",", "utf-8-sig", ".csv"),
                                                    ("\t", "utf-16", ".txt")])
def test_text_exports(tmp_path, delimiter, encoding, ext):
    f = tmp_path / f"trial{ext}"
    write_text(f, delimiter, encoding)
    assert detect_software(str(tmp_path)) == "ethovision"
    [t] = read_ethovision(str(f))
    assert t.animal == "12" and t.day == 2 and t.trial == "3" and t.start_position == "N"
    assert [(p.time, p.x, p.y) for p in t.points] == [(tt, x, y) for tt, x, y in SWIM]


def test_folder_takes_ethovision_files_only(tmp_path):
    write_xlsx(tmp_path / "t1.xlsx")
    write_text(tmp_path / "t2.txt")
    (tmp_path / "strategies.csv").write_text("Trial,Strategy\n1,Direct Path\n")  # an old results file
    (tmp_path / "notes.txt").write_text("pool was cold today")
    names = sorted(Path(p).name for p in files_for("ethovision", str(tmp_path)))
    assert names == ["t1.xlsx", "t2.txt"]


def test_days_and_trials_per_mouse_in_results(tmp_path):
    for mouse in (4993, 4994):
        for day in (1, 2):
            for trial in (1, 2):
                n = (day - 1) * 2 + trial
                write_xlsx(tmp_path / f"Trial {mouse}-{n:03d}.xlsx", mouse=mouse, day=day, trial=trial,
                           start="NESW"[n % 4])
    exp = load_experiment("ethovision", str(tmp_path))
    assert exp.has_day_info and exp.animals == ["4993", "4994"]
    assert day_numbers(exp) == [1, 1, 2, 2] * 2
    setup = MazeSetup(goal_x=0, goal_y=0, maze_diameter=150)
    res = analyze(exp, resolve_geometry(exp, setup), setup, StrategyParams())
    assert [r.trial_number for r in res] == [1, 2, 3, 4] * 2  # counted per mouse, not across the folder
    assert [r.day for r in res] == [1, 1, 2, 2] * 2
    headers, rows = result_rows(exp, res)
    assert headers[:5] == ["Day", "Trial", "Name", "Animal", "Start position"]
    assert rows[2][:5][0] == 2 and rows[2][3] == "4993" and rows[2][4] == "W"


def test_standard_exports_keep_the_original_columns():
    exp = load_experiment("ethovision", str(REAL))
    assert not exp.has_day_info and not exp.has_start_positions
    headers, _ = result_rows(exp, [])
    assert headers[:3] == ["Trial", "Name", "Animal"]


# ---------------------------------------------------------------- entropy
def test_entropy_known_value():
    # four points at distance 1 around the goal: mean d^2 = 1, covariance = 0.5*I, det = 0.25
    assert entropy([1, -1, 0, 0], [0, 0, 1, -1], 0, 0) == pytest.approx(0.5 * math.log(0.25))


def test_entropy_matches_entropy_m_formula():
    xs = [3.0, 7.5, -2.0, 4.0, 10.0, 1.0]
    ys = [1.0, -4.0, 6.0, 2.5, 0.0, -1.0]
    gx, gy = 2.0, 1.0
    n = len(xs)
    dx = [x - gx for x in xs]
    dy = [y - gy for y in ys]
    mx, my = sum(dx) / n, sum(dy) / n
    vxx = sum(a * a for a in dx) / n - mx * mx
    vyy = sum(b * b for b in dy) / n - my * my
    vxy = sum(a * b for a, b in zip(dx, dy)) / n - mx * my
    mdist2 = sum(a * a + b * b for a, b in zip(dx, dy)) / n
    want = math.log(mdist2) + 0.5 * math.log(vxx * vyy - vxy * vxy)
    assert entropy(xs, ys, gx, gy) == pytest.approx(want)


def test_entropy_edge_cases():
    assert math.isnan(entropy([], [], 0, 0))
    # a swim that never moves: the covariance is zero, floored at 1e-10 like Entropy.m
    assert entropy([5, 5, 5], [0, 0, 0], 0, 0) == pytest.approx(math.log(25) + 0.5 * math.log(1e-10))


def test_entropy_is_off_by_default_and_written_when_on():
    exp = load_experiment("ethovision", str(REAL))
    setup = MazeSetup(goal_x=-30, goal_y=30, maze_diameter=150)
    geom = resolve_geometry(exp, setup)
    headers, rows = result_rows(exp, analyze(exp, geom, setup, StrategyParams()))
    col = headers.index("Entropy")
    assert {r[col] for r in rows} == {0}
    setup.calculate_entropy = True
    res = analyze(exp, geom, setup, StrategyParams())
    _, rows2 = result_rows(exp, res)
    assert all(isinstance(r[col], float) and 0 < r[col] < 30 for r in rows2)
    # it is an extra measure only: strategies don't change
    assert [r[headers.index("Strategy")] for r in rows] == [r[headers.index("Strategy")] for r in rows2]


# ---------------------------------------------------------------- pool-scaled distance limits
def test_scaling_is_off_by_default():
    p = StrategyParams()
    assert not p.scaleDistancesToPool and p.for_pool(300) is p


def test_scaling_multiplies_distance_limits():
    p = StrategyParams(scaleDistancesToPool=True, referencePoolDiameter=150)
    q = p.for_pool(75)
    for name in DISTANCE_FIELDS:
        assert getattr(q, name) == pytest.approx(getattr(p, name) / 2)
    assert q.ipeMaxVal == p.ipeMaxVal and q.distanceToSwimMaxVal == p.distanceToSwimMaxVal
    assert p.for_pool(150) == p


def test_scaling_with_reference_equal_to_pool_changes_nothing():
    exp = load_experiment("ethovision", str(REAL))
    setup = MazeSetup(goal_x=-30, goal_y=30, maze_diameter=150)
    geom = resolve_geometry(exp, setup)
    a = [r.strategy for r in analyze(exp, geom, setup, StrategyParams())]
    b = [r.strategy for r in analyze(exp, geom, setup, StrategyParams(scaleDistancesToPool=True,
                                                                       referencePoolDiameter=150))]
    assert a == b


def test_scaling_changes_results_when_pool_differs_from_reference():
    # limits set for a much bigger (or smaller) pool than this one shrink (or grow), so strategies change
    import json
    truth = json.loads((REAL.parent / "truth.json").read_text())
    g = truth["goals"]["acquisition"]
    exp = load_experiment("ethovision", str(REAL))
    setup = MazeSetup(goal_x=g["x"], goal_y=g["y"], goal_diameter=g["diameter"],
                      maze_diameter=truth["pool_diameter_cm"], centre_x=0, centre_y=0)
    geom = resolve_geometry(exp, setup)
    fixed = [r.strategy for r in analyze(exp, geom, setup, StrategyParams())]
    for ref in (setup.maze_diameter * 4, setup.maze_diameter / 4):
        scaled = analyze(exp, geom, setup, StrategyParams(scaleDistancesToPool=True, referencePoolDiameter=ref))
        assert fixed != [r.strategy for r in scaled], ref


# ---------------------------------------------------------------- swim-path figure
def test_paths_figure():
    fig = paths_figure([([0, 1, 2], [0, 1, 0], "#2E7D32", "Direct Path")], title="t", centre=(0, 0),
                       diameter=150, goal=(1, 1), goal_diameter=10)
    assert len(fig.axes[0].lines) == 3  # path + start + end
    fig = paths_figure([([0, 1], [0, 1], "#2E7D32", "Direct Path"), ([1, 2], [1, 0], "#2E7D32", "Direct Path")])
    assert len(fig.axes[0].lines) == 2


# ---------------------------------------------------------------- review regressions
def test_decimal_comma_text_export(tmp_path):
    f = tmp_path / "t.txt"
    write_text(f, ";")
    text = f.read_text()
    f.write_text(text.replace(".", ","))  # "54.5" -> "54,5" (no other dots in this file)
    [t] = read_ethovision(str(f))
    assert [(p.time, p.x, p.y) for p in t.points] == [(tt, x, y) for tt, x, y in SWIM]


def test_bomless_utf16_text_export(tmp_path):
    f = tmp_path / "t.txt"
    write_text(f, "\t", "utf-16-le")
    assert detect_software(str(tmp_path)) == "ethovision"
    [t] = read_ethovision(str(f))
    assert len(t) == len(SWIM) and t.animal == "12"


def test_text_ids_keep_leading_zeros(tmp_path):
    f = tmp_path / "t.csv"
    write_text(f, ",", mouse="0123")
    [t] = read_ethovision(str(f))
    assert t.animal == "0123"


def test_xlsx_and_text_copy_of_same_trial_count_once(tmp_path):
    write_xlsx(tmp_path / "t1.xlsx")
    write_text(tmp_path / "t1.txt")
    (tmp_path / "summary.xls").write_bytes(b"not read")
    assert [Path(p).name for p in files_for("ethovision", str(tmp_path))] == ["t1.xlsx"]


def test_metadata_scanned_up_to_header_lines_like_the_original(tmp_path):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in [["Number of header lines:", 4], ["Trial time", "Recording time", "X center", "Y center"],
              ["Animal ID", "m1"], ["Trial", 2]]:
        ws.append(r)
    for t, x, y in SWIM:
        ws.append([t, t, x, y])
    wb.save(tmp_path / "a.xlsx")
    [t] = read_ethovision(str(tmp_path / "a.xlsx"))
    assert t.animal == "m1" and t.trial == 2 and len(t) == len(SWIM)


def test_unlabelled_header_count_is_used(tmp_path):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in [["Anzahl der Kopfzeilen:", 4], ["Animal ID", "m1"], ["Trial time", "Recording time", "X center",
                                                                     "Y center"], ["s", "s", "cm", "cm"]]:
        ws.append(r)
    for t, x, y in SWIM:
        ws.append([t, t, x, y])
    wb.save(tmp_path / "a.xlsx")
    [t] = read_ethovision(str(tmp_path / "a.xlsx"))
    assert t.animal == "m1" and len(t) == len(SWIM) and not t.corrupted


def test_custom_sheet_with_x_y_center_but_no_time_is_not_ethovision(tmp_path):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["X center", "Y center", "frame"])
    ws.append([1, 2, 3])
    wb.save(tmp_path / "a.xlsx")
    assert detect_software(str(tmp_path / "a.xlsx")) == "custom"


def test_entropy_skips_missing_positions():
    from pathfinder.core.entropy import trial_entropy
    from pathfinder.core.models import Datapoint, Trial
    t = Trial(points=[Datapoint(0, 1, 0), Datapoint(1, float("nan"), 0), Datapoint(2, -1, 0),
                      Datapoint(3, 0, 1), Datapoint(4, 0, -1)])
    assert trial_entropy(t, 0, 0) == pytest.approx(0.5 * math.log(0.25))


def test_day_zero_counts_as_a_day(tmp_path):
    for n, day in enumerate((0, 0, 1)):
        write_xlsx(tmp_path / f"t{n}.xlsx", day=day, trial=n + 1)
    exp = load_experiment("ethovision", str(tmp_path))
    assert day_numbers(exp) == [0, 0, 1]
    setup = MazeSetup(goal_x=0, goal_y=0, maze_diameter=150)
    res = analyze(exp, resolve_geometry(exp, setup), setup, StrategyParams())
    assert [r.day for r in res] == [0, 0, 1]
