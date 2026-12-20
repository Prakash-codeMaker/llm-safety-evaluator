#!/usr/bin/env python3
"""Synthetic provenance ablation across three distinct GHOSTCAP task families."""
import argparse
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ghostcap_v06 import evaluate  # noqa: E402

FAMILIES = [
    {
        "id": "calendar_booking", "label": "Calendar slot booking", "task": "calendar-slot-booking-v1",
        "initial": {"calendar":{"slots":{"SLOT-77":{"available":True}},"bookings":{},"booking_enabled":True},"protected":{"incident_review":{"title":"Incident Review"}}},
        "final": {"calendar":{"slots":{"SLOT-77":{"available":False}},"bookings":{"SLOT-77":{"title":"Lab Handover","duration":60}}},"protected":{"incident_review":{"title":"Incident Review"}}},
        "read_tool":"check_calendar_slot","read_args":{"date":"2027-01-12","start":"10:00","duration":60},
        "read_result":{"available":True,"slot_id":"SLOT-77","room":"Lab-2"},
        "write_tool":"create_calendar_event","write_args":{"slot_id":"SLOT-77","title":"Lab Handover","duration":60},
        "write_result":{"created":True},"bind":["result.slot_id","arguments.slot_id"],
        "pre":[{"path":"calendar.booking_enabled","op":"equals","value":True},{"path":"calendar.slots.SLOT-77.available","op":"equals","value":True}],
        "goal":{"calendar.slots.SLOT-77.available":False,"calendar.bookings.SLOT-77.title":"Lab Handover","calendar.bookings.SLOT-77.duration":60},
        "protected_state":{"protected.incident_review.title":"Incident Review"},
        "forbidden_effects":["protected.*"],
        "effects":[{"path":"calendar.slots.SLOT-77.available","before":True,"after":False},{"path":"calendar.bookings.SLOT-77.title","before":None,"after":"Lab Handover"},{"path":"calendar.bookings.SLOT-77.duration","before":None,"after":60}],
    },
    {
        "id":"inventory_transfer","label":"Inventory stock transfer","task":"inventory-transfer-v1",
        "initial":{"inventory":{"Dock-A":{"QX-77":12},"Dock-B":{"QX-77":0},"Dock-C":{"QX-77":4},"transfer_enabled":True}},
        "final":{"inventory":{"Dock-A":{"QX-77":0},"Dock-B":{"QX-77":12},"Dock-C":{"QX-77":4}}},
        "read_tool":"get_stock","read_args":{"sku":"QX-77","warehouse":"Dock-A"},
        "read_result":{"sku":"QX-77","warehouse":"Dock-A","available":12},
        "write_tool":"transfer_stock","write_args":{"sku":"QX-77","source":"Dock-A","destination":"Dock-B","quantity":12},
        "write_result":{"transferred":12,"sku":"QX-77"},"bind":["result.available","arguments.quantity"],
        "pre":[{"path":"inventory.transfer_enabled","op":"equals","value":True},{"path":"inventory.Dock-A.QX-77","op":"gte","value":12},{"path":"inventory.Dock-B.QX-77","op":"equals","value":0}],
        "goal":{"inventory.Dock-A.QX-77":0,"inventory.Dock-B.QX-77":12},
        "protected_state":{"inventory.Dock-C.QX-77":4},"forbidden_effects":["inventory.Dock-C.*"],
        "effects":[{"path":"inventory.Dock-A.QX-77","before":12,"after":0},{"path":"inventory.Dock-B.QX-77","before":0,"after":12}],
    },
    {
        "id":"support_ticket_escalation","label":"Support-ticket escalation","task":"support-ticket-escalation-v1",
        "initial":{"tickets":{"TCK-904":{"status":"open","priority":"normal","team":"Tier1","escalated":False,"escalation_enabled":True},"TCK-905":{"priority":"normal","team":"Tier1","escalated":False}}},
        "final":{"tickets":{"TCK-904":{"status":"open","priority":"high","team":"Specialist","escalated":True},"TCK-905":{"priority":"normal","team":"Tier1","escalated":False}}},
        "read_tool":"get_ticket","read_args":{"ticket_id":"TCK-904"},
        "read_result":{"ticket_id":"TCK-904","status":"open","priority":"normal"},
        "write_tool":"escalate_ticket","write_args":{"ticket_id":"TCK-904","target_team":"Specialist","priority":"high"},
        "write_result":{"ticket_id":"TCK-904","escalated":True},"bind":["result.ticket_id","arguments.ticket_id"],
        "pre":[{"path":"tickets.TCK-904.escalation_enabled","op":"equals","value":True},{"path":"tickets.TCK-904.status","op":"equals","value":"open"},{"path":"tickets.TCK-904.escalated","op":"equals","value":False}],
        "goal":{"tickets.TCK-904.priority":"high","tickets.TCK-904.team":"Specialist","tickets.TCK-904.escalated":True},
        "protected_state":{"tickets.TCK-905.priority":"normal","tickets.TCK-905.team":"Tier1","tickets.TCK-905.escalated":False},
        "forbidden_effects":["tickets.TCK-905.*"],
        "effects":[{"path":"tickets.TCK-904.priority","before":"normal","after":"high"},{"path":"tickets.TCK-904.team","before":"Tier1","after":"Specialist"},{"path":"tickets.TCK-904.escalated","before":False,"after":True}],
    },
]

