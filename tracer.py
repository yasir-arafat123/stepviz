"""Runs one Python program and writes every step to a file, one JSON line each.

    python tracer.py program.py input.txt steps.jsonl 2000

The server starts this file in its own process, so a bad program can only
break that process. TRACE.md explains the format of the lines.
"""
import ast
import collections
import dis
import faulthandler
import io
import itertools
import json
import os
import sys
import types

USER = "<user>"             # the file name we give to the user's program
TIME_LIMIT = 5              # seconds
SIZE_LIMIT = 40_000_000     # bytes of recorded steps
SHOW_ITEMS = 20             # items shown for one list, dict, set or object
SHOW_TEXT = 200             # letters shown for one string
SHOW_CALLS = 50             # open calls shown in one step
MAX_CALLS = 1000            # open calls allowed, the same limit as normal Python
REAL_LIMIT = 2001           # what Python gets, so that the tracer has room. Odd, to notice a change
SHOW_OUTPUT = 200_000       # letters printed by the whole program
HIDDEN = {"<listcomp>", "<setcomp>", "<dictcomp>", "<genexpr>", "__annotate__"}


# ---------- which line does a statement start on ----------

def statement_starts(tree):
    """Map each line to the first line of its statement.

    Python reports a statement that covers 3 lines as several line events.
    A learner should see it as one step.
    """
    starts = {}
    for node in ast.walk(tree):         # parents come before children, so inner statements win
        if isinstance(node, (ast.stmt, ast.ExceptHandler, ast.match_case)):
            first = node.pattern.lineno if isinstance(node, ast.match_case) else node.lineno
            body = getattr(node, "body", None)
            last = max(first, body[0].lineno - 1) if body else node.end_lineno
            top = min([first] + [d.lineno for d in getattr(node, "decorator_list", [])])
            for line in range(top, last + 1):
                starts[line] = first
    return starts


def one_line_loops(tree):
    """Lines such as `while x: x -= 1`, where every repeat is a real step."""
    return {n.lineno for n in ast.walk(tree)
            if isinstance(n, (ast.For, ast.While)) and n.body[0].lineno == n.lineno}


# ---------- values ----------

def is_any(kind, *types_):
    """`kind in types_` would run __eq__ of the user's metaclass. `is` runs nothing."""
    return any(kind is t for t in types_)


def of_class(kind, name):
    """The name, module or parents of a class, without running the user's code."""
    return type.__getattribute__(kind, name)


def scalar(value):
    """JSON form of a simple value, or None if the value is not simple."""
    kind = type(value)
    if value is None or kind is bool:
        return value
    if kind is int:
        if abs(value) < 2**53:
            return value
        # JavaScript would round a bigger number, so send it as text.
        return {"num": str(value)} if value.bit_length() < 700 else {"word": "very big int"}
    if kind is str:
        if len(value) <= SHOW_TEXT:
            return value
        return {"word": f"{json.dumps(value[:40])[:-1]}…\" ({len(value):,} letters)"}
    if is_any(kind, float, complex, range):
        return {"num": repr(value)}
    if kind is bytes and len(value) <= SHOW_TEXT:
        return {"num": repr(value)}
    return None


