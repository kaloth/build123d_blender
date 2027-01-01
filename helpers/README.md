# bd_helpers

Small helpers for [build123d](https://build123d.readthedocs.io/en/latest/) scripts. They only need build123d, not Blender.

The [build123d_blender](https://github.com/timhutton/build123d_blender) add-on includes them, so scripts in its panel can import them straight away. To use them in any other Python, run this in the top folder of the repository:

```
pip install ./helpers
```

## Example

```python
from build123d import *
from bd_helpers import diamonds, finish, soften, turned_with_pattern

# ---- Knob ----
radius = 12.0
height = 20.0
around: int = 16    # diamonds round the knob

_outline = [(0, 0), (radius, 0), (radius, 3), (radius - 1, 4),
            (radius - 1, height - 4), (radius, height - 3), (radius, height), (0, height)]
_pattern = diamonds(radius - 1, radius, 4.4, height - 4.4, around, 3, groove_width=1.5)
_knob = turned_with_pattern(_outline, _pattern, around)
_knob = soften(_knob.edges().group_by(Axis.Z)[-1], 1, "top edge")
knob = finish(_knob, "knob", "orange")
```

## What's in it

| function | description |
| ---- | ---- |
| `turned(points, angle=360)` | Turns an outline of (radius, z) points round the z axis. |
| `turned_with_pattern(outline, pieces, count)` | The same, with raised pieces repeated `count` times round it. |
| `diamonds(root, outside, start, end, around, rows, groove_width, groove_flat=0.4)` | Diamond grip pieces for `turned_with_pattern()`. |
| `side_profile(points, y0, y1)` | A block drawn from the side as (x, z) points. |
| `rod(start, end, diameter)` | A cylinder from one point to another, such as a screw hole. |
| `join(part, *others, name="a piece")` | Like `part + other`, but checks the result. If it's wrong, it moves the other piece very slightly, tries again and prints a message. |
| `cut(part, *others, name="a piece")` | Like `part - other`, with the same checks. |
| `soften(edges, radius, name="edges")` | Rounds edges. If the radius won't fit, it uses a smaller one and prints a message. |
| `finish(shape, label, color=None, position=None)` | Checks that a part is one valid solid, then names, colours and moves it. |
| `missing_area(shape)` | The size of any hole in a part's mesh, which should be very close to 0. |

They are for build123d's algebra mode, so call them outside any `with BuildPart()` block.

## Tests

```
python -m unittest discover helpers/tests
```

## Licence

MIT, unlike the add-on itself, which is GPL. Scripts that import these helpers can be shared under any licence.
