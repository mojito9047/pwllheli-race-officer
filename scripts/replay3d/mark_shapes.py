"""The race marks as the club describes them, for the 3D replay films.

The rules and the shapes are static/mark_shapes.js, shared with the public 3D race view
(static/race_scene3d.js), so a mark looks the same in both. No Blender and no app here:
``look`` picks a mark's shape from its own words and ``parts`` gives it as faces.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

Point = Tuple[float, float, float]
SHAPES = Path(__file__).resolve().parents[2] / "static" / "mark_shapes.js"
MARKS: Dict[str, Any] = json.loads(SHAPES.read_text(encoding="utf-8").split("export default ", 1)[1])
AROUND = 24


def look(mark: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What to draw for a mark, or None where there is no buoy: the corner of an island."""
    text = {"name": str(mark.get("name") or "").lower(), "buoy": str(mark.get("buoy") or "").lower(),
            "top": str(mark.get("top_mark") or "").lower()}
    text["all"] = f"{text['buoy']} {text['top']}"

    def pick(rules: List[List[Any]]) -> Optional[str]:
        return next((shape for field, pattern, shape in rules if re.search(pattern, text[field])), None)

    def paint(words: str) -> Optional[str]:
        found = re.search("yellow|orange|red|green|black|white", words)
        return found.group(0) if found else None

    shape = pick(MARKS["rules"])
    if not shape:
        return None
    body = paint(text["buoy"]) or "yellow"
    return {"shape": shape, "body": body, "top": pick(MARKS["tops"]), "top_paint": paint(text["top"]) or body}


def parts(spec: Dict[str, Any]) -> List[Tuple[Tuple[float, float, float], List[List[Point]]]]:
    """[(sRGB 0..1, faces)], z up, in metres above the water."""
    shape = MARKS["shapes"][spec["shape"]]
    scale = shape.get("scale", 1.0)
    out = []

    def rings(line, start, sweep, place) -> List[List[List[Point]]]:
        n = max(2, round(AROUND * sweep / 360))
        return [[place(r * math.cos(a), h, r * math.sin(a))
                 for a in (math.radians(start + sweep * k / n) for k in range(n + 1))] for r, h in line]

    def add(items: List[Dict[str, Any]], lift: float) -> None:
        for part in items:
            if "turn" in part:
                line, start, sweep = part["turn"], part.get("from", 0), part.get("sweep", 360)
                spun = rings(line, start, sweep, lambda x, h, z: (x * scale, -z * scale, (h + lift) * scale))
            else:
                a, b = part["bar"]
                along = [q - p for p, q in zip(a, b)]
                long = math.sqrt(sum(v * v for v in along))
                w = [v / long for v in along]
                # Two directions square to the bar.
                side = (0.0, 0.0, 1.0) if abs(w[2]) < 0.9 else (1.0, 0.0, 0.0)
                u = [w[1] * side[2] - w[2] * side[1], w[2] * side[0] - w[0] * side[2], w[0] * side[1] - w[1] * side[0]]
                size = math.sqrt(sum(v * v for v in u))
                u = [v / size for v in u]
                v = [u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0]]

                def place(x, h, z, a=a, u=u, v=v, w=w):
                    q = [a[i] + u[i] * x + w[i] * h + v[i] * z for i in range(3)]
                    return (q[0] * scale, -q[2] * scale, (q[1] + lift) * scale)

                spun = rings([[0, 0], [part["r"], 0], [part["r"], long], [0, long]], 0, 360, place)
            faces = [[low[k], high[k], high[k + 1], low[k + 1]]
                     for low, high in zip(spun, spun[1:]) for k in range(len(low) - 1)]
            name = {"body": spec["body"], "top": spec["top_paint"]}.get(part["paint"], part["paint"])
            code = MARKS["paint"][name]
            out.append((tuple(int(code[i:i + 2], 16) / 255 for i in (1, 3, 5)), faces))

    add(shape["parts"], 0.0)
    if shape.get("head") and spec["top"]:
        add(MARKS["topParts"][spec["top"]], shape["head"])
    return out

