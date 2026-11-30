"""himbo's mascot: one pixel grid, rendered as terminal half-blocks and as SVG.

An original character (not anyone else's mascot): violet, sunglasses, six-pack.
"""

GRID = [
    "..PPPPPPPPPP..",
    "..KKKKKKKKKK..",
    "..PKKWPPKKWP..",
    "..PKWKPPKWKP..",
    "..PPPPMMPPPP..",
    "PPPPPPPPPPPPPP",
    "..PLLPLLPLLP..",
    "..PPPPPPPPPP..",
    "..PLLPLLPLLP..",
    "..PPPPPPPPPP..",
    "...GG....GG...",
]

COLORS = {"G": "#9ca3af", "L": "#c4b5fd", "P": "#8b5cf6", "A": "#6d28d9", "M": "#4c1d95", "K": "#111827", "W": "#e5e7eb"}
ANSI = {"G": 248, "L": 183, "P": 135, "A": 98, "M": 54, "K": 233, "W": 255}


def ansi_lines() -> list[str]:
    """Two pixel rows per terminal line (upper half block: fg = top, bg = bottom)."""
    rows = GRID + ["." * len(GRID[0])] * (len(GRID) % 2)
    out = []
    for top, bottom in zip(rows[0::2], rows[1::2]):
        line = ""
        for t, b in zip(top, bottom):
            if t == "." and b == ".":
                line += " "
            elif b == ".":
                line += f"\033[38;5;{ANSI[t]}m▀\033[0m"
            elif t == ".":
                line += f"\033[38;5;{ANSI[b]}m▄\033[0m"
            else:
                line += f"\033[38;5;{ANSI[t]};48;5;{ANSI[b]}m▀\033[0m"
        out.append(line)
    return out


def svg(px: int = 16) -> str:
    w, h = len(GRID[0]) * px, len(GRID) * px
    rects = [f'<rect x="{x * px}" y="{y * px}" width="{px}" height="{px}" fill="{COLORS[c]}"/>'
             for y, row in enumerate(GRID) for x, c in enumerate(row) if c != "."]
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
            f'shape-rendering="crispEdges" role="img" aria-label="himbo mascot: a violet pixel character '
            f'with sunglasses and a six-pack"><title>himbo</title>' + "".join(rects) + "</svg>\n")


if __name__ == "__main__":  # print the mascot
    print("\n".join(ansi_lines()))
