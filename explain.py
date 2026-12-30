"""Adds one true sentence to every recorded step.

It reads the saved values and the code. It never runs the user's code.
A sentence that works out a sum or a test must give the same result that Python
recorded. If it does not, or if no rule fits, the sentence says only which line ran.

All sentences are in this file, so a second language can be added here.
"""
import ast
import builtins
import json
import logging
import operator

from tracer import scalar

LONG = 60       # longer code or values are left out of a sentence
KINDS = {"dict": "dictionary"}


class Unknown(Exception):
    """The value cannot be worked out from the saved step."""


class Missing(Unknown):
    """The name, key or field does not exist in the saved step."""


# ---------- reading values from a saved step ----------

MATH = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}
COMPARE = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
           ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}


def is_ref(value):
    return isinstance(value, dict) and "ref" in value


def plain(value):
    """A saved simple value as a real Python value."""
    if not isinstance(value, dict):
        return value
    try:
        return ast.literal_eval(value["num"])
    except (KeyError, ValueError, SyntaxError):
        raise Unknown from None


def same(a, b):
    """Equal and of the same type, so that 1 and True are different."""
    return json.dumps(a) == json.dumps(b)


class View:
    """One saved step, seen from one of its frames."""

    def __init__(self, step, frame_id, calls=()):
        self.step, self.heap = step, step["heap"]
        self.frame = next((f for f in step["frames"] if f["id"] == frame_id), None)
        if self.frame is None:
            raise Unknown
        self.calls = dict(calls)        # Call node -> value it gave back

    def names(self):
        first = self.step["frames"][0]
        return {**(first["locals"] if first["id"] == "f1" else {}), **self.frame["locals"]}

    def is_builtin(self, node, name):
        return isinstance(node, ast.Name) and node.id == name and name not in self.names()

    def entry(self, value):
        if not is_ref(value) or value["ref"] not in self.heap:
            raise Unknown
        return self.heap[value["ref"]]

    def get(self, node):
        method = getattr(self, "get_" + type(node).__name__, None)
        if method is None:
            raise Unknown
        return method(node)

    def get_Constant(self, node):
        value = scalar(node.value)
        if value is None and node.value is not None:
            raise Unknown
        return value

    def get_Name(self, node):
        names = self.names()
        if node.id not in names:
            raise Missing
        return names[node.id]

    def get_Attribute(self, node):
        entry = self.entry(self.get(node.value))
        for name, value in entry.get("fields", []):
            if name == node.attr:
                return value
        raise Missing if "fields" in entry and "more" not in entry else Unknown

    def get_Subscript(self, node):
        return self.item(self.get(node.value), self.key(node.slice))

    def key(self, node):
        if isinstance(node, ast.Tuple):
            return {"num": repr(tuple(plain(self.get(e)) for e in node.elts))}
        return self.get(node)

    def item(self, box, key):
        if isinstance(box, str):
            items, more = box, 0
        else:
            entry = self.entry(box)
            if "rows" in entry:
                for k, value in entry["rows"]:
                    if same(k, key):
                        return value
                raise Unknown if "more" in entry or is_ref(key) else Missing
            if "items" not in entry or "set" in entry["type"]:
                raise Unknown
            items, more = entry["items"], entry.get("more", 0)
        if type(key) is not int:
            raise Unknown
        size = len(items) + more
        place = key + size if key < 0 else key
        if not 0 <= place < size:
            raise Missing
        if place >= len(items):
            raise Unknown
        return items[place]

    def size(self, value):
        if isinstance(value, str):
            return len(value)
        entry = self.entry(value)
        if "fields" in entry:
            raise Unknown
        return len(entry.get("items", entry.get("rows"))) + entry.get("more", 0)

    def get_BinOp(self, node):
        a, b = plain(self.get(node.left)), plain(self.get(node.right))
        if type(node.op) not in MATH or type(a) is not type(b) and str in (type(a), type(b)):
            raise Unknown
        return self.simple(lambda: MATH[type(node.op)](a, b))

    def get_UnaryOp(self, node):
        if isinstance(node.op, ast.Not):
            return not self.truth(self.get(node.operand))
        if isinstance(node.op, ast.USub):
            return self.simple(lambda: -plain(self.get(node.operand)))
        raise Unknown

    def get_BoolOp(self, node):
        stop_at = isinstance(node.op, ast.Or)
        for part in node.values:
            value = self.get(part)
            if self.truth(value) == stop_at:
                break
        return value

    def get_Compare(self, node):
        left = self.get(node.left)
        for op, right_node in zip(node.ops, node.comparators):
            right = self.get(right_node)
            if not self.compare(op, left, right):
                return False
            left = right
        return True

    def compare(self, op, a, b):
        if isinstance(op, (ast.Is, ast.IsNot)):
            if a is not None and b is not None and not (is_ref(a) and is_ref(b)):
                raise Unknown
            return same(a, b) == isinstance(op, ast.Is)
        if isinstance(op, (ast.In, ast.NotIn)):
            return self.contains(b, a) == isinstance(op, ast.In)
        return self.simple(lambda: COMPARE[type(op)](plain(a), plain(b)))

    def contains(self, box, value):
        if isinstance(box, str) and isinstance(value, str):
            return value in box
        entry = self.entry(box)
        inside = entry["items"] if "items" in entry else [k for k, _ in entry.get("rows", [])]
        if any(same(v, value) for v in inside):
            return True
        if "fields" in entry or "more" in entry or is_ref(value) or any(map(is_ref, inside)):
            raise Unknown
        return plain(value) in [plain(v) for v in inside]

    def get_Call(self, node):
        if node in self.calls:
            return self.calls[node]
        if self.is_builtin(node.func, "len") and len(node.args) == 1:
            return self.size(self.get(node.args[0]))
        raise Unknown

    def truth(self, value):
        if is_ref(value):
            if "fields" in self.entry(value):
                raise Unknown           # the class can have its own __bool__
            return self.size(value) > 0
        return bool(plain(value))

    @staticmethod
    def simple(work):
        try:
            value = work()
        except (ArithmeticError, TypeError, ValueError, MemoryError):
            raise Unknown from None
        saved = scalar(value)
        if saved is None:
            raise Unknown
        return saved

    # --- values as text ---

    def say(self, value):
        """A value inside a sentence."""
        if is_ref(value):
            entry = self.entry(value)
            if "fields" in entry:
                return a_or_an(entry["type"]) + " object"
            try:
                text = self.inside(value)
                if len(text) <= LONG:
                    return text
            except Unknown:
                pass
            size = self.size(value)
            return f"{a_or_an(kind(entry))} with {count(size, 'item')}"
        if isinstance(value, dict):
            word = value.get("word")
            return value["num"] if word is None else word if word[0] == '"' else a_or_an(word)
        return json.dumps(value, ensure_ascii=False) if isinstance(value, str) else str(value)

    def inside(self, value):
        """A list or dictionary the way Python prints it. Only simple values can be inside."""
        if not is_ref(value):
            if isinstance(value, dict) and "word" in value:
                raise Unknown
            return value["num"] if isinstance(value, dict) else repr(value)
        entry = self.entry(value)
        if "more" in entry or entry["type"] not in ("list", "tuple", "set", "dict"):
            raise Unknown
        if "rows" in entry:
            return "{" + ", ".join(f"{self.inside(k)}: {self.flat(v)}" for k, v in entry["rows"]) + "}"
        items = ", ".join(map(self.flat, entry["items"]))
        if entry["type"] == "tuple":
            return f"({items},)" if len(entry["items"]) == 1 else f"({items})"
        if entry["type"] == "set":
            return "{" + items + "}" if items else "set()"
        return f"[{items}]"

    def flat(self, value):
        if is_ref(value) and any(map(is_ref, self.entry(value).get("items", [{"ref": 0}]))):
            raise Unknown               # two levels are enough, and a list can contain itself
        return self.inside(value)

    def filled(self, node):
        """The code with values in place of names: `n * 2` becomes 4 * 2."""
        view = self

        class Fill(ast.NodeTransformer):
            def leaf(self, node):
                value = view.get(node)
                text = view.inside(value) if is_ref(value) else view.say(value)
                return ast.Name(id=text)
            visit_Name = visit_Attribute = visit_Subscript = visit_Call = leaf

        # Parse a copy, because the transformer changes the tree.
        copy = ast.parse(ast.unparse(node), mode="eval").body
        for old, new in zip(calls_in(node), calls_in(copy)):
            if old in self.calls:
                self.calls[new] = self.calls[old]
        text = ast.unparse(Fill().visit(copy))
        if len(text) > LONG:
            raise Unknown
        return text


