"""Score-wide preview preferences. Indices always refer to the original parts."""
from collections.abc import Iterable
from functools import lru_cache
import re
from src.core.mix import DIRECTIVE


# Only a whole, well-formed comment line belongs to the editor. A trailing
# explanation or an example next to music must survive a toggle verbatim.
_PART = r"[Pp]?[0-9]{1,9}"
_HIDE = re.compile(
    rf"(?:^|(?<=\A\ufeff))[ \t]*//[ \t]*@hide[ \t]+"
    rf"({_PART}(?:[ \t,，]+{_PART})*)[ \t]*(?:\r?\n|\Z)", re.MULTILINE,
)
# An ordinary comment keeps its line break. A visibility line is removed
# entirely so inserting it between two & lines cannot split a section.
SCORE_COMMENT = re.compile(rf"{_HIDE.pattern}|{DIRECTIVE.pattern}|//[^\n]*", re.MULTILINE)


def hidden_tracks(source: str) -> frozenset[int]:
    return frozenset(int(n) for m in _HIDE.finditer(source) for n in re.findall(r"[0-9]+", m[1]))


def without_visibility(source: str) -> str:
    return _HIDE.sub("", source) if "@hide" in source else source


def visibility_edits(source: str, hidden: Iterable[int]) -> list[tuple[int, int, str]]:
    """Return edits from the end backwards, so Tk can keep the cursor and selection."""
    ids = frozenset(hidden)
    if ids == hidden_tracks(source):
        return []
    lines = list(_HIDE.finditer(source))
    if not ids:
        return [(m.start(), m.end(), "") for m in reversed(lines)]
    label = "// @hide " + " ".join(map(str, sorted(ids)))
    if lines:
        first = lines[0]
        suffix = first[0][len(first[0].rstrip("\r\n")):]
        return ([(m.start(), m.end(), "") for m in reversed(lines[1:])]
                + [(first.start(), first.end(), label + suffix)])
    offset = 1 if source.startswith("\ufeff") else 0
    return [(offset, offset, label + ("\r\n" if "\r\n" in source else "\n"))]


@lru_cache(maxsize=1)
def visibility_mapping(before: str, after: str):
    """Map original music positions after visibility edits, even during A–B playback."""
    if without_visibility(before) != without_visibility(after):
        return None
    old = [(m.start(), m.end() - m.start()) for m in _HIDE.finditer(before)]
    new = [(m.start(), m.end() - m.start()) for m in _HIDE.finditer(after)]

    def translate(position: int) -> int:
        offset = position - sum(size for start, size in old if start < position)
        for start, size in new:
            if start <= offset:
                offset += size
        return offset

    return translate
