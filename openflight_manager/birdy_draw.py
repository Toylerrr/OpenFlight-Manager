"""Drawings for the Birdy section, as SVG."""

import math


def picture_overlay(state, ltr, corners=()):
    """The green square, the ball and the aim line over the picture."""

    left = 64 if ltr else 448
    shapes = [
        f'<rect x="{left}" y="180" width="128" height="140" '
        'fill="rgba(95,208,138,.13)" stroke="#5fd08a" stroke-width="2"/>'
    ]

    try:
        aim = state.get("aim") or {}

        if aim.get("a") and aim.get("b"):
            (x1, y1), (x2, y2) = aim["a"], aim["b"]
            shapes.append(
                f'<line x1="{x1:.0f}" y1="{y1:.0f}" x2="{x2:.0f}" '
                f'y2="{y2:.0f}" stroke="#ffd54a" stroke-width="2"/>'
            )

        ball = state.get("ball")

        if ball:
            shapes.append(
                f'<circle cx="{ball["x"]:.0f}" cy="{ball["y"]:.0f}" '
                f'r="{ball["r"]:.0f}" fill="none" stroke="#5fd08a" '
                'stroke-width="3"/>'
            )

    except (KeyError, TypeError, ValueError):
        pass  # a newer Birdy that words this differently

    if corners:
        points = " ".join(f"{x:.0f},{y:.0f}" for x, y in corners)
        kind = "polygon" if len(corners) == 4 else "polyline"
        shapes.append(
            f'<{kind} points="{points}" fill="none" stroke="#ffd54a" '
            'stroke-width="2"/>'
        )
        shapes.extend(
            f'<circle cx="{x:.0f}" cy="{y:.0f}" r="4" fill="#ffd54a"/>'
            for x, y in corners
        )

    return '<svg viewBox="0 0 640 400">' + "".join(shapes) + "</svg>"

def overhead(putt):
    """One putt from above, or "" when its direction isn't known.

    The ball starts on the left and the hole is on the right; the
    golfer's right is down. Sideways is stretched so small misses show.
    """

    try:
        path = [(float(f), float(i)) for f, i in putt["path"]]
        hole, roll = float(putt["ft"]), float(putt["roll_ft"])
        slope = math.tan(math.radians(putt["end_deg"])) * 12

    except (KeyError, TypeError, ValueError):
        return ""

    if not path or hole <= 0:
        return ""

    width, height, left, right = 600, 260, 40, 560
    seen, side = path[-1]
    stop = max(seen, min(roll, hole * 1.25))
    far = max(hole, stop)
    end = side + slope * (stop - seen)
    span = max(5, abs(end), *(abs(i) for _f, i in path)) * 1.25
    middle = height / 2 - 14

    def x(feet):
        return left + (right - left) * feet / (far * 1.03)

    def y(inches):
        return middle + inches * (middle - 22) / span

    step = 10 if far > 30 else 5 if far > 12 else 2 if far > 6 else 1
    shapes = [f'<rect width="{width}" height="{height}" fill="#1f4d38"/>']

    for feet in range(0, int(far) + 1, step):
        shapes.append(
            f'<line x1="{x(feet):.1f}" y1="0" x2="{x(feet):.1f}" '
            f'y2="{height - 30}" stroke="#fff" stroke-opacity=".14"/>'
            f'<text x="{x(feet):.1f}" y="{height - 8}" '
            f'text-anchor="middle">{feet} ft</text>'
        )

    line = " ".join(f"{x(f):.1f},{y(i):.1f}" for f, i in path)
    ring = max(5, abs(y(2.125) - y(0)))
    shapes += [
        '<text x="6" y="20">left</text>',
        f'<text x="6" y="{height - 38}">right</text>',
        f'<line x1="{x(0):.1f}" y1="{y(0):.1f}" x2="{x(hole):.1f}" '
        f'y2="{y(0):.1f}" stroke="#ffd54a" stroke-width="2" '
        'stroke-dasharray="3 7"/>',
        f'<ellipse cx="{x(hole):.1f}" cy="{y(0):.1f}" rx="6" '
        f'ry="{ring:.1f}" fill="#0a0f0c" stroke="#fff"/>',
        f'<line x1="{x(seen):.1f}" y1="{y(side):.1f}" x2="{x(stop):.1f}" '
        f'y2="{y(end):.1f}" stroke="#fff" stroke-width="2.5" '
        'stroke-dasharray="9 8"/>',
        f'<polyline points="{line}" fill="none" stroke="#fff" '
        'stroke-width="5" stroke-linecap="round" '
        'stroke-linejoin="round"/>',
        f'<circle cx="{x(0):.1f}" cy="{y(0):.1f}" r="6" fill="#fff"/>',
    ]

    return (
        f'<svg viewBox="0 0 {width} {height}" font-size="20" '
        'fill="#cfe3d8">' + "".join(shapes) + "</svg>"
    )