def kind(entry):
    return KINDS.get(entry["type"], entry["type"])


def a_or_an(word):
    vowels = "aefhilmnorsx" if len(word) == 1 else "aeio"       # "an N", but "a Node"
    return ("an " if word[0].lower() in vowels else "a ") + word


def count(n, word):
    return f"{n:,} {word}" + ("" if n == 1 else "s")


def join(words):
    words = list(words)
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def first_local(frame):
    """In __init__ this is the new object, whatever the program calls it."""
    return next(iter(frame["locals"].values()), None)


def is_leaf(node):
    return isinstance(node, (ast.Name, ast.Attribute, ast.Subscript))


def root(node):
    while isinstance(node, (ast.Attribute, ast.Subscript)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def calls_in(node):
    """Every call in the order Python finishes them."""
    found = []
    for child in ast.iter_child_nodes(node):
        found += calls_in(child)
    return found + [node] if isinstance(node, ast.Call) else found


# ---------- what changed since the step before ----------

class Changes:
    """Compares each step with the last time the same box was seen."""

    def __init__(self):
        self.locals, self.heap = {}, {}

    def next(self, step):
        changed = {}
        for frame in step["frames"]:
            old = self.locals.get(frame["id"], {})
            self.compare(changed, frame["id"], old, frame["locals"])
            self.locals[frame["id"]] = frame["locals"]
        for name, entry in step["heap"].items():
            old = self.heap.get(name)
            if old is None:
                changed[name] = []
            elif old != entry or same(old, entry) is False:
                self.compare_entry(changed, name, old, entry)
            self.heap[name] = entry
        return changed

    @staticmethod
    def compare(changed, box, old, new):
        for key, value in new.items():
            if key not in old:
                changed[f"{box}.{key}"] = []
            elif not same(old[key], value):
                changed[f"{box}.{key}"] = [old[key]]

    def compare_entry(self, changed, name, old, new):
        if "items" in new and "set" in new["type"]:
            before = [json.dumps(v) for v in old["items"]]
            for i, value in enumerate(new["items"]):
                if json.dumps(value) not in before:
                    changed[f"{name}.{i}"] = []
        else:
            self.compare(changed, name, self.parts(old), self.parts(new))

    @staticmethod
    def parts(entry):
        if "items" in entry:
            return dict(enumerate(entry["items"]))
        if "rows" in entry:
            return {json.dumps(k, ensure_ascii=False, separators=(",", ":")): v for k, v in entry["rows"]}
        return dict(entry["fields"])


# ---------- the sentences ----------

class Explainer:
    def __init__(self, code, output):
        tree = ast.parse(code)
        self.nodes = {}         # line -> statements that start there, outer one first
        self.functions = []
        for node in ast.walk(tree):
            if isinstance(node, ast.match_case):
                self.nodes.setdefault(node.pattern.lineno, []).append(node)
            elif isinstance(node, (ast.stmt, ast.ExceptHandler)):
                self.nodes.setdefault(node.lineno, []).append(node)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                self.functions.append(node)
        self.output = {}        # step -> what was printed or typed during it
        for part in output:
            self.output.setdefault(part["step"], []).append(part)
        self.calls = {}         # frame id -> "fact(n=4)"
        self.gave = {}          # frame id -> [(function, value)] for the line it is on
        self.paused = set()     # frame ids that have used yield

    def explain(self, i, before, now):
        """The sentence for step `now`: what happened since step `before`."""
        self.i, self.before, self.now = i, before, now
        top = now["frames"][-1]
        self.opened = top["id"] not in self.calls
        if self.opened:
            self.calls[top["id"]] = self.call_text(top)
        if before is None:
            return "Nothing has run yet. The yellow line runs first."
        after_return = before["event"] == "return"
        frames = before["frames"][:-1] if after_return else before["frames"]
        self.fid = frames[-1]["id"] if frames else None
        self.line = before["line"]
        nodes = self.nodes.get(self.line, [])
        self.node = nodes[0] if len(nodes) == 1 else None
        self.call_back = ""
        if after_return and not before.get("yields") and before["returns"] is not None:
            view = View(before, before["frames"][-1]["id"])
            self.call_back = f"The call gave back {view.say(before['returns'])}. "
        try:
            return self.sentence(nodes)
        except Unknown:
            return f"{self.call_back}Line {self.line} ran."
        finally:
            self.remember_calls()

    def remember_calls(self):
        now, top = self.now, self.now["frames"][-1]
        if now["event"] == "line":
            self.gave[top["id"]] = []
        elif now["event"] == "return" and len(now["frames"]) > 1:
            if now.get("yields"):
                self.paused.add(top["id"])
                return
            name, value = top["func"].split(".")[-1], now["returns"]
            if name == "__init__":
                name, value = top["func"].split(".")[-2], first_local(top)
            self.gave.setdefault(now["frames"][-2]["id"], []).append((name, value))

    def sentence(self, nodes):
        now, event = self.now, self.now["event"]
        if "caught" in now:
            error = now["caught"]
            text = f"{error['type']}: {error['message']}" if error["message"] else error["type"]
            return f"Line {error['line']} fails with {text[:120]}. Python jumps to line {now['line']}."
        if event == "exception":
            return self.failure()
        if self.opened:
            return self.opening()
        if event == "return":
            return self.returning()
        top = now["frames"][-1]["id"]
        if top != self.fid:
            if top in self.paused:
                return f"Line {self.line} asks {self.calls[top]} for the next value. It goes on from where it paused."
            raise Unknown
        return self.statement(nodes)

    def views(self, node=None):
        """The values before and after the line. Calls inside `node` get the values they gave back."""
        gave, calls = self.gave.get(self.fid, []), {}
        if node is not None and gave:
            names = {name for name, _ in gave}
            asked = [(getattr(c.func, "id", getattr(c.func, "attr", None)), c) for c in calls_in(node)]
            asked = [(name, c) for name, c in asked if name in names]
            if [name for name, _ in asked] == [name for name, _ in gave]:
                calls = {c: value for (_, c), (_, value) in zip(asked, gave)}
        return View(self.before, self.fid, calls), View(self.now, self.fid)

    # --- calls ---

    def arguments(self, frame):
        line = frame["line"]
        inside = [f for f in self.functions if f.lineno <= line <= f.end_lineno
                  and (getattr(f, "name", "lambda") == frame["func"].split(".")[-1])]
        if not inside:
            return []
        a = max(inside, key=lambda f: (f.lineno, f.col_offset)).args
        names = [x.arg for x in [*a.posonlyargs, *a.args, a.vararg, *a.kwonlyargs, a.kwarg] if x]
        if frame["func"].endswith(".__init__") or names[:1] in (["self"], ["cls"]):
            names = names[1:]
        return [(n, frame["locals"][n]) for n in names if n in frame["locals"]]

    def call_text(self, frame):
        view, parts = View(self.now, frame["id"]), []
        for name, value in self.arguments(frame):
            parts.append(f"{name}={view.say(value)}")
        text = ", ".join(parts)
        return f"{frame['func']}({text if len(text) <= LONG else '…'})"

    def opening(self):
        top, line = self.now["frames"][-1], self.line
        me = first_local(top)
        if top["func"].endswith(".__init__") and is_ref(me) and self.now["changed"].get(me["ref"]) == []:
            view = View(self.now, top["id"])
            given = [f"{n} = {view.say(v)}" for n, v in self.arguments(top)]
            text = f"Line {line} makes a new {view.entry(me)['type']} object. __init__ runs to set it up"
            return f"{self.call_back}{text}{', with ' + join(given) if given else ''}."
        then = f"{self.call_back}Then line" if self.call_back else "Line"
        return f"{then} {line} calls {self.calls[top['id']]}. A new box opens, and line {line} waits."

    def returning(self):
        now = self.now
        top = now["frames"][-1]
        who, view = self.calls[top["id"]], View(now, top["id"])
        where = f" to line {now['line']}" if now["line"] else ""
        value = view.say(now["returns"])
        if now.get("yields"):
            return f"{who} gives {value}{where}, and pauses here."
        if top["id"] != self.fid:
            if top["id"] in self.paused:
                return f"Line {self.line} asks {who} for the next value. There are no more, so it ends."
            raise Unknown
        result = f"{who} returns {value}{where}."
        node = self.node
        if node is None or top["func"].endswith("lambda"):
            return self.call_back + result
        if isinstance(node, ast.Return):
            reason = node.value and self.reason(node.value, now["returns"])
            return f"{self.call_back}{reason}, so {result}" if reason else self.call_back + result
        try:
            first = self.statement([node])
        except Unknown:
            first = f"{self.call_back}Line {self.line} ran."
        if top["func"].endswith(".__init__"):
            return f"{first} __init__ is finished, so line {now['line']} goes on."
        if now["returns"] is None:
            return f"{first} {who} has no more lines, so it returns None{where}."
        return f"{first} {result}"

    def reason(self, node, result):
        """`n * 2` is 4 * 2. Or None, if this cannot be shown and checked."""
        code = ast.unparse(node)
        if is_leaf(node) or isinstance(node, (ast.Constant, ast.Call)) or len(code) > LONG:
            return None
        old, _ = self.views(node)
        try:
            if not same(old.get(node), result):
                return None
            values = old.filled(node)
        except Unknown:
            return None
        return f"`{code}` is {values}" if values != code else None

    # --- statements ---

    def statement(self, nodes):
        if len(nodes) != 1:
            return self.one_line_if(nodes)
        method = getattr(self, "on_" + type(nodes[0]).__name__, None)
        if method is None:
            raise Unknown
        return method(nodes[0])

    def one_line_if(self, nodes):
        """`if n < 2: return n`. Only the skipped case is certain."""
        if not nodes or not isinstance(nodes[0], ast.If) or nodes[0].orelse:
            raise Unknown
        old, _ = self.views(nodes[0].test)
        if old.truth(old.get(nodes[0].test)):
            raise Unknown
        return f"{self.test(nodes[0].test, False)} So the rest of line {self.line} is skipped."

    def goes_inside(self, node):
        """Did the program go into the body of this if or loop?"""
        line = self.now["line"] if self.now["event"] == "line" else None
        return line is not None and node.body[0].lineno <= line <= node.body[-1].end_lineno

    def test(self, node, truth):
        """The part of the sentence that says why a test was True or False."""
        code = ast.unparse(node)
        code = f"`{code}`" if len(code) <= LONG else "The test"
        plain_text = f"{self.call_back}{code} is {truth}."
        old, _ = self.views(node)
        try:
            value = old.get(node)
            if is_leaf(node) and is_ref(value) and "fields" in old.entry(value):
                return f"{self.call_back}{code} is {old.say(value)}, which counts as {truth}."
            if old.truth(value) != truth:
                return plain_text
            if isinstance(node, ast.Compare) and isinstance(node.ops[0], (ast.Is, ast.IsNot)) \
                    and is_leaf(node.left) and len(node.ops) == 1:
                left = old.say(old.get(node.left))
                return f"{self.call_back}{ast.unparse(node.left)} is {left}, so {code} is {truth}."
            if isinstance(value, bool):
                values = old.filled(node)
                if values in (str(truth), code.strip("`")):
                    return plain_text
                return f"{self.call_back}{code} is {values}, which is {truth}."
            return f"{self.call_back}{code} is {old.say(value)}, which counts as {truth}."
        except Unknown:
            return plain_text

    def on_If(self, node):
        inside = self.goes_inside(node)
        return f"{self.test(node.test, inside)} So line {node.body[0].lineno} will {'run' if inside else 'be skipped'}."

    def on_While(self, node):
        inside = self.goes_inside(node)
        return f"{self.test(node.test, inside)} {'The loop body runs.' if inside else 'The loop ends.'}"

    def on_For(self, node):
        source = ast.unparse(node.iter)
        source = source if len(source) <= LONG else "the loop"
        word = "value" if isinstance(node.iter, ast.Call) else "item"
        if not self.goes_inside(node):
            return f"{source} has no {word}s left, so this loop ends."
        _, new = self.views()
        names = [n for n in ast.walk(node.target) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)]
        if not names:
            raise Unknown
        now = join(self.phrase(new, n.id, new.get(n)) for n in names)
        return f"Line {self.line} takes the next {word} from {source}. Now {now}."

    @staticmethod
    def phrase(view, name, value):
        if is_ref(value):
            entry = view.entry(value)
            return f"{name} points to {view.say(value)}" if "fields" in entry else f"{name} is {view.say(value)}"
        return f"{name} is {view.say(value)}"

    def on_FunctionDef(self, node):
        return f"Line {self.line} makes the function {node.name}. The code inside it does not run yet."

    on_AsyncFunctionDef = on_FunctionDef

    def on_ClassDef(self, node):
        return f"Line {self.line} makes the class {node.name}. No {node.name} object exists yet."

    def on_Import(self, node):
        names = [a.name for a in node.names]
        return f"Line {self.line} loads the {join(names)} module{'s' if len(names) > 1 else ''}."

    def on_ImportFrom(self, node):
        names = join("everything" if a.name == "*" else a.name for a in node.names)
        return f"Line {self.line} takes {names} from the {node.module} module."

    def on_Pass(self, node):
        return "pass does nothing."

    def on_Break(self, node):
        return "break leaves the loop."

    def on_Continue(self, node):
        return "continue skips the rest of the loop body."

    def on_Return(self, node):
        return f"{self.call_back}Line {self.line} is ready to return, but line {self.now['line']} must run first."

    def on_Assert(self, node):
        return f"{self.test(node.test, True)} So the program goes on."

    def on_Try(self, node):
        return "The try block starts. If a line in it fails, Python looks for an except that fits."

    def on_With(self, node):
        return "The with block starts." if self.goes_inside(node) else "The with block is finished."

    def on_ExceptHandler(self, node):
        if not self.goes_inside(node):
            return f"The error does not fit {ast.unparse(node.type)}, so this except block is skipped."
        return f"The error fits {ast.unparse(node.type)}, so this except block runs." if node.type \
            else "This except block runs for any error."

    def on_Match(self, node):
        return f"Line {self.line} compares {ast.unparse(node.subject)[:LONG]} with each case below."

    def on_match_case(self, node):
        code = ast.unparse(node.pattern)[:LONG]
        return f"The value fits `{code}`, so this case runs." if self.goes_inside(node) \
            else f"The value does not fit this case, so it is skipped."

    def on_Delete(self, node):
        names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if len(names) != len(node.targets):
            raise Unknown
        return f"Line {self.line} removes the name{'s' if len(names) > 1 else ''} {join(names)}."

    # --- assignment ---

    def on_AnnAssign(self, node):
        if node.value is None:
            return f"Line {self.line} only names a type for {ast.unparse(node.target)}. Nothing changes."
        return self.assign(node.target, node.value)

    def on_Assign(self, node):
        if len(node.targets) > 1:
            return self.same_value(node.targets)
        target = node.targets[0]
        if isinstance(target, (ast.Tuple, ast.List)):
            return self.unpack(target.elts, node.value)
        return self.assign(target, node.value)

    def same_value(self, targets):
        _, new = self.views()
        if not all(isinstance(t, ast.Name) for t in targets):
            raise Unknown
        names, value = join(t.id for t in targets), new.get(targets[0])
        if any(not same(new.get(t), value) for t in targets):
            raise Unknown
        if is_ref(value):
            return f"{self.call_back}Now {names} point to the same {kind(new.entry(value))}."
        return f"{self.call_back}Now {names} are {new.say(value)}."

    def unpack(self, targets, value):
        old, new = self.views(value)
        if any(isinstance(t, ast.Starred) or not is_leaf(t) for t in targets):
            raise Unknown
        spots = [self.spot(t, old) for t in targets]
        labels, values = zip(*[(label, read(new)) for label, read in spots])
        text = join(self.phrase(new, n, v) for n, v in zip(labels, values))
        if isinstance(value, ast.Tuple) and len(targets) == len(value.elts) == 2 \
                and [ast.unparse(e) for e in value.elts] == [ast.unparse(t) for t in targets][::-1]:
            was = [read(old) for _, read in spots]
            if same(values[0], was[1]) and same(values[1], was[0]) and not any(map(is_ref, was)):
                return f"{old.say(was[0])} and {old.say(was[1])} swap places. Now {text}."
        return f"{self.call_back}Now {text}."

    @staticmethod
    def spot(target, old):
        """The name to print for a target, and how to read it from a step.

        `xs[j]` becomes xs[2], with the j from before the line ran.
        """
        if isinstance(target, ast.Subscript):
            box, key = old.get(target.value), old.key(target.slice)
            return f"{ast.unparse(target.value)}[{old.say(key)}]", lambda view: view.item(box, key)
        if isinstance(target, ast.Attribute):
            box = old.get(target.value)
            field = ast.Attribute(value=ast.Name(id="box"), attr=target.attr)

            def read(view):
                other = View(view.step, view.frame["id"])
                other.names = lambda: {"box": box}
                return other.get(field)
            return ast.unparse(target), read
        return target.id, lambda view: view.get(target)

    def assign(self, target, value):
        old, new = self.views(value)
        label, read = self.spot(target, old)
        result = read(new)
        try:
            was = [read(old)]
        except Missing:
            was = []
        if isinstance(target, ast.Subscript) and "rows" in old.entry(old.get(target.value)):
            text = self.dict_item(target, old, new, was, result)
        elif is_ref(result):
            text = self.points(target, value, label, result, old, new)
        else:
            text = self.becomes(target, value, label, was, result, old, new)
        note = "" if isinstance(target, ast.Name) else self.shared(target.value, old.get(target.value), new)
        return text + note

    def dict_item(self, target, old, new, was, result):
        key, name = old.say(old.key(target.slice)), ast.unparse(target.value)
        if not was:
            return f"{self.call_back}{key} was not in {name}. It is added with the value {new.say(result)}."
        change = f"stays {new.say(result)}" if same(was[0], result) else \
            f"changes from {old.say(was[0])} to {new.say(result)}"
        return f"{self.call_back}{key} is already in {name}. Its value {change}."

    def points(self, target, value, label, result, old, new):
        """The new value is an object, so the target now points to it."""
        entry = new.entry(result)
        word = kind(entry)
        points = f"The name {label} points to it." if isinstance(target, ast.Name) else f"{label} points to it."
        gave = self.gave.get(self.fid, [])
        if isinstance(value, ast.Call) and gave and same(gave[-1][1], result):
            if "fields" in entry and gave[-1][0] == entry["type"]:
                return f"The new {word} is ready. {label} points to it."
            return f"{self.call_back}{points}"
        if is_leaf(value):
            source = ast.unparse(value)
            if not same(old.get(value), result):
                raise Unknown
            if isinstance(target, ast.Name) and root(value) == target.id:
                return f"{label} moves to the {word} that {source} pointed to."
            return f"Line {self.line} does not make a copy. Now {label} and {source} point to the same {word}."
        if self.now["changed"].get(result["ref"]) == []:
            if "fields" in entry:
                return f"Line {self.line} makes a new {word} object. {points}"
            if new.size(result) == 0:
                return f"Line {self.line} makes a new empty {word}. {points}"
            text = new.say(result)
            text = f"a new {word}, {text}" if not text.startswith(("a ", "an ")) else f"a new {text.split(' ', 1)[1]}"
            return f"Line {self.line} makes {text}. {points}"
        return f"Now {label} points to {new.say(result)}."

    def becomes(self, target, value, label, was, result, old, new):
        """The new value is a number, a string or another simple value."""
        text = new.say(result)
        if isinstance(value, ast.Constant) and result is None and isinstance(target, ast.Attribute):
            owner = new.entry(old.get(target.value))["type"]
            end = f", so this {owner} points to nothing" if target.attr == "next" else ""
            return f"{label} is None for now{end}."
        if is_leaf(value):
            source = ast.unparse(value)
            if not same(old.get(value), result):
                raise Unknown
            if result is None:
                verb = "was" if root(value) == root(target) else "is"
                return f"{source} {verb} None, so now {label} is None."
            if isinstance(target, ast.Attribute) and not was:
                return f"{text} is saved in {label}."
            return f"{source} is {text}. Now {label} is {text}."
        reason = self.reason(value, result)
        if reason:
            change = f"changes from {old.say(was[0])} to {text}" if was and not same(was[0], result) else f"is {text}"
            return f"{self.call_back}{reason}. So {label} {change}."
        return f"{self.call_back}{self.source_of(value, result, label, old)}ow {label} is {text}."

    def source_of(self, value, result, label, old):
        """Where a simple value came from. The sentence goes on with "ow n is 4"."""
        known = self.read_input(value) or self.known_call(value, result, old)
        return f"{known} N" if known else "N"

    def read_input(self, value):
        if not any(isinstance(c.func, ast.Name) and c.func.id == "input" for c in calls_in(value)):
            return None
        parts = self.output.get(self.i, [])
        typed = [p["text"] for p in parts if p["kind"] == "typed"]
        shown = "".join(p["text"] for p in parts if p["kind"] == "print")
        if len(typed) != 1:
            return None
        said = f"showed {json.dumps(shown, ensure_ascii=False)} and " if shown else ""
        return f"input() {said}read {json.dumps(typed[0].rstrip(chr(10)), ensure_ascii=False)} from your input."

    def known_call(self, value, result, old):
        if not isinstance(value, ast.Call):
            return None
        try:
            func, args = value.func, value.args
            if len(args) == 1 and is_leaf(args[0]) and not value.keywords:
                name, box = ast.unparse(args[0]), old.get(args[0])
                if old.is_builtin(func, "len") and same(old.size(box), result):
                    return f"{name} has {count(result, 'letter' if isinstance(box, str) else 'item')}."
                if old.is_builtin(func, "sum") and "items" in old.entry(box):
                    return f"sum({name}) adds the items of {old.say(box)}."
            if isinstance(func, ast.Attribute) and func.attr in ("pop", "popleft") and not args:
                items = old.entry(old.get(func.value))
                place = 0 if func.attr == "popleft" else -1
                if "more" not in items and same(items["items"][place], result):
                    side = "front" if place == 0 else "end"
                    return f"Line {self.line} takes {old.say(result)} from the {side} of {ast.unparse(func.value)}."
        except (Unknown, KeyError, IndexError):
            pass
        return None

    def on_AugAssign(self, node):
        old, new = self.views(node.value)
        label, read = self.spot(node.target, old)
        was, result = read(old), read(new)
        note = "" if isinstance(node.target, ast.Name) else \
            self.shared(node.target.value, old.get(node.target.value), new)
        if is_ref(result):
            if not is_ref(was) or was != result:
                return f"Line {self.line} makes a new {kind(new.entry(result))} for {label}: {new.say(result)}.{note}"
            return f"Line {self.line} adds to the {kind(new.entry(result))}. It is now {new.say(result)}." \
                + self.shared(node.target, result, new)
        change = f"{label} stays {new.say(result)}" if same(was, result) else \
            f"{label} changes from {old.say(was)} to {new.say(result)}"
        does = self.math_words(node, label, was, result, old)
        return f"{self.call_back}Line {self.line} {does}. {change}.{note}"

    @staticmethod
    def math_words(node, label, was, result, old):
        words = {ast.Add: "adds {v} to {t}", ast.Sub: "takes {v} away from {t}", ast.Mult: "multiplies {t} by {v}",
                 ast.Div: "divides {t} by {v}"}
        try:
            amount = old.get(node.value)
            a, b = plain(was), plain(amount)
            if same(old.simple(lambda: MATH[type(node.op)](a, b)), result):
                return words[type(node.op)].format(v=old.say(amount), t=label)
        except (Unknown, KeyError):
            pass
        return f"updates {label}"

    def shared(self, node, box, view):
        """ This also changes a, because a and b are the same list."""
        if not is_leaf(node) or root(node) == "self":
            return ""
        name, others = ast.unparse(node), []
        for frame in view.step["frames"]:
            for other, value in frame["locals"].items():
                if other == "self" or not same(value, box) or other in others:
                    continue
                if other == name and frame["id"] != view.frame["id"]:
                    return f" This also changes {name} in {frame['func']}, because both names point to the same object."
                if other != name:
                    others.append(other)
        if not others:
            return ""
        return f" This also changes {join(others)}, because {join([*others, name])} are the same {kind(view.entry(box))}."

    # --- a line that is only a call ---

    def on_Expr(self, node):
        call = node.value
        if not isinstance(call, ast.Call):
            raise Unknown
        old, new = self.views(call)
        if old.is_builtin(call.func, "print"):
            text = "".join(p["text"] for p in self.output.get(self.i, []) if p["kind"] == "print")
            text = text[:-1] if text.endswith("\n") else text
            if not text:
                return f"{self.call_back}print writes an empty line to the output."
            if "\n" in text or len(text) > LONG:
                return f"{self.call_back}print writes to the output."
            return f"{self.call_back}print writes {text} to the output."
        gave = self.gave.get(self.fid, [])
        if gave and gave[-1][0] == getattr(call.func, "id", getattr(call.func, "attr", None)):
            if gave[-1][1] is None or not self.call_back:
                return f"The call is finished, so line {self.line} is done."
            return f"{self.call_back}Line {self.line} does not save it."
        if isinstance(call.func, ast.Attribute):
            return self.method(call, old, new)
        raise Unknown

    def method(self, call, old, new):
        base, name = call.func.value, call.func.attr
        box = old.get(base)
        was, entry = old.entry(box), new.entry(box)
        if "fields" in was:
            raise Unknown
        word, start = kind(entry), f"{self.call_back}Line {self.line}"
        if was == entry:
            if name == "add" and len(call.args) == 1 and old.contains(box, old.get(call.args[0])):
                return f"{old.say(old.get(call.args[0]))} is already in the {word}, so nothing changes."
            raise Unknown
        note = self.shared(base, box, new)
        items = entry.get("items", [])
        if name == "append" and "more" not in entry:
            return f"{start} adds {new.say(items[-1])} to the end of the {word}.{note}"
        if name == "appendleft":
            return f"{start} adds {new.say(items[0])} to the front of the {word}.{note}"
        if name == "add" and len(call.args) == 1:
            return f"{start} adds {new.say(old.get(call.args[0]))} to the {word}.{note}"
        does = {"sort": "sorts", "reverse": "turns around"}.get(name, "changes")
        return f"{start} {does} the {word}. It is now {new.say(box)}.{note}"

    # --- errors ---

    def failure(self):
        line, end = self.now["line"], self.end
        top = self.now["frames"][-1]
        node = self.nodes.get(line, [None])[-1]
        view = View(self.now, top["id"])
        error = end.get("type")
        if error == "RecursionError":
            return "Too many calls are open, and each one waits for the next. Python stops here."
        if error == "EOFError":
            return f"Line {line} asks for input, but your input has no lines left."
        for part in ast.walk(node) if node else []:
            try:
                text = self.cause(error, part, view, line)
            except Unknown:
                continue
            if text:
                return text
        return f"Python stopped at line {line} because of this error."

    def cause(self, error, part, view, line):
        if error == "ZeroDivisionError" and isinstance(part, ast.BinOp) \
                and isinstance(part.op, (ast.Div, ast.FloorDiv, ast.Mod)) and plain(view.get(part.right)) == 0:
            text = f"`{ast.unparse(part)}` is {view.filled(part)}. Python cannot divide by zero."
            if isinstance(part.right, ast.Call):
                text += f" {ast.unparse(part.right)} is 0 because {ast.unparse(part.right.args[0])} is empty."
            return text
        if error == "NameError" and isinstance(part, ast.Name) and isinstance(part.ctx, ast.Load) \
                and part.id not in view.names() and not hasattr(builtins, part.id):
            return f"Line {line} uses the name {part.id}, but nothing has that name yet."
        if error in ("IndexError", "KeyError") and isinstance(part, ast.Subscript):
            box, key, name = view.get(part.value), view.key(part.slice), ast.unparse(part.value)
            try:
                view.item(box, key)
            except Missing:
                if error == "KeyError":
                    return f"Line {line} asks for the key {view.say(key)}, but {name} does not have it."
                size = view.size(box)
                last = f"the last index is {size - 1}" if size else "it has no index at all"
                return f"Line {line} asks for {name}[{view.say(key)}]. {name} has {count(size, 'item')}, so {last}."
        return None