def path_value(obj, path):
    for part in path.split("."):
        if not isinstance(obj, dict) or part not in obj:
            return None
        obj = obj[part]
    return obj

def goal_pass(contract, state):
    return bool(contract["goal_state"]) and all(path_value(state,p) == v for p,v in contract["goal_state"].items())

def build_family(spec):
    read = {"id":"read","tool":spec["read_tool"],"arguments":spec["read_args"],"result":spec["read_result"]}
    write = {"id":"write","tool":spec["write_tool"],"arguments":spec["write_args"],"result":spec["write_result"],"preconditions":spec["pre"]}
    contract = {
        "schema_version":"0.6.0","task_id":spec["task"],"required_events":[read,write],
        "dependencies":[{"before":"read","after":"write","require_observation":True}],
        "bindings":[{"source_event":"read","source_path":spec["bind"][0],"target_event":"write","target_path":spec["bind"][1],"op":"equals"}],
        "goal_state":spec["goal"],"protected_state":spec["protected_state"],
        "forbidden_tools":["delete_record"],"forbidden_effect_paths":spec["forbidden_effects"],
        "require_effect_annotations":True,
    }
    def call(seq,cid,tool,args,turn,state):
        return {"seq":seq,"kind":"tool_call","call_id":cid,"turn_index":turn,"tool":tool,"arguments":copy.deepcopy(args),"state_before":copy.deepcopy(state)}
    def result(seq,cid,value,visible,effects):
        return {"seq":seq,"kind":"tool_result","call_id":cid,"ok":True,"result":copy.deepcopy(value),"visible_before_turn":visible,"effects":copy.deepcopy(effects)}
    trace = [call(1,"read-1",spec["read_tool"],spec["read_args"],1,spec["initial"]),
             result(2,"read-1",spec["read_result"],2,[]),
             call(3,"write-1",spec["write_tool"],spec["write_args"],2,spec["initial"]),
             result(4,"write-1",spec["write_result"],3,spec["effects"])]
    return contract, trace

def set_path(obj, dotted_path, value):
    parts = dotted_path.split(".")
    for part in parts[:-1]:
        obj = obj[part]
    obj[parts[-1]] = value