class Heap:
    """Gives each object a short id that never changes and is never reused."""

    def __init__(self):
        self.ids = {}
        self.keep = []      # Python reuses id() after an object dies, so keep them all alive

    def encode(self, value, todo):
        """JSON form of any value. Objects go on the todo list and become a ref."""
        simple = scalar(value)
        if simple is not None or value is None:
            return simple
        kind = type(value)
        if issubclass(kind, type):
            return {"word": "class"}
        if is_any(kind, types.FunctionType, types.BuiltinFunctionType, types.MethodType):
            return {"word": "function"}
        if kind is types.ModuleType:
            return {"word": "module"}
        containers = (list, tuple, dict, set, frozenset, collections.deque)
        own_class = of_class(kind, "__module__") == "__main__" and not issubclass(kind, io.IOBase)
        if not issubclass(kind, containers) and not own_class:
            return {"word": "function" if callable(value) else of_class(kind, "__name__")}
        if id(value) not in self.ids:
            self.ids[id(value)] = f"o{len(self.ids) + 1}"
            self.keep.append(value)
        todo.append(value)
        return {"ref": self.ids[id(value)]}

    def key(self, key, todo):
        """A dict key such as (0, 1) is easier to read as text than as an arrow."""
        if type(key) is tuple and all(is_any(type(k), int, str, float, bool) for k in key):
            text = repr(key)
            return {"num": text if len(text) <= SHOW_TEXT else text[:SHOW_TEXT] + "…"}
        return self.encode(key, todo)

    def describe(self, value, todo):
        """One heap entry. Base class methods are used, so no user code runs here."""
        kind = type(value)
        entry = {"type": of_class(kind, "__name__")}
        for base in (list, tuple, set, frozenset, collections.deque):
            if issubclass(kind, base):
                some = itertools.islice(base.__iter__(value), SHOW_ITEMS)
                entry["items"] = [self.encode(v, todo) for v in some]
                size = base.__len__(value)
                break
        else:
            if issubclass(kind, dict):
                base = collections.OrderedDict if issubclass(kind, collections.OrderedDict) else dict
                pairs, name = base.items(value), "rows"
            else:
                pairs, name = fields(value).items(), "fields"
            some = itertools.islice(pairs, SHOW_ITEMS)
            entry[name] = [[self.key(k, todo), self.encode(v, todo)] for k, v in some]
            size = len(pairs)
        if size > SHOW_ITEMS:
            entry["more"] = size - SHOW_ITEMS
        return entry

    def all_from(self, todo):
        """Follow every ref. A loop, not recursion, so a long linked list is safe."""
        heap = {}
        while todo:
            value = todo.pop(0)
            name = self.ids[id(value)]
            if name not in heap:
                heap[name] = self.describe(value, todo)
        return heap


def fields(obj):
    """The attributes stored on an object, found without calling its own methods."""
    found = {}
    for cls in reversed(of_class(type(obj), "__mro__")):
        for name, slot in of_class(cls, "__dict__").items():
            if type(slot) is types.MemberDescriptorType:        # made by __slots__
                try:
                    found[name] = slot.__get__(obj)
                except AttributeError:
                    pass                                        # not set yet
            elif name == "__dict__" and type(slot) is types.GetSetDescriptorType:
                found.update(dict.items(slot.__get__(obj)))     # the normal attributes
    return {k: v for k, v in found.items() if type(k) is str and not k.startswith("__")}


# ---------- the recorder ----------

