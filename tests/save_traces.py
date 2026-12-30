"""Saves the traces of all example programs again. Read the git diff after it."""
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
from server import trace_program    # noqa: E402

page = (HERE.parent / "static" / "index.html").read_text(encoding="utf-8")
examples = json.loads(re.search(r'id="examples">(.*?)</script>', page, re.S)[1])
for example in examples:
    limit = 50 if example["id"] == "endless" else 2000      # 2,000 steps would be a big file
    trace = trace_program(example["code"], example["stdin"], limit)
    (HERE / "traces" / f"{example['id']}.json").write_text(json.dumps(trace, indent=1) + "\n", encoding="utf-8")
    print(example["id"], len(trace["steps"]), "steps,", trace["end"]["kind"])
