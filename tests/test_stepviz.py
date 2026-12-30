"""Run with: python -m pytest

The files in tests/traces are saved correct traces. If you change the format or a
sentence on purpose, run `python tests/save_traces.py`, then read the git diff.
"""
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))
from server import app, read_records, trace_program   # noqa: E402

TRACES = sorted((Path(__file__).parent / "traces").glob("*.json"))
client = TestClient(app, base_url="http://127.0.0.1:8000")


def last(trace):
    return trace["steps"][-1]


@pytest.mark.parametrize("path", TRACES, ids=lambda p: p.stem)
def test_saved_trace(path):
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert trace_program(saved["code"], saved["stdin"], saved["limit"]) == saved


# ---------- the tracer ----------

def test_ids_are_never_reused():
    trace = trace_program("for i in range(200):\n    t = [i]\n")
    seen = {ref for s in trace["steps"] for ref in s["heap"]}
    assert len(seen) == 200


def test_a_list_can_contain_itself():
    trace = trace_program("a = [1]\na.append(a)\n")
    assert last(trace)["heap"]["o1"]["items"] == [1, {"ref": "o1"}]


def test_the_users_repr_is_never_called():
    trace = trace_program("class A:\n    def __repr__(self):\n        print('ran')\n        return 'A'\na = A()\nb = [a]\n")
    assert trace["output"] == []


def test_recursion_depth_and_returns():
    trace = trace_program("def fact(n):\n    return 1 if n == 1 else n * fact(n - 1)\nfact(4)\n")
    assert max(len(s["frames"]) for s in trace["steps"]) == 5
    assert [s["returns"] for s in trace["steps"] if s["event"] == "return"] == [1, 2, 6, 24]


@pytest.mark.parametrize("code", [
    "while True: pass",
    "while True:\n    try:\n        x = 1\n    except BaseException:\n        pass",
])
def test_step_limit_cannot_be_caught(code):
    trace = trace_program(code, limit=50)
    assert trace["end"]["kind"] in ("steps", "time")
    assert len(trace["steps"]) <= 50


def test_endless_recursion_is_reported():
    trace = trace_program("def f(n):\n    return f(n + 1)\nf(0)\n")
    assert trace["end"]["type"] == "RecursionError"
    assert len(last(trace)["frames"]) == 50 and last(trace)["hidden_calls"] > 900


def test_too_much_output_stops():
    assert trace_program("while True:\n    print('x' * 100000)")["end"]["kind"] == "size"


def test_a_killed_program_keeps_its_steps():
    trace = trace_program("import os\nx = 1\nos._exit(3)")
    assert trace["end"]["kind"] == "crash"
    assert len(trace["steps"]) == 3


def test_a_statement_over_many_lines_is_one_step():
    trace = trace_program("xs = [\n    1,\n    2,\n]\nprint(\n    xs,\n    len(xs),\n)\n")
    assert [s["line"] for s in trace["steps"]] == [1, 5, None]


def test_a_caught_error_is_marked():
    trace = trace_program("try:\n    int('x')\nexcept ValueError:\n    print('bad')\n")
    assert trace["end"]["kind"] == "done"
    assert [s["caught"]["type"] for s in trace["steps"] if "caught" in s] == ["ValueError"]


def test_yield_is_not_a_normal_return():
    trace = trace_program("def g():\n    yield 1\nfor v in g():\n    print(v)\n")
    returns = [s for s in trace["steps"] if s["event"] == "return"]
    assert [(s["returns"], s.get("yields", False)) for s in returns] == [(1, True), (None, False)]


def test_values_the_page_cannot_show_in_full():
    trace = trace_program("big = 2 ** 80\nxs = list(range(25))\nclass P:\n    __slots__ = ('x',)\np = P()\np.x = 7\n")
    names, heap = last(trace)["frames"][0]["locals"], last(trace)["heap"]
    assert names["big"] == {"num": "1208925819614629174706176"}
    assert len(heap[names["xs"]["ref"]]["items"]) == 20 and heap[names["xs"]["ref"]]["more"] == 5
    assert heap[names["p"]["ref"]]["fields"] == [["x", 7]]


def test_exit_is_a_normal_end():
    assert trace_program("x = 1\nexit()\nx = 2\n")["end"]["kind"] == "done"


def test_a_half_written_last_line_is_ignored(tmp_path):
    file = tmp_path / "steps.jsonl"
    file.write_text('{"line": 1}\n{"line": 2, "fra', encoding="utf-8")
    assert read_records(file, {"kind": "crash"}) == ([{"line": 1}], [], {"kind": "crash"})


def test_program_without_statements():
    assert trace_program("# only a comment")["steps"] == []


# ---------- the sentences ----------

@pytest.mark.parametrize("code, sentence", [
    ("a = [1]\nb = a\nb[0] = 5", "Now b[0] is 5. This also changes a, because a and b are the same list."),
    ("x = 3\nx += 2", "Line 2 adds 2 to x. x changes from 3 to 5."),
    ("q = [4, 5]\nx = q.pop()", "Line 2 takes 5 from the end of q. Now x is 5."),
    ("xs = [1]\nxs[4]", "Line 2 asks for xs[4]. xs has 1 item, so the last index is 0."),
    ("d = {}\nd['k']", 'Line 2 asks for the key "k", but d does not have it.'),
    ("i, xs = 0, [1, 2]\ni, xs[i] = 1, 9", "Line 2 ran."),
    ("bill, prices = {}, {}\nbill['a'] = prices['a']", 'Line 2 asks for the key "a", but prices does not have it.'),
    ("s = {2}\ns |= {2}", "Line 2 changes nothing. s is still {2}."),
    ("print(nme)", "Line 1 uses the name nme, but nothing has that name yet."),
])
def test_sentence(code, sentence):
    assert last(trace_program(code))["explain"] == sentence


def test_no_rule_says_only_which_line_ran():
    assert last(trace_program("x = 1; y = 2"))["explain"] == "Line 1 ran."


# ---------- the server ----------

def test_page_loads_nothing_from_the_internet():
    page = client.get("/")
    assert page.status_code == 200
    for loader in ('src="http', "url(http", "<link", "@import", 'fetch("http', "fetch('http", "fetch(`http"):
        assert loader not in page.text


def test_other_host_names_are_refused():
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400


def test_other_websites_cannot_run_code():
    body = {"code": "x = 1"}
    assert client.post("/run", json=body, headers={"origin": "https://evil.example"}).status_code == 403
    assert client.post("/run", json=body, headers={"origin": "null"}).status_code == 403
    assert client.post("/run", json=body, headers={"origin": "http://127.0.0.1:8000"}).status_code == 200


@pytest.mark.parametrize("limit", [0, 100_001])
def test_bad_limit_is_refused(limit):
    assert client.post("/run", json={"code": "x = 1", "limit": limit}).status_code == 422
