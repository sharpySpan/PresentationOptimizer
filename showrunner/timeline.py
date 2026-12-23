"""Animations (builds) and slide transitions, read from a .pptx. Keynote writes its builds the same way when it
exports to PowerPoint, so this covers both.

read()     the slide's timing tree -> steps. One step = one press of Next (or it starts by itself).
resolve()  what a step does to one layer, as plain numbers over time ("tracks") the show can play:
             show 0/1, opacity 0-1, x/y shift (fraction of the slide), sx/sy scale, rot degrees,
             cut [left, top, right, bottom] fraction hidden (wipes)
state()    how a layer looks after some steps, at a given moment.

Effects we don't draw exactly (blinds, checkerboard, wheel, ...) become a fade of the same length: the right
thing appears at the right moment.
"""
from __future__ import annotations

import ast
import math
import operator
import re
from dataclasses import dataclass, field

P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P14 = "{http://schemas.microsoft.com/office/powerpoint/2010/main}"
FOREVER = 0  # track["rep"]: 0 = repeats until the slide changes


@dataclass
class Behaviour:
    kind: str                       # "set" / "anim" / "fx" / "motion" / "scale" / "rot"
    spid: str
    para: tuple[int, int] | None    # paragraphs st..end of the shape's text, None = the whole shape
    background: bool                # only the shape itself, not its text
    at: float                       # seconds after the step starts
    dur: float
    accel: float = 0.0
    decel: float = 0.0
    back: bool = False              # plays backwards again afterwards (Auto-reverse)
    repeat: float = 1.0             # FOREVER = until the slide changes
    data: dict = field(default_factory=dict)


@dataclass
class Step:
    auto: bool                                  # starts by itself (after the slide appears), no click
    behaviours: list[Behaviour] = field(default_factory=list)
    media: list[tuple[str, str, float]] = field(default_factory=list)  # (shape id, "play"/"pause"/..., at)


def _ms(value) -> float | None:
    try:
        return float(value) / 1000
    except (TypeError, ValueError):
        return None  # 'indefinite' or missing


def _pct(value) -> float:
    try:
        text = str(value or 0)
        return float(text[:-1]) / 100 if text.endswith("%") else float(text) / 100_000
    except ValueError:
        return 0.0


def _delay(ctn) -> float:
    return sum(_ms(c.get("delay")) or 0.0 for c in ctn.findall(f"{P}stCondLst/{P}cond"))


def begins_itself(outer_ctn) -> bool:
    conds = outer_ctn.findall(f"{P}stCondLst/{P}cond")
    return any(c.get("evt") == "onBegin" or _ms(c.get("delay")) is not None for c in conds)


def outer_steps(seq_ctn) -> list:
    """The cTn of every step (click) in a sequence."""
    children = seq_ctn.find(f"{P}childTnLst")
    return [ctn for par in (children if children is not None else ()) if (ctn := par.find(f"{P}cTn")) is not None]


def read(slide) -> list[Step]:
    timing = slide.find(f"{P}timing")
    if timing is None:
        return []
    steps = []
    main = next((c for c in timing.iter(f"{P}cTn") if c.get("nodeType") == "mainSeq"), None)
    if main is not None:
        for outer in outer_steps(main):
            steps.append(_step(outer, begins_itself(outer)))
    # Effects on a trigger ("On Click of" some shape): the presenter holds a clicker, not a mouse on the beamer,
    # so they come after the normal clicks. A video's own click-to-play trigger is handled with the videos.
    for seq in timing.iter(f"{P}cTn"):
        if seq.get("nodeType") == "interactiveSeq":
            for outer in outer_steps(seq):
                step = _step(outer, False)
                if step.behaviours:
                    step.media = []
                    steps.append(step)
    return steps


_TAGS = {"set": "set", "anim": "anim", "animEffect": "fx", "animMotion": "motion", "animScale": "scale",
         "animRot": "rot", "cmd": "cmd"}


