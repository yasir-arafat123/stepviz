# stepviz

An offline Python code visualizer. Paste Python, press Run, step forward and back, and read why each step happened.

![Bubble sort, step 7](screens/1_step.png)

## Status

Design only. The page plays 11 recorded Python runs. It cannot run your own code yet, because `tracer.py` and `server.py` are not written.

## Open it

Download this repository and open `static/index.html` in a browser. It works with Wi-Fi off.

## Files

- `static/index.html`: the page (HTML, CSS and JavaScript in one file)
- `task_list.html`: the build plan, 19 tasks
- `screens/`: pictures of the design

## Safety

When the server exists, it will run code on your own PC with your permissions. It is not a security sandbox. Only run code you trust.

## Font

Atkinson Hyperlegible Next and Mono, SIL Open Font License 1.1. See `static/FONT-LICENSE.txt`.