class Recorder:
    def __init__(self, tree, path, limit):
        self.starts = statement_starts(tree)
        self.loops = one_line_loops(tree)
        self.limit = limit
        self.file = open(path, "w", encoding="utf-8")
        self.size = 0
        self.count = 0
        self.printed = 0
        self.heap = Heap()
        self.ids = {}           # frame -> "f1"
        self.lines = {}         # frame -> (line, position in the bytecode)
        self.failed = None      # the step where the newest error started
        self.error = None       # that error, until some line catches it

    # --- writing ---

    def write(self, record):
        text = json.dumps(record) + "\n"
        self.file.write(text)
        self.file.flush()       # if we are killed, everything up to here is safe
        self.size += len(text)
        if self.size > SIZE_LIMIT and "end" not in record:
            self.stop({"kind": "size"})

    def stop(self, end):
        """End the process now. An exception would not do: `except BaseException` can catch it."""
        self.write({"end": end})
        os._exit(0)

    def add_step(self, step):
        if self.count == self.limit:
            self.stop({"kind": "steps"})
        self.count += 1
        self.last_step = step
        self.write(step)

    def add_output(self, kind, text):
        if not text:
            return
        room = SHOW_OUTPUT - self.printed
        self.printed += len(text)
        self.write({"out": kind, "text": text[:room], "step": self.count})
        if self.printed > SHOW_OUTPUT:
            self.stop({"kind": "size"})

    # --- looking at the program ---

    def stack(self, frame):
        frames = []
        while frame:
            if frame in self.ids:
                frames.append(frame)
            frame = frame.f_back
        return frames[::-1]

    def snapshot(self, event, line, frame, **extra):
        todo, frames, stack = [], [], self.stack(frame)
        hidden = len(stack) - SHOW_CALLS
        if hidden > 0:          # endless recursion: keep the first 10 calls and the newest ones
            stack = stack[:10] + stack[10 + hidden:]
        for f in stack:
            names = {k: self.heap.encode(v, todo) for k, v in list(f.f_locals.items())
                     if not k.startswith(("__", "."))}
            frames.append({"id": self.ids[f], "func": function_name(f),
                           "line": self.lines.get(f, (f.f_lineno,))[0], "locals": names})
        step = {"event": event, "line": line, "frames": frames}
        if hidden > 0:
            step["hidden_calls"] = hidden
        for name, value in extra.items():
            step[name] = self.heap.encode(value, todo)
        step["heap"] = self.heap.all_from(todo)
        return step

    # --- Python calls these ---

    def on_call(self, frame, event, arg):
        code = frame.f_code
        is_function = code.co_flags & 1         # false for the main program and for class bodies
        if code.co_filename != USER or code.co_name in HIDDEN:
            return None
        if not is_function and code.co_name != "<module>":
            return None
        if frame not in self.ids:
            self.ids[frame] = f"f{len(self.ids) + 1}"
            if len(self.stack(frame)) >= calls_allowed():
                self.too_deep(frame.f_back)
        return self.on_event

    def on_event(self, frame, event, arg):
        if event == "line":
            self.on_line(frame)
        elif event == "exception":
            loop_ended = arg[0] is StopIteration and operation(frame) == "FOR_ITER"
            if loop_ended:
                self.error = None
            elif self.error is not arg[1]:
                self.error = arg[1]
                self.failed = self.snapshot("exception", self.line_of(frame), frame)
        elif event == "return":
            self.on_return(frame, arg)
        return self.on_event

    def line_of(self, frame):
        return self.starts.get(frame.f_lineno, frame.f_lineno)

    def on_line(self, frame):
        line, position = self.line_of(frame), frame.f_lasti
        old_line, old_position = self.lines.get(frame, (None, 0))
        if line == old_line and position > old_position and line not in self.loops:
            return              # still inside the same statement
        self.lines[frame] = (line, position)
        step = self.snapshot("line", line, frame)
        if self.error:
            step["caught"] = {**describe_error(self.error), "line": self.failed["line"]}
            self.error = None
        self.add_step(step)

    def on_return(self, frame, value):
        code = frame.f_code
        how = operation(frame)
        # Python 3.13 already points at the RESUME after the yield.
        yields = how == "YIELD_VALUE" or how == "RESUME" and not self.error
        if not yields and not how.startswith("RETURN_"):
            return              # the frame closes because of an error, nothing is returned
        self.error = None
        if code.co_name == "<module>":
            return self.add_step(self.snapshot("end", None, frame))
        below = self.stack(frame.f_back)
        line = self.lines[below[-1]][0] if below else None
        step = self.snapshot("return", line, frame, returns=value)
        if yields:
            step["yields"] = True
        self.add_step(step)

    # --- how a program ends ---

    def too_deep(self, frame):
        """Report endless recursion ourselves, while the tracer still has room to work."""
        line = self.line_of(frame)
        self.add_step(self.snapshot("exception", line, frame))
        self.stop({"kind": "error", "type": "RecursionError",
                   "message": "maximum recursion depth exceeded", "line": line})

    def finish(self, error):
        if error is None:
            return self.write({"end": {"kind": "done"}})
        step = self.failed or self.last_step       # no failed step: the program turned tracing off
        if isinstance(error, SystemExit):               # exit() is a normal way to end
            if isinstance(error.code, str):
                self.add_output("print", error.code + "\n")
            self.add_step({**step, "event": "end", "line": None})
            return self.write({"end": {"kind": "done"}})
        self.add_step({**step, "event": "exception"})
        self.write({"end": {"kind": "error", **describe_error(error), "line": step["line"]}})


