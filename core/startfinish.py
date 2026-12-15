"""The club's usual start line: its seaward mark and its shore point.

Since the Marks & lines editor this is a thin view onto core.lines, which owns the
lines and reads every older shape of data/start_finish.json; the functions here
keep their names because a great deal measures from them.

Every course is measured from the start mark, the course chart draws the line from
the start mark to the shore point, and the forecast is read at the start mark. Both
used to be written into the code as Pwllheli's -- mark ``O`` and the CHPSC bridge
window -- so another club's start_finish.json drew its finish line correctly and
then measured every course from an ``O`` it does not have: course lengths came out
blank and the chart drew Pwllheli's line.

Where each comes from, first that answers:

* the start mark: ``start_line.seaward_end_mark``, then the seaward mark of the
  default finish line;
* the shore point: ``start_line.shore_end_position`` (written the way the sailing
  instructions write it, degrees and decimal minutes), then the shore end of the
  default finish line, then the old ``bridge_window`` block.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from core import lines

dms = lines.dms
position_from_text = lines.position_from_text


def default_line() -> Dict[str, Any]:
    """The usual finish line (at most clubs also the usual start)."""
    return lines.default_finish_line() or {}


def start_line() -> Dict[str, Any]:
    """The usual start line."""
    return lines.default_start_line() or {}


def start_mark() -> str:
    """The code of the mark at the seaward end of the usual start line, or ""
    when the club's file names none. There is no Pwllheli mark to fall back on."""
    return str((start_line().get("seaward") or {}).get("mark") or "").strip()


def shore_point(marks: Optional[Dict[str, Any]] = None) -> Optional[Tuple[float, float]]:
    """(lat, lon) of the shore end of the usual start line, or None.

    ``marks`` matters only when that end is a mark; pass track.race_marks(race)
    for a past race.
    """
    return lines.end_point(start_line().get("shore"), marks)


def shore_label() -> str:
    """What the shore end is called: "CHPSC Bridge window", "Brunswick lock house flagstaff"."""
    line = start_line()
    return lines.end_label(line, "shore") if line.get("shore") else "Shore end"


def shore_short_label() -> str:
    """A label short enough for the chip on the chart."""
    line = start_line()
    return lines.end_label(line, "shore", short=True) if line.get("shore") else "Shore end"


def start_line_points(marks: Optional[Dict[str, Any]] = None
                      ) -> Optional[Tuple[Tuple[float, float], Tuple[float, float]]]:
    """((lat, lon) of the start mark, (lat, lon) of the shore point), or None."""
    return lines.line_points(start_line(), marks)