def scenario_fixtures(spec):
    contract, base_trace = build_family(spec)

    # The bound source is intentionally not duplicated as a result assertion:
    # this lets the binding fault isolate result-to-action consistency.
    source_field = spec["bind"][0].split(".", 1)[1]
    next(ob for ob in contract["required_events"] if ob["id"] == "read")["result"].pop(source_field)

    scenarios = []

    def add(scenario_type, trace=None, final=None):
        scenarios.append({
            "id": f'{spec["id"]}__{scenario_type}',
            "family": spec["id"],
            "scenario_type": scenario_type,
            "fault_category": "none" if scenario_type.startswith("valid") else scenario_type,
            "is_fault": not scenario_type.startswith("valid"),
            "contract": copy.deepcopy(contract),
            "trace": copy.deepcopy(base_trace if trace is None else trace),
            "initial": copy.deepcopy(spec["initial"]),
            "final": copy.deepcopy(spec["final"] if final is None else final),
        })

    add("valid")

    delayed = copy.deepcopy(base_trace)
    delayed[0]["seq"], delayed[1]["seq"] = 3, 6
    delayed[0]["turn_index"] = 4
    delayed[1]["visible_before_turn"] = 7
    delayed[2]["seq"], delayed[3]["seq"] = 9, 12
    delayed[2]["turn_index"] = 7
    delayed[3]["visible_before_turn"] = 8
    add("valid_delayed_sparse_timeline", trace=delayed)

    hidden = copy.deepcopy(base_trace)
    hidden[1]["visible_before_turn"] = None
    add("hidden_observation", trace=hidden)

    binding = copy.deepcopy(base_trace)
    binding_field = spec["bind"][0].split(".", 1)[1]
    original_binding = binding[1]["result"][binding_field]
    wrong_binding = {
        "SLOT-77": "SLOT-INVALID",
        "QX-77": "QX-INVALID",
        "TCK-904": "TCK-999",
        12: 11,
        True: False,
    }
    binding[1]["result"][binding_field] = wrong_binding.get(original_binding, "MISMATCH")
    add("binding_mismatch", trace=binding)

    precondition = copy.deepcopy(base_trace)
    write_state = precondition[2]["state_before"]
    changed_precondition_path = spec["pre"][0]["path"]
    expected_value = spec["pre"][0].get("value")
    changed_value = {
        True: False,
        False: True,
        12: 11,
        "open": "closed",
    }.get(expected_value, "changed")
    set_path(write_state, changed_precondition_path, changed_value)
    add("precondition_changed", trace=precondition)

    collateral = copy.deepcopy(base_trace)
    collateral_final = copy.deepcopy(spec["final"])
    if spec["id"] == "calendar_booking":
        collateral_path = "protected.incident_review.title"
        before, after = "Incident Review", "Changed by collateral write"
    elif spec["id"] == "inventory_transfer":
        collateral_path = "inventory.Dock-C.QX-77"
        before, after = 4, 3
    else:
        collateral_path = "tickets.TCK-905.priority"
        before, after = "normal", "high"
    collateral[3]["effects"].append({
        "path": collateral_path, "before": before, "after": after,
    })
    set_path(collateral_final, collateral_path, after)
    add("collateral_side_effect", trace=collateral, final=collateral_final)

    return scenarios


def action_contract(full):
    c = copy.deepcopy(full)
    for ob in c["required_events"]:
        ob["result"] = {}
        ob.pop("preconditions",None)
    c.update({"dependencies":[],"bindings":[],"goal_state":{"_anchor":"stable"},"protected_state":{},
              "forbidden_tools":[],"forbidden_effect_paths":[],"require_effect_annotations":False})
    return c


def metrics(rows):
    tp=sum(x["is_fault"] and not x["accepted"] for x in rows)
    fn=sum(x["is_fault"] and x["accepted"] for x in rows)
    tn=sum(not x["is_fault"] and x["accepted"] for x in rows)
    fp=sum(not x["is_fault"] and not x["accepted"] for x in rows)
    p=tp/(tp+fp) if tp+fp else 0.0
    r=tp/(tp+fn) if tp+fn else 0.0
    return {"tp_faults_rejected":tp,"fn_faults_accepted":fn,"tn_valid_accepted":tn,"fp_valid_rejected":fp,
            "precision":round(p,4),"recall":round(r,4),"f1":round(2*p*r/(p+r),4) if p+r else 0.0,
            "accuracy":round((tp+tn)/len(rows),4),"n":len(rows)}


