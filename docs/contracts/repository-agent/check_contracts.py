"""Validate design artifacts, not the proposed runtime security mechanisms."""
import json
from pathlib import Path
import re

from jsonschema import Draft7Validator

HERE = Path(__file__).resolve().parent
CONTRACTS = HERE.parent
REPO = HERE.parents[2]


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def read_json(name):
    return json.loads((HERE / name).read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)


def main():
    schema = read_json("model-action.schema.json")
    Draft7Validator.check_schema(schema)
    validator = Draft7Validator(schema)
    examples = read_json("model-action.examples.json")
    for example in examples["valid"]:
        validator.validate(example)
    for example in examples["invalid"]:
        assert not validator.is_valid(example["value"]), example["name"]

    catalog = read_json("coverage.json")
    expected = {f"{prefix}{i}" for prefix, count in (("F", 7), ("A", 5), ("B", 7), ("N", 8), ("K", 18))
                for i in range(1, count + 1)}
    cases = {row["id"]: row for row in catalog["cases"]}
    requirements = {row["id"]: row for row in catalog["requirements"]}
    assert len(cases) == len(catalog["cases"]) and set(cases) == expected
    assert len(requirements) == len(catalog["requirements"]) == 22
    spec = (CONTRACTS / "phase3-autonomous-coding-acceptance.md").read_text(encoding="utf-8")
    assert set(re.findall(r"^\| ([FABNK]\d+) \|", spec, re.M)) == expected
    tools = {variant["properties"]["tool"]["const"] for variant in schema["oneOf"]
             if "tool" in variant["properties"]}
    assert tools == set(catalog["tools"]) == {"repo.read", "repo.search", "repo.patch", "tests.run"}

    documents = {CONTRACTS / "phase2-design-acceptance.md", CONTRACTS / "phase3-autonomous-coding-acceptance.md",
                 CONTRACTS / "phase2-concurrent-draft-review.md"}
    for rid, requirement in requirements.items():
        doc = (CONTRACTS / requirement["document"]).resolve()
        assert doc.is_file(), doc
        documents.add(doc)
        assert (REPO / requirement["existing_integration_point"]).is_file(), rid
        assert requirement["implementation_status"] == "not_implemented_in_phase2", rid
        assert requirement["cases"] and len(set(requirement["cases"])) == len(requirement["cases"])
        for cid in requirement["cases"]:
            assert rid in cases[cid]["requirements"], (rid, cid)
    for cid, case in cases.items():
        assert case["requirements"] and case["phase3_status"] == "not_run" and case["evidence_refs"] == [], cid
        for rid in case["requirements"]:
            assert cid in requirements[rid]["cases"], (cid, rid)

    links = 0
    for doc in documents:
        content = doc.read_text(encoding="utf-8-sig")
        for target in re.findall(r"\]\(([^)]+)\)", content):
            if "://" in target or target.startswith("#"):
                continue
            assert (doc.parent / target.split("#", 1)[0]).resolve().exists(), (doc.name, target)
            links += 1
    print(json.dumps({"result": "passed", "scope": "design artifacts only; runtime not verified",
                      "schema_valid_examples": len(examples["valid"]),
                      "schema_rejected_examples": len(examples["invalid"]),
                      "requirements": len(requirements), "phase3_cases": len(cases),
                      "local_links_checked": links}, ensure_ascii=False))


if __name__ == "__main__":
    main()
