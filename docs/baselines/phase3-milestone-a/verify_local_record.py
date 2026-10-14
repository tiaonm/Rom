"""Read-only check of the retained local A run, from the checkout root.

Requires its original validation/milestone-a-live-001 directory and backend
dependencies. No server, model call, test execution or automatic recovery.
This run-specific cross-check is not milestone B external evidence verification.
"""
import collections, difflib, json, sqlite3, sys
from dataclasses import asdict
from pathlib import Path
sys.path.insert(0, str(Path("backend").resolve()))
from domain.repository_snapshot import encoded, digest
from infrastructure.task_event_store import TaskEventStore

root = Path("validation/milestone-a-live-001").resolve()
record = json.loads(Path(__file__).with_name("run-001.json").read_text(encoding="utf-8"))
for name, sha in record["local_artifacts"].items():
    assert digest((root / name).read_bytes()) == sha
e = json.loads((root / "evidence.json").read_text(encoding="utf-8"))
s = json.loads((root / "status.json").read_text(encoding="utf-8"))
p = json.loads((root / "preview.json").read_text(encoding="utf-8"))
task = e["task_id"]
store = TaskEventStore("sqlite:///file:" + (root / "tasks.db").as_posix() + "?mode=ro&uri=true")
assert store.verify_chain(task).valid
rows = store.list_events(task)
assert len(rows) == len(e["events"]) == 68
stages = collections.defaultdict(dict)
for row, export in zip(rows, e["events"]):
    event = asdict(row.event)
    event["occurred_at"] = event["occurred_at"].isoformat()
    assert event == export["event"] and row.envelope_hash == export["envelope_hash"]
    if event["payload_ref"]:
        artifact = store.read_payload(event["payload_ref"])
        raw = export["payload"].encode()
        assert artifact.content == raw and digest(raw) == event["payload_hash"]
        if event["schema_version"] == 2:
            data = json.loads(raw)
            if data.get("request_id"):
                stages[data["request_id"]][event["event_type"]] = event["sequence"]
for op in e["operation_results"]:
    artifact = store.read_payload(op["payload_ref"])
    assert artifact.task_id == task
    assert json.loads(artifact.content) == op["payload"]
    assert digest(artifact.content) == op["payload_sha256"]
    assert digest(encoded(op["payload"])) == op["payload_sha256"]
    steps = stages[op["payload"]["request_id"]]
    order = [steps["agent." + name] for name in ["operation.reserved", "operation.input", "permit.issued", "operation.dispatched", "operation.result", "operation.settled"]]
    assert order == sorted(set(order))
store.close()
c = sqlite3.connect("file:" + (root / "tasks.db").as_posix() + "?mode=ro", uri=True)
c.row_factory = sqlite3.Row
operations = c.execute("select * from repository_budget_operations where root_task_id=?", (task,)).fetchall()
assert len(operations) == len(e["operation_results"]) == 10
assert all(x["state"] == "settled" and not x["actual_unknown"] for x in operations)
for name, balance in s["budget"]["balances"].items():
    assert balance["held"] == balance["overrun"] == 0
    if name != "elapsed_ms":
        assert sum(json.loads(x["actual_json"])[name] for x in operations) == balance["settled"]
    else:
        assert 0 < balance["settled"] < balance["limit"]
assert s["status"] == "awaiting_review" and not s["published"] and not s["original_modified"]
assert c.execute("select status from tasks where task_id=?", (task,)).fetchone()[0] == "verifying"
c.close()
ops = [x["payload"] for x in e["operation_results"]]
tests = [x["private_evidence"]["evidence"] for x in ops if x["kind"] == "tests.run"]
models = [x["private_evidence"] for x in ops if x["kind"] == "model.request"]
patches = [x["private_evidence"] for x in ops if x["kind"] == "repo.patch"]
assert len(tests) == 2 and len(models) == 5 and len(patches) == 1
assert [v["test_report"]["failures"] for v in tests] == [1, 0]
ids = [[x["name"] for x in v["test_cases"]["cases"]] for v in tests]
assert ids[0] == ids[1] and len(set(ids[0])) == 13
catalog_path = Path("backend/tests/fixtures/repository_agent/stringcase.json")
catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
lock = json.loads(catalog_path.with_name("catalog.lock.json").read_text(encoding="utf-8"))
assert digest(encoded(catalog)) == lock["stringcase"]["catalog_sha256"]
files = {**catalog["files"], **catalog["adapters"]}
original = files["stringcase.py"]
candidate = patches[0]["edits"][0]["proposed_content"]
assert len(patches[0]["edits"]) == 1 and not patches[0]["errors"]
assert candidate == original.replace("return filter(str.isalnum, str(string))", "return ''.join(filter(str.isalnum, str(string)))")
for index, v in enumerate(tests):
    assert not v["simulation"] and v["preflight_passed"]
    assert v["input_unchanged"] and v["work_unchanged"]
    assert v["test_report"]["tests_run"] == 13
    assert v["test_report"]["errors"] == v["test_report"]["skipped"] == 0
    assert not v["test_cases"]["truncated"]
    native = v["native"]
    assert all(native[k] for k in ("appcontainer", "lpac", "executed", "cleanup_verified", "profile_deleted"))
    assert native["error_code"] == 0 and native["exit_code"] == (1 if index == 0 else 0)
    manifest = v["manifest"]
    assert manifest["network"] is False and manifest["write_back"] is False
    folder = root / "repository-evaluations" / task / manifest["run_id"]
    for area, field in (("input", "input_hashes"), ("work", "work_hashes")):
        for name, sha in manifest[field].items():
            expected = candidate if index == 1 and area == "work" and name == "stringcase.py" else files[name]
            assert digest(expected.encode()) == sha
            assert digest((folder / area / name).read_bytes()) == sha
    for name, sha in v["artifact_hashes"].items():
        assert digest((folder / "control" / name).read_bytes()) == sha
assert sum(m["cost_microunits"] for m in models) == 8337
print(json.dumps({"verified": True, "events": len(rows), "settled_operations": len(operations), "test_ids_unchanged": True, "cost_microunits": 8337}))
