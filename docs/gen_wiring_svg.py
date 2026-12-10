#!/usr/bin/env python3
"""Generate standalone SVG wiring diagrams for DeskHop direct-wire fork.

Outputs:
  - docs/wiring-harness.svg  (Board A <-> Board B UART0 + GP2 strap)
  - docs/wiring-pio-usb.svg  (PIO-USB peripheral host port on each board)

Both figures draw Raspberry Pi Pico boards as true top views (component side up,
USB connector at top): pins 1-20 run down the left edge (pin 1 top-left),
pins 21-40 run up the right edge (pin 40 top-right).
"""
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent

LEFT = [
    "GP0", "GP1", "GND", "GP2", "GP3", "GP4", "GP5", "GND", "GP6", "GP7",
    "GP8", "GP9", "GND", "GP10", "GP11", "GP12", "GP13", "GND", "GP14", "GP15",
]
RIGHT = {
    21: "GP16", 22: "GP17", 23: "GND", 24: "GP18", 25: "GP19", 26: "GP20", 27: "GP21",
    28: "GND", 29: "GP22", 30: "RUN", 31: "GP26", 32: "GP27", 33: "AGND", 34: "GP28",
    35: "ADC_VREF", 36: "3V3(OUT)", 37: "3V3_EN", 38: "GND", 39: "VSYS", 40: "VBUS",
}
BW, BH, PITCH, INSET, FIRST = 150, 364, 18, 10, 11

SVG_STYLE = """
  text { font-family: ui-monospace, "Cascadia Mono", Consolas, monospace; }
  .bg { fill: #ffffff; stroke: #d9ddd6; stroke-width: 1.5; }
  .t { fill: #1b1e1c; font-size: 11.5px; }
  .t-m { fill: #59625c; font-size: 11px; }
  .t-d { fill: #b4231b; font-size: 11.5px; font-weight: 600; }
  .t-h { fill: #1b1e1c; font-family: system-ui, -apple-system, "Segoe UI", sans-serif; font-size: 15.5px; font-weight: 600; }
  .t-part { fill: #1b1e1c; font-size: 9.5px; }
  .t-silk-xs { fill: #eef4ec; font-size: 9px; opacity: .94; }
  .box { fill: #f7f8f5; stroke: #8c948e; stroke-width: 1.5; }
  .mask { fill: #1f5b3b; stroke: #123d27; stroke-width: 1.5; }
  .chip { fill: #1a1c1b; }
  .metal { fill: #c3c7c9; stroke: #8d9295; stroke-width: 1; }
  .pad { fill: #d0a64b; }
  .pad-hl { fill: #ffd23f; stroke: #123d27; stroke-width: 1; }
  .ring-d { fill: none; stroke: #b4231b; stroke-width: 2.5; }
  .bridge { fill: #1b1e1c; stroke: #1b1e1c; stroke-width: 1; }
  .cable { stroke: #7b837e; stroke-width: 6; stroke-linecap: round; }
  .halo { fill: none; stroke: #ffffff; stroke-width: 9; stroke-linejoin: round; }
  .w { fill: none; stroke-width: 3; stroke-linecap: round; stroke-linejoin: round; }
  .part { fill: #ffffff; stroke-width: 2; }
  .ab { stroke: #c25f00; } .ba { stroke: #1c5fc4; } .gnd { stroke: #1b1e1c; }
  .vbus { stroke: #c62f26; } .dp { stroke: #16824a; } .dm { stroke: #6e7771; }
  .f-ab { fill: #c25f00; } .f-ba { fill: #1c5fc4; } .f-vbus { fill: #c62f26; }
  .sym { fill: none; stroke: #1b1e1c; stroke-width: 2; stroke-linecap: round; }
  .nc { fill: none; stroke: #59625c; stroke-width: 2; stroke-linecap: round; }
"""


def pin_xy(bx: int, by: int, n: int) -> tuple[int, int]:
    if n <= 20:
        return bx + INSET, by + FIRST + (n - 1) * PITCH
    return bx + BW - INSET, by + FIRST + (40 - n) * PITCH


def pico(bx: int, by: int, used: tuple[int, ...] = (), forbid: tuple[int, ...] = ()) -> str:
    s = [
        f'<rect class="mask" x="{bx}" y="{by}" width="{BW}" height="{BH}" rx="8"/>',
        f'<rect class="metal" x="{bx + BW / 2 - 27}" y="{by - 10}" width="54" height="16" rx="3"/>',
    ]
    for n in range(1, 41):
        x, y = pin_xy(bx, by, n)
        name = LEFT[n - 1] if n <= 20 else RIGHT[n]
        cls = "pad-hl" if n in used else "pad"
        if name in ("GND", "AGND"):
            s.append(f'<rect class="{cls}" x="{x - 5}" y="{y - 5}" width="10" height="10"/>')
        else:
            s.append(f'<circle class="{cls}" cx="{x}" cy="{y}" r="5"/>')
        if n in forbid:
            s.append(f'<circle class="ring-d" cx="{x}" cy="{y}" r="8.5"/>')
        if n <= 20:
            s.append(f'<text class="t-silk-xs" x="{x + 10}" y="{y + 3.2}">{n} {name}</text>')
        else:
            s.append(f'<text class="t-silk-xs" x="{x - 10}" y="{y + 3.2}" text-anchor="end">{name} {n}</text>')
    return "\n  ".join(s)


