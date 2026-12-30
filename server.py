"""The local web app. Start it with: python server.py"""
import json
import subprocess
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from explain import add_explanations
from tracer import TIME_LIMIT

HERE = Path(__file__).resolve().parent
PORT = 8000

# The docs pages load files from the internet, so they are off.
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


class Program(BaseModel):
    code: str = Field(max_length=100_000)
    stdin: str = Field(default="", max_length=100_000)
    limit: int = Field(default=2000, ge=1, le=100_000)


@app.get("/")
def page():
    return FileResponse(HERE / "static" / "index.html")


@app.post("/run")
def run(program: Program, request: Request):
    # Any website you visit can send a request to 127.0.0.1, and the host check
    # does not stop it. The browser says where a request comes from, so check that.
    origin = request.headers.get("origin")
    if origin and origin != f"http://{request.headers['host']}":
        raise HTTPException(403, "Only the stepviz page can run code.")
    trace = trace_program(program.code, program.stdin, program.limit)
    return Response(json.dumps(trace), media_type="application/json")


def trace_program(code, stdin="", limit=2000):
    """Run the code in its own process and return the whole trace. See TRACE.md."""
    code = code.replace("\r\n", "\n")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        folder = Path(folder)
        (folder / "program.txt").write_text(code, encoding="utf-8", newline="")
        (folder / "input.txt").write_text(stdin, encoding="utf-8")
        command = [sys.executable, HERE / "tracer.py", "program.txt", "input.txt", "steps.jsonl", str(limit)]
        end = {"kind": "crash"}         # used if the program dies without a last record
        try:
            subprocess.run(command, cwd=folder, timeout=TIME_LIMIT, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            end = {"kind": "time"}
        steps, output, end = read_records(folder / "steps.jsonl", end)
    add_explanations(code, steps, output, end)
    return {"code": code, "stdin": stdin, "limit": limit, "steps": steps, "output": output, "end": end}


def read_records(path, end):
    steps, output = [], []
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True) if path.exists() else []
    for line in lines:
        if not line.endswith("\n"):
            break                       # killed in the middle of writing this line
        record = json.loads(line)
        if "end" in record:
            end = record["end"]
        elif "out" in record:
            add_output(output, record)
        else:
            steps.append(record)
    for part in output:                 # printed after the last saved step
        part["step"] = min(part["step"], max(len(steps) - 1, 0))
    if steps and end["kind"] in ("steps", "time"):
        end["line"] = steps[-1]["line"]
    return steps, output, end


def add_output(output, record):
    """print() writes its text in several pieces. Join the pieces of one step."""
    last = output[-1] if output else None
    if last and last["step"] == record["step"] and last["kind"] == record["out"]:
        last["text"] += record["text"]
    else:
        output.append({"step": record["step"], "kind": record["out"], "text": record["text"]})


if __name__ == "__main__":
    address = f"http://127.0.0.1:{PORT}"
    print(f"stepviz is at {address}   Press Ctrl+C to stop it.")
    threading.Timer(1, webbrowser.open, [address]).start()
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