def _step(outer, auto: bool) -> Step:
    step = Step(auto)

    def walk(ctn, start: float, effect):
        if ctn.get("presetClass"):
            effect = ctn
        children = ctn.find(f"{P}childTnLst")
        for node in children if children is not None else ():
            tag = node.tag.rsplit("}", 1)[-1]
            if tag in ("par", "seq", "excl"):
                inner = node.find(f"{P}cTn")
                if inner is not None:
                    walk(inner, start + _delay(inner), effect)
            elif tag in _TAGS:
                _behaviour(step, node, _TAGS[tag], start, effect)

    walk(outer, 0.0, None)  # The outer step's own delay is 'indefinite' (waiting for the click) or 0.
    return step


def _behaviour(step: Step, node, kind: str, start: float, effect):
    ctn = node.find(f"{P}cBhvr/{P}cTn")
    target = node.find(f"{P}cBhvr/{P}tgtEl/{P}spTgt")
    if ctn is None or target is None:
        return
    at = start + _delay(ctn)
    spid = target.get("spid")
    if kind == "cmd":
        command = node.get("cmd") or ""
        name = {"playFrom": "play", "togglePause": "toggle", "pause": "pause", "stop": "stop"}.get(
            command.split("(")[0])
        if name:
            step.media.append((spid, name, at))
        return
    prg = target.find(f"{P}txEl/{P}pRg")
    para = (int(prg.get("st", 0)), int(prg.get("end", 0))) if prg is not None else None
    names = [n.text or "" for n in node.iterfind(f"{P}cBhvr/{P}attrNameLst/{P}attrName")]
    both = [c for c in (ctn, effect) if c is not None]  # speed settings sit on the effect or on its parts

    def pick(name):
        return next((c.get(name) for c in both if c.get(name)), None)

    repeat = pick("repeatCount")
    b = Behaviour(kind, spid, para, target.find(f"{P}bg") is not None, at, _ms(ctn.get("dur")) or 0.0,
                  _pct(pick("accel")), _pct(pick("decel")), pick("autoRev") in ("1", "true"),
                  FOREVER if repeat == "indefinite" else max(1.0, _ms(repeat) or 1.0))
    if kind == "set":
        value = node.find(f"{P}to/{P}strVal")
        value = value if value is not None else node.find(f"{P}to/{P}fltVal")
        b.data = {"attr": names[0] if names else "", "to": value.get("val") if value is not None else ""}
    elif kind == "anim":
        points = []
        for tav in node.iterfind(f"{P}tavLst/{P}tav"):
            value = next((v for v in tav.iterfind(f"{P}val/*") if v.get("val") is not None), None)
            if value is not None:
                points.append((_pct(tav.get("tm")), value.get("val"), tav.get("fmla") or ""))
        if not points and (node.get("to") or node.get("by")):
            points = [(0.0, node.get("from") or "", ""), (1.0, node.get("to") or "", "")]
        b.data = {"attr": names[0] if names else "", "points": points, "discrete": node.get("calcmode") == "discrete"}
    elif kind == "fx":
        b.data = {"filter": node.get("filter") or "", "out": node.get("transition") == "out",
                  "props": node.get("prLst") or ""}
    elif kind == "motion":
        b.data = {"path": node.get("path") or ""}
    elif kind == "scale":
        def pair(name):
            e = node.find(f"{P}{name}")
            return (_pct(e.get("x")), _pct(e.get("y"))) if e is not None else None
        b.data = {"by": pair("by"), "from": pair("from"), "to": pair("to")}
    elif kind == "rot":
        b.data = {"by": float(node.get("by") or node.get("to") or 0) / 60_000}
    step.behaviours.append(b)


# --- to numbers ------------------------------------------------------------------

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {"sin": math.sin, "cos": math.cos, "tan": math.tan, "abs": abs, "sqrt": math.sqrt, "min": min, "max": max,
          "exp": math.exp, "ln": math.log}