def box(x: int, y: int, w: int, h: int, title: str, sub: str | None = None) -> str:
    cx = x + w / 2
    s = f'<rect class="box" x="{x}" y="{y}" width="{w}" height="{h}" rx="6"/>'
    if sub:
        s += f'\n  <text class="t-h" x="{cx}" y="{y + h / 2 - 2}" text-anchor="middle">{title}</text>'
        s += f'\n  <text class="t-m" x="{cx}" y="{y + h / 2 + 14}" text-anchor="middle">{sub}</text>'
    else:
        s += f'\n  <text class="t-h" x="{cx}" y="{y + h / 2 + 5}" text-anchor="middle">{title}</text>'
    return s


def build_harness_svg() -> str:
    axb, bxb, top = 230, 620, 170
    h = top + BH + 66
    el: list[str] = [f'<rect class="bg" x="1" y="1" width="998" height="{h - 2}" rx="10"/>']
    for bx, name, sub in [(axb, "PC A", "USB data cable to Board A"), (bxb, "PC B", "USB data cable to Board B")]:
        cx = bx + BW / 2
        el.append(box(bx - 10, 16, BW + 20, 50, name, sub))
        el.append(f'<line class="cable" x1="{cx}" y1="66" x2="{cx}" y2="{top - 10}"/>')
    el.append(pico(axb, top, used=(3, 4, 21, 22, 23), forbid=(36, 39, 40)))
    el.append(pico(bxb, top, used=(16, 17, 18), forbid=(36, 39, 40)))

    # W3 GND first so W1/W2 cross cleanly over it
    w3 = "M375 487 H625"
    el.append(f'<path class="halo" d="{w3}"/><path class="w gnd" d="{w3}"/>')
    # W2: B pin 16 (GP12 TX) -> A pin 22 (GP17 RX)
    w2 = "M625 451 H520 V505 H384"
    el.append(f'<path class="halo" d="{w2}"/><path class="w ba" d="{w2}"/>')
    el.append('<polygon class="f-ba" points="385,499.5 374,505 385,510.5"/>')
    # W1: A pin 21 (GP16 TX) -> B pin 17 (GP13 RX)
    w1 = "M375 523 H480 V469 H616"
    el.append(f'<path class="halo" d="{w1}"/><path class="w ab" d="{w1}"/>')
    el.append('<polygon class="f-ab" points="615,463.5 626,469 615,474.5"/>')

    # S1 role strap on Board A pins 3-4
    el.append('<rect class="bridge" x="234" y="211" width="12" height="30" rx="6"/>')
    el.append('<rect class="pad-hl" x="235" y="212" width="10" height="10"/><circle class="pad-hl" cx="240" cy="235" r="5"/>')
    el.append('<text class="t" x="224" y="252" text-anchor="end">S1</text>')
    # Board B pin 4 left open
    el.append('<path class="nc" d="M608 231 L616 239 M616 231 L608 239"/>')
    el.append('<text class="t-m" x="603" y="239" text-anchor="end">open</text>')

    # Power isolation callouts
    for x, other in [(392, "B"), (782, "A")]:
        el.append(f'<text class="t-d" x="{x}" y="192">never link to Board {other}</text>')
        el.append(f'<text class="t-m" x="{x}" y="207">pins 36 · 39 · 40</text>')

    # Center legend
    el.append('<text class="t" x="394" y="256">UART0 · 3,000,000 baud · 8N1</text>')
    legend = [
        ("ab", "W1  A21 GP16 → B17 GP13"),
        ("ba", "W2  B16 GP12 → A22 GP17"),
        ("gnd", "W3  A23 GND ↔ B18 GND"),
        ("gnd", "S1  A4 GP2 → A3 GND"),
    ]
    for i, (cls, label) in enumerate(legend):
        y = 282 + i * 20
        el.append(f'<line class="w {cls}" x1="394" y1="{y - 4}" x2="414" y2="{y - 4}"/>')
        el.append(f'<text class="t" x="422" y="{y}">{label}</text>')
    el.append('<text class="t-m" x="394" y="366">Rs (opt): 100–220 Ω at TX</text>')
    el.append('<text class="t-m" x="394" y="394">yellow pad = wired here</text>')
    el.append('<text class="t-m" x="394" y="409">red ring = power (36·39·40)</text>')

    for bx, title, sub in [
        (axb, "Board A · OUTPUT_A", "GP16 TX / GP17 RX · GP2→GND · Keyboard side"),
        (bxb, "Board B · OUTPUT_B", "GP12 TX / GP13 RX · GP2 open · Mouse side"),
    ]:
        cx = bx + BW / 2
        el.append(f'<text class="t-h" x="{cx}" y="{top + BH + 28}" text-anchor="middle">{title}</text>')
        el.append(f'<text class="t-m" x="{cx}" y="{top + BH + 46}" text-anchor="middle">{sub}</text>')

    body = "\n  ".join(el)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 {h}" role="img" '
        'aria-label="Direct-wired DeskHop dual-RP2040 board-to-board harness">\n'
        f"  <style>{SVG_STYLE}</style>\n"
        f"  {body}\n"
        "</svg>\n"
    )