def ask_kind(explainer, step, after):
    """Guess mode asks a question before an if, a loop, a call or a return."""
    if step["event"] != "line":
        return None
    known = {f["id"] for f in step["frames"]}
    if after and after["event"] == "line" and after["frames"][-1]["id"] not in known:
        return "call"
    node = explainer.nodes.get(step["line"], [None])[0]
    kinds = {ast.If: "if", ast.For: "loop", ast.While: "loop", ast.Return: "return"}
    return kinds.get(type(node))


def add_explanations(code, steps, output, end):
    """Adds ran, changed, ask and explain to every step."""
    if not steps:
        return
    explainer, changes = Explainer(code, output), Changes()
    explainer.end = end
    before = None
    for i, step in enumerate(steps):
        changed = changes.next(step)
        step["changed"] = changed
        try:
            step["explain"] = explainer.explain(i, before, step)
        except Exception:       # a bug here must not hide the recorded steps
            logging.exception("No sentence for step %s", i)
            step["explain"] = f"Line {before['line']} ran." if before else ""
        if before is None:
            del step["changed"]
        else:
            step["ran"] = before["line"]
        ask = ask_kind(explainer, step, steps[i + 1] if i + 1 < len(steps) else None)
        if ask:
            step["ask"] = ask
        before = step