def evaluate(text: str, names: dict[str, float]) -> float | None:
    """PowerPoint's little formulas: '#ppt_x-#ppt_w/2', '1+#ppt_h/2', '#ppt_w*sin(2.5*pi*$)'. None if it isn't one."""
    source = re.sub(r"#?\b(ppt_[xywhr])\b", r"\1", str(text)).replace("$", " t_ ").replace("^", "**").strip()

    def value(node):
        if isinstance(node, ast.Expression):
            return value(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.Name):
            return names[node.id]
        if isinstance(node, ast.BinOp):
            return _OPS[type(node.op)](value(node.left), value(node.right))
        if isinstance(node, ast.UnaryOp):
            return _OPS[type(node.op)](value(node.operand))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            return _FUNCS[node.func.id](*(value(a) for a in node.args))
        raise ValueError("not a formula")

    try:
        result = value(ast.parse(source, mode="eval"))
        return float(result) if math.isfinite(result) else None
    except (SyntaxError, ValueError, KeyError, TypeError, ZeroDivisionError, OverflowError, RecursionError):
        return None


def path_points(path: str) -> list[tuple[float, float, float]]:
    """A motion path ('M 0 0 L 0.25 0 E') -> [(time 0-1, dx, dy)] at an even speed."""
    tokens = re.findall(r"[A-Za-z]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", path)
    points: list[tuple[float, float]] = []
    x = y = sx = sy = 0.0
    i, command = 0, ""

    def take(n):
        nonlocal i
        values = [float(v) for v in tokens[i:i + n]]
        if len(values) < n:
            raise ValueError("path ends early")
        i += n
        return values

    try:
        while i < len(tokens):
            if tokens[i].isalpha():
                command = tokens[i]
                i += 1
                if command in "Ee":
                    break
                if command in "Zz":
                    x, y = sx, sy
                    points.append((x, y))
                    continue
            ox, oy = (x, y) if command.islower() else (0.0, 0.0)
            if command in "Mm":
                a, b = take(2)
                x, y = sx, sy = ox + a, oy + b
                points.append((x, y))
            elif command in "Ll":
                a, b = take(2)
                x, y = ox + a, oy + b
                points.append((x, y))
            elif command in "Cc":
                c = take(6)
                x1, y1, x2, y2, x3, y3 = (v + (ox if n % 2 == 0 else oy) for n, v in enumerate(c))
                for step in range(1, 13):
                    t = step / 12
                    u = 1 - t
                    points.append((u**3 * x + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t**3 * x3,
                                   u**3 * y + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t**3 * y3))
                x, y = x3, y3
            else:
                raise ValueError("unknown command")
    except ValueError:
        return []
    if len(points) < 2:
        return []
    lengths = [0.0]
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        lengths.append(lengths[-1] + math.hypot(bx - ax, by - ay))
    total = lengths[-1] or 1.0
    return [(length / total, px, py) for length, (px, py) in zip(lengths, points)]


_CUT_FROM = {"left": 2, "right": 0, "up": 3, "down": 1}  # wipe(left) starts at the left: the right side is cut off
_SIDES = {"fromleft": "left", "fromright": "right", "fromtop": "up", "frombottom": "down"}


def _fx_track(b: Behaviour) -> dict:
    name = b.data["filter"].split(";")[0].strip().lower()
    m = re.match(r"(\w+)\s*(?:\((\w+)\))?", name)
    base, option = (m.group(1), m.group(2) or "") if m else ("fade", "")
    if base == "image":  # Emphasis > Transparency
        opacity = re.search(r"opacity:\s*([\d.]+)", b.data["props"])
        return {"p": "opacity", "k": [[0, 1.0], [1, float(opacity.group(1)) if opacity else 1.0]]}
    hidden = None
    side = option if base == "wipe" else _SIDES.get(option, "") if base == "slide" else ""
    if side in _CUT_FROM:
        hidden = [0.0] * 4
        hidden[_CUT_FROM[side]] = 1.0
    elif base == "barn" and option == "outvertical":
        hidden = [0.5, 0.0, 0.5, 0.0]
    elif base == "barn" and option == "outhorizontal":
        hidden = [0.0, 0.5, 0.0, 0.5]
    elif base in ("box", "circle", "diamond", "plus") and option == "out":
        hidden = [0.5] * 4
    if hidden is None:
        keys, prop = [[0, 0.0], [1, 1.0]], "opacity"
    else:
        keys, prop = [[0, hidden], [1, [0.0] * 4]], "cut"
    if b.data["out"]:
        keys = [[0, keys[1][1]], [1, keys[0][1]]]
    return {"p": prop, "k": keys}


