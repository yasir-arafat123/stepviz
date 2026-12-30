# The trace format

`POST /run` takes `{code, stdin, limit}` and returns one trace. A tracer for another language only has to write this format.

| Field | Meaning |
|---|---|
| `code`, `stdin`, `limit` | What was run |
| `steps` | One entry per step, see below |
| `output` | `{step, kind, text}`. `kind` is `print` or `typed` (text that `input()` read) |
| `end` | `{kind, ...}`, how the program stopped |

## A step

A step is saved **before** its line runs. So the result of a line is in the next step.

| Field | Meaning |
|---|---|
| `event` | `line`, `return`, `exception` (last step only) or `end` (last step only) |
| `line` | The line that runs next. For `return`, the line that the call goes back to. For `exception`, the line that failed |
| `ran` | The line that just ran. It is always the `line` of the step before. The first step has no `ran` and no `changed` |
| `frames` | Open calls, oldest first: `{id, func, line, locals}` |
| `heap` | Objects that the names can reach: id to entry |
| `returns` | The value given back, only for `return`. With `yields: true` the function only pauses |
| `caught` | `{type, message, line}`, when the program jumped here because of an error |
| `hidden_calls` | With more than 50 open calls, how many are left out after the first 10 |
| `changed` | Path to `[old value]`, or to `[]` if it is new. Paths: `f1.x` (name), `o1.2` (list item), `o1."tea"` (dict key), `o1.next` (field), `o1` (new object). Removed items are not listed |
| `ask` | Guess mode asks a question here: `if`, `loop`, `call` or `return` |
| `explain` | One sentence about the line that just ran |

`tracer.py` writes the first group from real values. `explain.py` adds `ran`, `changed`, `ask` and `explain`.

## A value

- Numbers, strings, `true`, `false` and `null` are plain JSON.
- `{"ref": "o1"}` points to an object in `heap`.
- `{"num": "6.0"}` is text to show as it is: floats, very big integers, ranges, tuple keys.
- `{"word": "function"}` is something we only name, such as a function. Very long text and integers are cut and use this too.

A heap entry has a `type`, and one of `items` (list, tuple, set, deque), `rows` (dict) or `fields` (your own classes). `rows` and `fields` are lists of `[key, value]` pairs. It holds the first 20, and `more` counts the rest.

## `end.kind`

| Kind | Meaning |
|---|---|
| `done` | The program finished |
| `error` | An error nobody caught: `type`, `message`, `line` |
| `syntax` | Python could not start it: `type`, `message`, `line`. There are no steps |
| `steps` | Stopped at the step limit. `line` is the line that would run next |
| `time` | Killed after 5 seconds. `line` is the line that was running |
| `size` | It printed more than 200,000 letters, or the trace passed 40 MB |
| `crash` | The Python process died, for example after `os._exit()` |

## Where it differs from normal Python

- Objects are kept alive until the run ends, so an id is never reused. So `__del__` runs later than normal.
- Endless recursion ends the run at 1,000 open calls, even if the program would catch the `RecursionError`. `sys.setrecursionlimit()` moves this limit.
- Only the main thread is recorded. Class bodies and comprehensions are one step, but a function called inside them gets its own steps.
