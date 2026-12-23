#!/usr/bin/env python3
"""Offline, reviewable historical equity/flow backfill. NEVER accesses Google Sheets.

Commands (all JSON files; stdout is the result):
  plan --request verified.json --snapshot before.json --manifest prior.json
  check-before --plan plan.json --snapshot freshly-read.json
  verify-after --plan plan.json --snapshot readback.json

The initial manifest must be an explicit empty object. Only verify-after emits the
next manifest: save it after a separately authorized write and successful readback.
No apply command exists. Plans are not authorization, nor atomic compare-and-swap:
any external writer must check-before immediately before writing, prevent concurrent
edits, then verify-after. Never blindly replay a partially applied plan.

Snapshot schema: {spreadsheet_id, tab, cells: {A1: userEnteredValue, ...}}.
Use null for explicitly read blanks, numbers for numeric literals, strings beginning
'=' for formulas. Read userEnteredValue (NOT displayed/effective formula results).
Include row-2 account/AL headers, A dates (ISO strings or Google numeric serials),
all target cells, the preceding date row and explicitly blank/zero account cells
before initial inclusion, and all other cells whose preservation is to be checked. Verification
covers exactly this supplied cell set; it does not claim whole-sheet protection or
validate formula recalculation. A separate reader must check effective formula errors.

Request schema is exercised in tests/test_historical_sheet_backfill.py. Each daily
snapshot requires verified=true, source, date, exact at=11:30 Europe/Moscow, and
complete equity keyed by account. No interpolation or nearest-point matching.
Flows require unique id, account, signed amount, timestamp, verified=true, source;
flow_coverage attests a complete ledger per account across the snapshot interval.
Use decimal strings for money (at most cents); no implicit rounding. All accounts
share the first inclusion date. Its total equity is a baseline contribution, NOT
profit; transfers at/before that cutoff are already included and are not added again.
Later flows are assigned to (previous cutoff, current cutoff], not calendar days.

existing_flow_allocations MUST explicitly give every date's amount for these accounts
ALREADY represented in the original AL, including zero. This is verified operator
input, not inferred from a formula's total; unrelated flows must not be allocated.
If a calendar-dated transfer belongs to the next snapshot interval, allocate its
original AL date so it is removed there and added to the correct date. The tool
cannot discover double counting without this attribution. First-day contribution
is equity minus allocated existing deposits, avoiding double counting 14 Dec funding.
Formula AL cells retain their original expression as a parenthesized summand.
Prior manifests retain that original base and the explicitly owned contribution;
corrections rebuild from base rather than repeatedly adding a deposit.

Writes contain explicit Sheets userEnteredValue objects for updateCells with
fields='userEnteredValue', not values.update RAW (which would store formulas as text).
Only account cells and the flow column may appear; never write the entire after-image.
The original layout defaults to B:AF inputs / AL flows. After the new AG account
column insertion, explicitly set request layout to
{"last_account_column": "AG", "flow_column": "AM"}; header checks remain mandatory.
In this documentation and manifest key "al", AL means the declared flow column.
This historical tool intentionally rejects a live snapshot not taken at 11:30 MSK;
a separately reviewed live baseline must NOT be mislabeled as historical evidence.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

MSK = ZoneInfo("Europe/Moscow")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def money(value):
    require(isinstance(value, (str, int, float)) and not isinstance(value, bool),
            "money must be a decimal string or number")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("invalid money") from exc
    require(result.is_finite() and abs(result) < Decimal("1e12"), "nonfinite/unsafe money")
    require(result == result.quantize(Decimal("0.01")), "money requires exact cents")
    return result


def text(value):
    return format(value, "f").rstrip("0").rstrip(".") if "." in format(value, "f") else str(value)


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(parsed.tzinfo is not None, "timezone required")
    return parsed.astimezone(MSK)


def evidence(item):
    require(item.get("verified") is True and bool(item.get("source")),
            "verified evidence and source required")


def same(left, right):
    # Distinguish boolean, numeric strings and missing/null; allow numeric 1 vs 1.0.
    return json.dumps(left, sort_keys=True, ensure_ascii=False) == json.dumps(
        right, sort_keys=True, ensure_ascii=False)


def cell_equal(left, right):
    if type(left) in (int, float) and type(right) in (int, float):
        return (Decimal(str(left)).is_finite() and Decimal(str(right)).is_finite()
                and Decimal(str(left)) == Decimal(str(right)))
    return same(left, right)


def identity(document):
    require(bool(document.get("spreadsheet_id")) and bool(document.get("tab")),
            "explicit spreadsheet_id and tab required")
    return {key: document[key] for key in ("spreadsheet_id", "tab")}


def merged_al(base, contribution):
    if not contribution:
        return base
    if isinstance(base, str) and base.startswith("="):
        require(len(base) > 1, "empty AL formula")
        return f"=({base[1:]})+({text(contribution)})"
    require(base is None or type(base) in (int, float), "AL must be numeric, formula or blank")
    return float((money(base) if base is not None else Decimal(0)) + contribution)


def entered(value):
    if value is None:
        return {}
    if type(value) in (int, float):
        return {"numberValue": value}
    require(isinstance(value, str) and value.startswith("="), "unsupported write type")
    return {"formulaValue": value}


def build_plan(request, snapshot, manifest):
    """Return a deterministic dry-run plan; inputs are never mutated."""
    target = identity(request)
    require(identity(snapshot) == target, "snapshot target mismatch")
    cells = snapshot["cells"]
    require(isinstance(cells, dict), "cells must be an explicit map")
    require(all(re.fullmatch(r"[A-Z]+[1-9][0-9]*", cell) for cell in cells),
            "invalid A1 cell")
    accounts = request["accounts"]
    require(bool(accounts), "accounts required")
    columns = [account["column"] for account in accounts.values()]
    layout = request.get("layout", {"last_account_column": "AF", "flow_column": "AL"})
    require(layout in ({"last_account_column": "AF", "flow_column": "AL"},
                       {"last_account_column": "AG", "flow_column": "AM"}),
            "unsupported layout; explicit reviewed column layout required")
    flow_column = layout["flow_column"]
    allowed = {chr(i) for i in range(ord("B"), ord("Z") + 1)} | {
        "A" + chr(i) for i in range(ord("A"), ord(layout["last_account_column"][-1]) + 1)}
    require(len(set(columns)) == len(columns) and set(columns) <= allowed,
            "account columns must be distinct inputs within declared layout")
    for account in accounts.values():
        require(cells.get(account["column"] + "2") == account["header"], "account header mismatch")
    require(cells.get(flow_column + "2") == "ввод-вывод", "flow header mismatch")
    snapshots = request["snapshots"]
    require(bool(snapshots), "snapshots required")
    dates, times = [], []
    for item in snapshots:
        evidence(item)
        day = date.fromisoformat(item["date"])
        at = timestamp(item["at"])
        require(at == datetime.combine(day, time(11, 30), MSK), "exact 11:30 MSK required")
        require(not dates or day == dates[-1] + timedelta(days=1), "consecutive dates required")
        require(set(item["equity"]) == set(accounts), "complete account equity required")
        for value in item["equity"].values():
            money(value)
        dates.append(day)
        times.append(at)
    allocations = request["existing_flow_allocations"]
    require(set(allocations) == {day.isoformat() for day in dates}, "explicit allocations required")
    scope = {"accounts": accounts, "start": dates[0].isoformat(), "layout": layout}
    prior_al, prior_equity = {}, {}
    if manifest:
        require(identity(manifest) == target and manifest.get("scope") == scope
                and manifest.get("version") == 1, "manifest scope mismatch")
        prior_al, prior_equity = manifest["al"], manifest["equity"]
        for cell, entry in {**prior_al, **prior_equity}.items():
            require(cell in cells and cell_equal(cells[cell], entry["after"]),
                    f"manifest before-image mismatch: {cell}")
    for account in accounts:
        coverage = request["flow_coverage"].get(account)
        require(isinstance(coverage, dict), "complete flow coverage required")
        evidence(coverage)
        require(timestamp(coverage["from"]) <= times[0]
                and timestamp(coverage["to"]) >= times[-1], "incomplete flow coverage")
    flows, seen = [], set()
    for flow in request["flows"]:
        evidence(flow)
        key = (flow["account"], flow["id"])
        require(key[0] in accounts and bool(key[1]) and key not in seen,
                "unknown account or duplicate flow id")
        seen.add(key)
        when = timestamp(flow["at"])
        require(when <= times[-1], "flow after final cutoff would be unassigned")
        flows.append((when, money(flow["amount"])))
    after = copy.deepcopy(cells)
    next_al, next_equity, contributions = {}, {}, {}
    for index, (day, at, item) in enumerate(zip(dates, times, snapshots)):
        serial = (day - date(1899, 12, 30)).days
        rows = [int(cell[1:]) for cell, value in cells.items()
                if re.fullmatch(r"A[0-9]+", cell)
                and (value == day.isoformat() or (type(value) in (int, float) and value == serial))]
        require(len(rows) == 1 and rows[0] > 2, "date row missing or ambiguous")
        row = rows[0]
        previous_date = cells.get(f"A{row - 1}")
        require(previous_date == (day - timedelta(days=1)).isoformat()
                or (type(previous_date) in (int, float) and previous_date == serial - 1),
                "preceding row must be previous calendar day for dif")
        if index == 0:
            for config in accounts.values():
                previous_cell = f"{config['column']}{row - 1}"
                require(previous_cell in cells and (cells[previous_cell] is None
                        or cells[previous_cell] == ""
                        or (type(cells[previous_cell]) in (int, float)
                            and cells[previous_cell] == 0)),
                        "baseline requires explicitly blank/zero prior equity")
        for account, config in accounts.items():
            cell = f"{config['column']}{row}"
            require(cell in cells, f"explicit before-image required: {cell}")
            require(cell in prior_equity or cells[cell] in (None, ""),
                    f"unowned occupied equity: {cell}")
            after[cell] = float(money(item["equity"][account]))
            next_equity[cell] = {"after": after[cell]}
        cell = f"{flow_column}{row}"
        require(cell in cells, f"explicit before-image required: {cell}")
        contribution = (sum((money(v) for v in item["equity"].values()), Decimal(0))
                        if index == 0 else sum(
                            (amount for when, amount in flows if times[index - 1] < when <= at),
                            Decimal(0))) - money(allocations[day.isoformat()])
        base = prior_al[cell]["base"] if cell in prior_al else cells[cell]
        after[cell] = merged_al(base, contribution)
        contributions[cell] = text(contribution)
        next_al[cell] = {"base": base, "contribution": text(contribution), "after": after[cell]}
    require(set(prior_al) <= set(next_al) and set(prior_equity) <= set(next_equity),
            "cannot drop previously tracked rows")
    writes = [{"cell": cell, "userEnteredValue": entered(value)}
              for cell, value in after.items() if not cell_equal(value, cells[cell])]
    return {"version": 1, **target, "before": copy.deepcopy(cells), "after": after,
            "writes": writes, "contributions": contributions,
            "next_manifest": {"version": 1, **target, "scope": copy.deepcopy(scope),
                              "al": next_al, "equity": next_equity}}


def check_image(plan, snapshot, phase):
    require(identity(plan) == identity(snapshot), "image target mismatch")
    expected, actual = plan[phase], snapshot["cells"]
    require(set(expected) == set(actual) and all(
        cell_equal(value, actual[cell]) for cell, value in expected.items()),
        f"{phase}-image mismatch; stop, re-read and reconcile")


def check_before(plan, snapshot):
    """Fail closed if a fresh read differs from any supplied before-image cell."""
    check_image(plan, snapshot, "before")


def verify_after(plan, snapshot):
    """Return the next manifest ONLY after exact user-entered-cell readback."""
    check_image(plan, snapshot, "after")
    return copy.deepcopy(plan["next_manifest"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("plan", "check-before", "verify-after"):
        child = sub.add_parser(command)
        child.add_argument("--snapshot", required=True)
        if command == "plan":
            child.add_argument("--request", required=True)
            child.add_argument("--manifest", required=True)
        else:
            child.add_argument("--plan", required=True)
    args = parser.parse_args(argv)
    try:
        def load(path):
            return json.loads(Path(path).read_text())
        snapshot = load(args.snapshot)
        if args.command == "plan":
            result = build_plan(load(args.request), snapshot, load(args.manifest))
        elif args.command == "check-before":
            check_before(load(args.plan), snapshot)
            result = {"verified": "before-image"}
        else:
            result = verify_after(load(args.plan), snapshot)
        print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
        return 0
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
