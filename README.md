# stepviz

An offline Python code visualizer. Paste Python, press Run, step forward and back, and read why each step happened.

![Bubble sort, step 7](screens/1_step.png)

## Start it

You need Python 3.11 or newer. Install once, with internet:

```
git clone https://github.com/yasir-arafat123/stepviz
cd stepviz
pip install -r requirements.txt
```

Then, with or without internet:

```
python server.py
```

Your browser opens `http://127.0.0.1:8000`. Press Ctrl+C in the terminal to stop.

## Safety

**This is not a security sandbox. Only run code you trust.** Your code runs on your own PC with your permissions, so it can delete files, like any Python program.

What it does protect you from:

- Your code runs in its own process. If it crashes or never ends, the page keeps working. It stops at the step limit or after 5 seconds.
- Only your own PC can open the page, and other websites cannot send code to it.

## What it cannot do

- Show libraries from the inside. Only your own code gets steps.
- Record threads or more than one file.
- Show everything in a big program. A list shows its first 20 items, and a run stops at 2,000 steps unless you change the limit.
- Explain every line. When it is not sure, it only says "Line 4 ran."

## Files

| File | Job |
|---|---|
| `tracer.py` | Runs your code and saves every step |
| `explain.py` | Turns two steps into one sentence |
| `server.py` | Sends the page, starts the tracer, returns the steps |
| `static/index.html` | The page: HTML, CSS and JavaScript in one file |
| `TRACE.md` | The format between the tracer and the page |
| `task_list.html` | The build plan |

## Tests

```
pip install -r requirements-dev.txt
python -m pytest
```

## Font

Atkinson Hyperlegible Next and Mono, SIL Open Font License 1.1. See `static/FONT-LICENSE.txt`.