def _numbers(b: Behaviour, box) -> list[dict]:
    x, y, w, h = box
    names = {"ppt_x": x + w / 2, "ppt_y": y + h / 2, "ppt_w": w, "ppt_h": h, "ppt_r": 0.0, "pi": math.pi, "e": math.e}

    def prop(attr, value):
        """(track name, number) of a PowerPoint property."""
        attr = attr.lower().lstrip("#")
        if attr == "ppt_x":
            return "x", value - names["ppt_x"]
        if attr == "ppt_y":
            return "y", value - names["ppt_y"]
        if attr == "ppt_w":
            return "sx", value / w if w else 1.0
        if attr == "ppt_h":
            return "sy", value / h if h else 1.0
        if attr in ("ppt_r", "r", "style.rotation"):
            return "rot", value
        if attr == "style.opacity":
            return "opacity", max(0.0, min(1.0, value))
        return None, 0.0

    if b.kind == "set":
        if b.data["attr"] == "style.visibility":
            return [{"p": "show", "k": [[1, 0.0 if b.data["to"] == "hidden" else 1.0]], "dur": 0.0}]
        value = evaluate(b.data["to"], names)
        name, number = prop(b.data["attr"], value) if value is not None else (None, 0.0)
        return [{"p": name, "k": [[1, number]], "dur": 0.0}] if name else []
    if b.kind == "fx":
        return [_fx_track(b)]
    if b.kind == "motion":
        points = path_points(b.data["path"])
        return [{"p": "x", "k": [[t, px] for t, px, _ in points]},
                {"p": "y", "k": [[t, py] for t, _, py in points]}] if points else []
    if b.kind == "scale":
        start, end = b.data["from"] or (1.0, 1.0), b.data["to"] or b.data["by"]
        return [{"p": "sx", "k": [[0, start[0]], [1, end[0]]]},
                {"p": "sy", "k": [[0, start[1]], [1, end[1]]]}] if end else []
    if b.kind == "rot":
        return [{"p": "rot", "k": [[0, 0.0], [1, b.data["by"]]]}]
    # anim: points in time, each a number or a formula
    keys, name = [], None
    points = b.data["points"]
    for n, (t, text, formula) in enumerate(points):
        value = evaluate(text, names)
        if value is None:
            return []
        if formula and n + 1 < len(points):  # Between two points the value follows a curve (bounces, spirals)
            t2, following = points[n + 1][0], evaluate(points[n + 1][1], names)
            if following is None:
                return []
            for i in range(17):
                curve = evaluate(formula, {**names, "t_": value + (following - value) * i / 16})
                if curve is None:
                    return []
                name, number = prop(b.data["attr"], curve)
                keys.append([t + (t2 - t) * i / 16, number])
            continue
        if formula or (n and points[n - 1][2]):
            continue  # The end of a curve: already there.
        name, number = prop(b.data["attr"], value)
        if b.data["discrete"] and keys:
            keys.append([t, keys[-1][1]])
        keys.append([t, number])
    return [{"p": name, "k": keys}] if name and keys else []


def _ease(t: float, accel: float, decel: float) -> float:
    """SMIL's accelerate/decelerate: a part of the time speeding up, a part slowing down."""
    if accel + decel <= 0 or accel + decel > 1.0001:
        return t
    speed = 1 / (1 - accel / 2 - decel / 2)
    if t < accel:
        return speed * t * t / (2 * accel)
    if t <= 1 - decel:
        return speed * (t - accel / 2)
    return 1 - speed * (1 - t) ** 2 / (2 * decel)


def resolve(b: Behaviour, box: tuple[float, float, float, float]) -> list[dict]:
    """The tracks of one behaviour for a layer whose shape sits at box (x, y, w, h as slide fractions)."""
    tracks = _numbers(b, box)
    for track in tracks:
        if (b.accel or b.decel) and len(track["k"]) > 1:
            track["k"] = [[i / 24, value_at(track["k"], _ease(i / 24, b.accel, b.decel))] for i in range(25)]
        track.setdefault("dur", b.dur)
        track["at"] = b.at
        track["rep"] = b.repeat if track["dur"] else 1.0
        track["back"] = b.back
        track["k"] = [[round(t, 5), [round(v, 5) for v in value] if isinstance(value, list) else round(value, 5)]
                      for t, value in track["k"]]
    return tracks


