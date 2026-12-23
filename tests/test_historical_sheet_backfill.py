"""Offline backfill safety contract; no Sheets credentials or network calls."""
import copy
import importlib.util
from pathlib import Path

import pytest

PATH = Path(__file__).parents[1] / "scripts" / "historical_sheet_backfill.py"


def tool():
    assert PATH.exists(), "offline historical backfill tool not implemented"
    spec = importlib.util.spec_from_file_location("historical_backfill", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def inputs():
    request = {
        "spreadsheet_id": "test-sheet", "tab": "декабрь26",
        "accounts": {"hl": {"column": "AC", "header": "HL-3b32"}},
        "snapshots": [
            {"date": "2026-12-14", "at": "2026-12-14T11:30:00+03:00",
             "equity": {"hl": "100"}, "verified": True, "source": "archive/14"},
            {"date": "2026-12-15", "at": "2026-12-15T11:30:00+03:00",
             "equity": {"hl": "127"}, "verified": True, "source": "archive/15"},
        ],
        "flows": [
            {"id": "initial", "account": "hl", "at": "2026-12-14T09:00:00+03:00",
             "amount": "100", "verified": True, "source": "ledger"},
            {"id": "late", "account": "hl", "at": "2026-12-14T15:00:00+03:00",
             "amount": "25", "verified": True, "source": "ledger"},
        ],
        "flow_coverage": {"hl": {"from": "2026-12-14T11:30:00+03:00",
                                 "to": "2026-12-15T11:30:00+03:00",
                                 "verified": True, "source": "complete ledger"}},
        # Explicit portions already present in AL, not all unrelated AL cash flows.
        "existing_flow_allocations": {"2026-12-14": "100", "2026-12-15": "0"},
    }
    snapshot = {
        "spreadsheet_id": "test-sheet", "tab": "декабрь26",
        "cells": {"AC2": "HL-3b32", "AL2": "ввод-вывод",
                  "A15": "2026-12-13", "A16": "2026-12-14", "A17": "2026-12-15",
                  "AC15": None, "AC16": None, "AC17": None,
                  "AL16": "=50+100", "AL17": "=7+3", "AG17": "=SUM(B17:AF17)"},
    }
    return request, snapshot


def test_baseline_does_not_double_count_initial_deposit(inputs):
    request, snapshot = inputs
    plan = tool().build_plan(request, snapshot, {})
    assert plan["after"]["AC16"] == 100
    assert plan["after"]["AL16"] == "=50+100"
    assert plan["contributions"] == {"AL16": "0", "AL17": "25"}
    assert plan["after"]["AL17"] == "=(7+3)+(25)"
    assert plan["after"]["AG17"] == "=SUM(B17:AF17)"


def test_readback_manifest_and_repeat_are_exactly_idempotent(inputs):
    request, snapshot = inputs
    module = tool()
    plan = module.build_plan(request, snapshot, {})
    after = {**snapshot, "cells": plan["after"]}
    module.check_before(plan, snapshot)
    manifest = module.verify_after(plan, after)
    repeated = module.build_plan(request, after, manifest)
    assert repeated["writes"] == []
    assert repeated["after"] == plan["after"]


def test_correction_uses_prior_contribution_not_whole_al(inputs):
    request, snapshot = inputs
    module = tool()
    plan = module.build_plan(request, snapshot, {})
    after = {**snapshot, "cells": plan["after"]}
    manifest = module.verify_after(plan, after)
    request["flows"][1]["amount"] = "30"
    corrected = module.build_plan(request, after, manifest)
    assert corrected["after"]["AL17"] == "=(7+3)+(30)"


@pytest.mark.parametrize("phase", ["before", "after"])
def test_exact_checks_reject_unrelated_changes(inputs, phase):
    request, snapshot = inputs
    module = tool()
    plan = module.build_plan(request, snapshot, {})
    actual = copy.deepcopy(snapshot)
    actual["cells"] = dict(plan[phase])
    actual["cells"]["AG17"] = "=0"
    with pytest.raises(ValueError, match="image"):
        getattr(module, f"{'check_before' if phase == 'before' else 'verify_after'}")(plan, actual)


@pytest.mark.parametrize("mutation", ["approximate", "unverified", "gap", "missing_allocation",
                                      "duplicate_flow", "occupied", "missing_coverage",
                                      "bad_header", "missing_cell", "nonfinite"])
def test_fail_closed(inputs, mutation):
    request, snapshot = inputs
    if mutation == "approximate":
        request["snapshots"][0]["at"] = "2026-12-14T11:31:00+03:00"
    elif mutation == "unverified":
        request["snapshots"][0]["verified"] = False
    elif mutation == "gap":
        request["snapshots"][1]["date"] = "2026-12-16"
    elif mutation == "missing_allocation":
        request["existing_flow_allocations"].pop("2026-12-14")
    elif mutation == "duplicate_flow":
        request["flows"].append(request["flows"][0])
    elif mutation == "occupied":
        snapshot["cells"]["AC16"] = 1
    elif mutation == "missing_coverage":
        request["flow_coverage"] = {}
    elif mutation == "bad_header":
        snapshot["cells"]["AC2"] = "different account"
    elif mutation == "missing_cell":
        snapshot["cells"].pop("AL16")
    elif mutation == "nonfinite":
        request["snapshots"][0]["equity"]["hl"] = "NaN"
    with pytest.raises(ValueError):
        tool().build_plan(request, snapshot, {})


def test_manifest_detects_operator_change(inputs):
    request, snapshot = inputs
    module = tool()
    plan = module.build_plan(request, snapshot, {})
    after = {**snapshot, "cells": dict(plan["after"])}
    manifest = module.verify_after(plan, after)
    after["cells"]["AL17"] = "=777"
    with pytest.raises(ValueError, match="manifest"):
        module.build_plan(request, after, manifest)


@pytest.mark.parametrize("mutation", ["prior_nonzero", "prior_missing", "prior_date", "future_flow"])
def test_rejects_unsafe_baseline_or_unassigned_flow(inputs, mutation):
    request, snapshot = inputs
    if mutation == "prior_nonzero":
        snapshot["cells"]["AC15"] = 50
    elif mutation == "prior_missing":
        snapshot["cells"].pop("AC15")
    elif mutation == "prior_date":
        snapshot["cells"]["A15"] = "2026-12-12"
    else:
        request["flows"][1]["at"] = "2026-12-15T12:00:00+03:00"
    with pytest.raises(ValueError):
        tool().build_plan(request, snapshot, {})


def test_cutoff_boundaries_and_withdrawal(inputs):
    request, snapshot = inputs
    request["flows"][0]["at"] = "2026-12-14T08:30:00Z"
    request["flows"][1]["at"] = "2026-12-15T08:30:00Z"
    request["flows"][1]["amount"] = "-25"
    plan = tool().build_plan(request, snapshot, {})
    assert plan["contributions"]["AL17"] == "-25"
    assert plan["after"]["AL17"] == "=(7+3)+(-25)"


def test_numeric_al_and_multiple_accounts(inputs):
    request, snapshot = inputs
    request["accounts"]["rh"] = {"column": "AD", "header": "Lighter-RH-3b32"}
    request["flow_coverage"]["rh"] = copy.deepcopy(request["flow_coverage"]["hl"])
    for item in request["snapshots"]:
        item["equity"]["rh"] = "12.34"
    snapshot["cells"].update({"AD2": "Lighter-RH-3b32", "AD15": None,
                              "AD16": None, "AD17": None, "AL17": 10.01})
    plan = tool().build_plan(request, snapshot, {})
    assert plan["after"]["AL16"] == "=(50+100)+(12.34)"
    assert plan["after"]["AL17"] == 35.01
    assert plan["after"]["AD16"] == 12.34
    assert all(set(w["userEnteredValue"]) <= {"numberValue", "formulaValue"}
               for w in plan["writes"])


def test_calendar_allocation_can_move_transfer_to_next_snapshot(inputs):
    request, snapshot = inputs
    snapshot["cells"]["AL16"] = "=50+100+25"
    request["existing_flow_allocations"]["2026-12-14"] = "125"
    plan = tool().build_plan(request, snapshot, {})
    assert plan["contributions"] == {"AL16": "-25", "AL17": "25"}


def test_cli_plan_check_verify_and_block(tmp_path, inputs, capsys):
    request, snapshot = inputs
    import json
    module = tool()
    def save(name, value):
        path = tmp_path / name
        path.write_text(json.dumps(value))
        return str(path)
    request_path = save("request.json", request)
    snapshot_path = save("before.json", snapshot)
    manifest_path = save("manifest.json", {})
    assert module.main(["plan", "--request", request_path, "--snapshot", snapshot_path,
                        "--manifest", manifest_path]) == 0
    plan = json.loads(capsys.readouterr().out)
    plan_path = save("plan.json", plan)
    assert module.main(["check-before", "--plan", plan_path,
                        "--snapshot", snapshot_path]) == 0
    capsys.readouterr()
    assert module.main(["verify-after", "--plan", plan_path,
                        "--snapshot", snapshot_path]) == 2
    assert "BLOCKED" in capsys.readouterr().err
    after_path = save("after.json", {**snapshot, "cells": plan["after"]})
    assert module.main(["verify-after", "--plan", plan_path,
                        "--snapshot", after_path]) == 0
    assert json.loads(capsys.readouterr().out) == plan["next_manifest"]


def test_preserves_unrelated_high_precision_numeric_literals(inputs):
    request, snapshot = inputs
    snapshot["cells"]["AI17"] = 0.000123456
    module = tool()
    plan = module.build_plan(request, snapshot, {})
    assert plan["after"]["AI17"] == 0.000123456
    module.verify_after(plan, {**snapshot, "cells": plan["after"]})


def test_explicit_shifted_layout_supports_new_ag_account_and_am_flows(inputs):
    request, snapshot = inputs
    request["layout"] = {"last_account_column": "AG", "flow_column": "AM"}
    request["accounts"]["hl"]["column"] = "AG"
    for row in (2, 15, 16, 17):
        snapshot["cells"][f"AG{row}"] = snapshot["cells"].pop(f"AC{row}")
    for row in (2, 16, 17):
        snapshot["cells"][f"AM{row}"] = snapshot["cells"].pop(f"AL{row}")
    plan = tool().build_plan(request, snapshot, {})
    assert plan["after"]["AG17"] == 127
    assert plan["after"]["AM17"] == "=(7+3)+(25)"
    assert plan["contributions"] == {"AM16": "0", "AM17": "25"}