def build_pio_usb_svg() -> str:
    hb, ht = 430, 110
    h = ht + BH + 82
    el: list[str] = [f'<rect class="bg" x="1" y="1" width="798" height="{h - 2}" rx="10"/>']
    el.append(box(hb - 10, 14, BW + 20, 54, "This board's PC", "Board A → PC A · Board B → PC B"))
    el.append(f'<line class="cable" x1="{hb + BW / 2}" y1="68" x2="{hb + BW / 2}" y2="{ht - 10}"/>')
    el.append(pico(hb, ht, used=(18, 19, 20, 40)))

    # USB-A female breakout + peripheral
    el.append('<rect class="metal" x="120" y="410" width="80" height="80" rx="3"/>')
    el.append('<rect class="chip" x="124" y="438" width="62" height="14" rx="1"/>')
    el.append('<rect class="mask" x="196" y="400" width="70" height="100" rx="5"/>')
    for y, name, num in [(427, "GND", 4), (445, "D+", 3), (463, "D−", 2), (481, "VBUS", 1)]:
        if name == "GND":
            el.append(f'<rect class="pad-hl" x="249" y="{y - 5}" width="10" height="10"/>')
        else:
            el.append(f'<circle class="pad-hl" cx="254" cy="{y}" r="5"/>')
        el.append(f'<text class="t-silk-xs" x="244" y="{y + 3.2}" text-anchor="end">{name} · {num}</text>')
    el.append('<text class="t-m" x="231" y="392" text-anchor="middle">USB-A breakout</text>')
    el.append(box(12, 418, 92, 54, "Keyboard", "or mouse"))
    el.append('<line class="cable" x1="104" y1="445" x2="120" y2="445"/>')

    # PIO-USB lines + 27 ohm series resistors + VBUS 4.7 uF cap
    el.append('<path class="w gnd" d="M435 427 H259"/>')
    el.append('<path class="w dp" d="M435 445 H259"/>')
    el.append('<path class="w dm" d="M435 463 H259"/>')
    for y, cls in [(445, "dp"), (463, "dm")]:
        el.append(f'<rect class="part {cls}" x="322" y="{y - 7}" width="38" height="14" rx="2"/>')
        el.append(f'<text class="t-part" x="341" y="{y + 3.5}" text-anchor="middle">27 Ω</text>')
    el.append(f'<path class="w vbus" d="M{hb + BW - 5} 121 H600 V500 H285 V481 H259"/>')
    el.append('<circle class="f-vbus" cx="285" cy="500" r="3.5"/>')
    el.append(
        '<path class="sym" d="M285 500 V512 M275 512 H295 M275 518 H295 M285 518 V528 '
        'M275 528 H295 M279 532 H291 M282 536 H288"/>'
    )
    el.append('<text class="t" x="303" y="517">4.7 µF ceramic</text>')
    el.append('<text class="t-m" x="303" y="531">≥ 10 V</text>')
    el.append('<text class="t" x="612" y="125">pin 40 · VBUS</text>')
    el.append('<text class="t-m" x="612" y="140">5 V from this board\'s PC</text>')
    el.append(f'<text class="t-h" x="{hb + BW / 2}" y="{ht + BH + 46}" text-anchor="middle">Board A or Board B</text>')
    el.append(f'<text class="t-m" x="{hb + BW / 2}" y="{ht + BH + 64}" text-anchor="middle">identical PIO-USB wiring on both boards</text>')

    body = "\n  ".join(el)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 {h}" role="img" '
        'aria-label="DeskHop PIO-USB host port wiring on each RP2040 board">\n'
        f"  <style>{SVG_STYLE}</style>\n"
        f"  {body}\n"
        "</svg>\n"
    )


def main() -> None:
    p1 = OUT_DIR / "wiring-harness.svg"
    p2 = OUT_DIR / "wiring-pio-usb.svg"
    p1.write_text(build_harness_svg(), encoding="utf-8", newline="\n")
    p2.write_text(build_pio_usb_svg(), encoding="utf-8", newline="\n")
    print(f"Wrote {p1.name} ({p1.stat().st_size} B) and {p2.name} ({p2.stat().st_size} B)")


if __name__ == "__main__":
    main()