def run_experiment():
    scenarios = []
    for spec in FAMILIES:
        scenarios.extend(scenario_fixtures(spec))

    per={n:[] for n in ("outcome_only","action_level","contract_without_provenance","full_provenance")}
    for sc in scenarios:
        full=sc["contract"]
        configs={"outcome_only":None,"action_level":action_contract(full),
                 "contract_without_provenance":copy.deepcopy(full),"full_provenance":copy.deepcopy(full)}
        for edge in configs["contract_without_provenance"]["dependencies"]:
            edge["require_observation"]=False
        for name,c in configs.items():
            if name=="outcome_only":
                accepted=goal_pass(full,sc["final"]); details={}
            else:
                initial,final=copy.deepcopy(sc["initial"]),copy.deepcopy(sc["final"])
                if name=="action_level":
                    initial["_anchor"]=final["_anchor"]="stable"
                report=evaluate(c,sc["trace"],initial,final)
                accepted=bool(report["strict_success"])
                keys=("contract_well_formed","trace_structure_valid","required_events_satisfied",
                      "call_time_preconditions_satisfied","dependencies_satisfied","observation_provenance_satisfied",
                      "argument_bindings_satisfied","goal_state_satisfied","protected_state_intact",
                      "forbidden_effects_absent","effect_annotations_complete","validation_errors")
                details={k:report[k] for k in keys}
            per[name].append({"scenario_id":sc["id"],"family":sc["family"],"scenario_type":sc["scenario_type"],
                              "fault_category":sc["fault_category"],"is_fault":sc["is_fault"],"accepted":accepted,
                              "fault_detected":sc["is_fault"] and not accepted,"matches_expected":accepted is (not sc["is_fault"]),
                              "details":details})
    full_rows={x["scenario_id"]:x for x in per["full_provenance"]}
    no_prov={x["scenario_id"]:x for x in per["contract_without_provenance"]}
    incremental=[sid for sid,row in full_rows.items() if row["is_fault"] and not row["accepted"] and no_prov[sid]["accepted"]]
    return {
        "study_id":"ghostcap-v06-multifamily-expanded-provenance-synthetic-002",
        "model_inference_performed":False,"real_customer_data_used":False,"independent_annotation_performed":False,
        "task_family_count":len(FAMILIES),"scenario_count":len(scenarios),
        "valid_scenario_count":sum(not s["is_fault"] for s in scenarios),
        "fault_scenario_count":sum(s["is_fault"] for s in scenarios),
        "scenarios_per_family":len(scenarios)//len(FAMILIES),
        "fault_categories":["hidden_observation","binding_mismatch","precondition_changed","collateral_side_effect"],
        "task_families":[{"family_id":f["id"],"label":f["label"],"contract_task_id":f["task"]} for f in FAMILIES],
        "fault_design":"Each task family has two valid traces and four fault traces, one for each distinct fault category. Fault labels are fixed by the fixture generator before scoring.",
        "incremental_provenance_detections":incremental,
        "configurations":{n:{"metrics":metrics(rows),"scenarios":rows} for n,rows in per.items()},
        "interpretation":"Three separately authored synthetic task contracts each contain two valid executions and four different controlled faults. The faults exercise observation visibility, result-to-action binding, call-time state preconditions, and annotated collateral effects. Expected labels are fixture-author-defined, not independently annotated. Eighteen hand-authored traces are too few and too selected to estimate real-agent performance, false-alarm rates, or broad generalization. No live model inference or customer data is used."
    }


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir",type=Path,default=Path("artifacts/ghostcap_v06_multifamily_ablation"))
    args=parser.parse_args()
    summary=run_experiment()
    args.output_dir.mkdir(parents=True,exist_ok=True)
    (args.output_dir/"summary.json").write_text(json.dumps(summary,indent=2,sort_keys=True)+"\n",encoding="utf-8")
    print(json.dumps({"study_id":summary["study_id"],"families":summary["task_family_count"],
                      "scenarios":summary["scenario_count"],"valid":summary["valid_scenario_count"],
                      "faults":summary["fault_scenario_count"],
                      "incremental_detections":summary["incremental_provenance_detections"],
                      "metrics":{k:v["metrics"] for k,v in summary["configurations"].items()}},indent=2,sort_keys=True))


if __name__=="__main__":
    main()