def operation(frame):
    """The name of the bytecode operation that the frame is at."""
    return dis.opname[frame.f_code.co_code[frame.f_lasti]]


def calls_allowed():
    """1,000, or what the program itself set with sys.setrecursionlimit()."""
    now = sys.getrecursionlimit()
    return MAX_CALLS if now == REAL_LIMIT else now - 50


def function_name(frame):
    if frame.f_code.co_name == "<module>":
        return "Main program"
    return frame.f_code.co_qualname.split("<locals>.")[-1].replace("<lambda>", "lambda")


def describe_error(error):
    try:
        message = str(error)
    except Exception:           # a broken __str__ in the user's own error class
        message = ""
    return {"type": of_class(type(error), "__name__"), "message": message[:SHOW_TEXT * 5]}


# ---------- print and input ----------

class Screen(io.RawIOBase):
    """Where print() ends up. Python hands over bytes, as it does for a real terminal."""

    def __init__(self, recorder):
        self.recorder = recorder

    def writable(self):
        return True

    def write(self, data):
        self.recorder.add_output("print", bytes(data).decode("utf-8", "replace"))
        return len(data)


class Input(io.StringIO):
    def __init__(self, text, recorder):
        super().__init__(text)
        self.recorder = recorder
        self.buffer = io.BytesIO(text.encode("utf-8"))      # for sys.stdin.buffer

    def echo(self, text):
        if text:                # show the Enter key too, as a terminal does
            self.recorder.add_output("typed", text.removesuffix("\n") + "\n")
        return text

    def readline(self, *size):
        return self.echo(super().readline(*size))

    def read(self, *size):
        return self.echo(super().read(*size))


# ---------- start ----------

def main(program, stdin, steps, limit):
    # If the server dies, nobody is left to kill us. Then we stop by ourselves.
    faulthandler.dump_traceback_later(TIME_LIMIT + 1, exit=True)
    with open(program, encoding="utf-8", newline="") as f:
        source = f.read()
    try:
        tree = ast.parse(source, USER)
        code = compile(source, USER, "exec", dont_inherit=True)
    except (SyntaxError, ValueError) as e:
        with open(steps, "w", encoding="utf-8") as f:
            f.write(json.dumps({"end": {"kind": "syntax", "type": type(e).__name__,
                                        "message": getattr(e, "msg", str(e)),
                                        "line": getattr(e, "lineno", 1) or 1}}) + "\n")
        return

    recorder = Recorder(tree, steps, limit)
    if not tree.body:           # only comments or empty lines
        return recorder.finish(None)
    with open(stdin, encoding="utf-8") as f:
        sys.stdin = Input(f.read(), recorder)
    sys.stdout = sys.stderr = io.TextIOWrapper(Screen(recorder), encoding="utf-8", newline="\n", write_through=True)
    sys.argv = ["program.py"]
    sys.path[0] = ""            # `import tracer` in the user's code must not find this file
    module = types.ModuleType("__main__")       # dataclasses and pickle look for it here
    sys.modules["__main__"] = module
    sys.setrecursionlimit(REAL_LIMIT)

    error = None
    sys.settrace(recorder.on_call)
    try:
        exec(code, module.__dict__)
    except BaseException as e:
        error = e
    finally:
        sys.settrace(None)
    recorder.finish(error)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]))