def length(track: dict) -> float:
    """Seconds until the track is done, counted from the start of its step (a repeat without end counts once)."""
    return track["at"] + track["dur"] * (2 if track["back"] else 1) * (track["rep"] or 1)


# --- playing ---------------------------------------------------------------------

REST = {"show": 1.0, "opacity": 1.0, "x": 0.0, "y": 0.0, "sx": 1.0, "sy": 1.0, "rot": 0.0, "cut": (0.0, 0.0, 0.0, 0.0)}


def value_at(keys: list, t: float):
    if t <= keys[0][0]:
        return keys[0][1]
    for (t1, v1), (t2, v2) in zip(keys, keys[1:]):
        if t <= t2:
            part = (t - t1) / (t2 - t1) if t2 > t1 else 1.0
            if isinstance(v1, (list, tuple)):
                return [a + (b - a) * part for a, b in zip(v1, v2)]
            return v1 + (v2 - v1) * part
    return keys[-1][1]


def _progress(track: dict, elapsed: float) -> float:
    """0-1 along the track at this moment."""
    dur = track["dur"]
    cycle = dur * (2 if track["back"] else 1)
    since = elapsed - track["at"]
    if dur <= 0:
        return 1.0
    if track["rep"] != FOREVER and since >= cycle * track["rep"]:
        return 0.0 if track["back"] else 1.0
    since = math.fmod(since, cycle)
    return 2 - since / dur if since > dur else since / dur


def state(hidden: bool, played: list[tuple[list[dict], float, bool]]) -> dict:
    """How a layer looks. played: (its tracks in that step, seconds since the step started, step is over), oldest
    step first. A step that is over stands at its end, but a repeat without end keeps going. Infinitely long ago:
    those stand still at their start (for previews)."""
    now = dict(REST)
    if hidden:
        now["show"] = 0.0
    for tracks, elapsed, over in played:
        for track in tracks:
            since = math.inf if over and track["rep"] != FOREVER else elapsed
            if since < track["at"] or (track["rep"] == FOREVER and math.isinf(since)):
                continue
            value = value_at(track["k"], _progress(track, since))
            if track["p"] == "show" and value and not now["show"]:
                now = dict(REST)  # Appearing (again): whatever made it disappear is undone.
            now[track["p"]] = value
    return now


# --- slide transitions -------------------------------------------------------------

_SPEED = {"slow": 0.75, "med": 0.5, "fast": 0.25}
_KNOWN = {"fade", "push", "wipe", "cover", "pull", "cut"}
_LIKE = {"uncover": "pull", "pan": "push", "conveyor": "push", "ferris": "push", "gallery": "push", "reveal": "fade",
         "split": "wipe", "strips": "wipe"}


def transition(slide) -> dict | None:
    """{"kind", "dir" (which way things move: l/r/u/d), "dur", "black"} or None."""
    for node in slide.iter(f"{P}transition"):  # The first one is the newest (mc:Choice comes before the fallback).
        effect = next((c for c in node if c.tag.rsplit("}", 1)[-1] not in ("extLst", "sndAc")), None)
        if effect is None:
            return None
        name = effect.tag.rsplit("}", 1)[-1]
        kind = _LIKE.get(name, name if name in _KNOWN else "fade")
        black = effect.get("thruBlk") in ("1", "true")
        if kind == "cut" and not black:
            return None
        dur = _ms(node.get(f"{P14}dur"))
        if dur is None:
            dur = _SPEED.get(node.get("spd", "fast"), 0.5)
        direction = (effect.get("dir") or "l")[-1]  # 'lu', 'rd' (corners) go by their last letter
        return {"kind": kind, "dir": direction if direction in "lrud" else "l", "dur": round(min(dur, 5.0), 3),
                "black": black}
    return None
