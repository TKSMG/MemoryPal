"""Draw layout guides over every desktop page and flag things that sit off
centre: each row's icon against its text, a button's icon against its label,
and the page edges against the gutter.

    xvfb-run -a -s "-screen 0 1600x1000x24 -dpi 96" python tools/render_check/guides.py OUT [--size 1440x900] [--pages a b]

For each page (scrolled top to bottom) it saves:
- <page>/shot-N.png    the plain screenshot
- <page>/guides-N.png  the same with the gutter (magenta), every icon and
  line of text boxed (cyan) with its optical centre line, and anything more
  than TOLERANCE px off its neighbour's centre boxed in red

and prints one line per problem. The "optical centre" of a line of text is
the middle of its dense rows (capitals and x-height), so a descender or
an accent doesn't pull it down, and of an icon the middle of its ink.
Reuses page_review.py's demo library and window.
"""
import os
import sys
import tkinter as tk
from tkinter import ttk

HERE = os.path.dirname(os.path.abspath(__file__))
source = open(os.path.join(HERE, "page_review.py"), encoding="utf-8").read()
setup = source.split("views = [v for v in app.page_titles()]")[0]
args = sys.argv[1:]
OUT = args.pop(0)
size = args[args.index("--size") + 1] if "--size" in args else "1440x900"
only = args[args.index("--pages") + 1:] if "--pages" in args else []
sys.argv = [sys.argv[0], os.path.join(HERE, "_guides_out"), "dark", "--no-dialogs"]
namespace = {"__file__": os.path.join(HERE, "page_review.py"), "__name__": "page_review_setup"}
exec(compile(setup, "page_review.py", "exec"), namespace)
app, pump, M = namespace["app"], namespace["pump"], namespace["M"]
from PIL import ImageDraw, ImageGrab  # noqa: E402

TOLERANCE = 2
W, H = (int(v) for v in size.split("x"))
# A CI desktop can be smaller than the size asked for (Windows runners are
# 1024x768): keep the whole window on screen so it can be read back.
W, H = min(W, app.winfo_screenwidth() - 40), min(H, app.winfo_screenheight() - 80)
app.geometry(f"{W}x{H}+20+20")
pump(1.0)


def ink_counts(image, box, bg):
    x0, y0, x1, y1 = box
    px = image.load()
    counts = []
    for y in range(max(0, y0), min(image.height, y1)):
        n = 0
        for x in range(max(0, x0), min(image.width, x1)):
            p = px[x, y]
            if abs(p[0] - bg[0]) + abs(p[1] - bg[1]) + abs(p[2] - bg[2]) > 90:
                n += 1
        counts.append((y, n))
    return counts


def ink_rows(image, box, bg, dense=True):
    """(top, bottom) of the painted rows inside box, or None.

    With dense (text), each line of text (a run of painted rows) counts
    from its capitals (rows with a little ink) to its baseline (the last
    row with a quarter of the busiest row's ink), so descenders are left
    out; a block of
    several lines runs from the first line's top to the last line's bottom.
    """
    counts = ink_counts(image, box, bg)
    if not any(n for _y, n in counts):
        return None
    if not dense:
        rows = [y for y, n in counts if n]
        return rows[0], rows[-1]
    runs, run = [], []
    for y, n in counts:
        if n:
            run.append((y, n))
        elif run:
            runs.append(run)
            run = []
    if run:
        runs.append(run)
    bands = []
    for run in runs:
        peak = max(n for _y, n in run)
        # Top: the capitals and ascenders (a few stems are enough); bottom:
        # the baseline, leaving out the thin descenders.
        tops = [y for y, n in run if n >= peak * 0.08]
        rows = [y for y, n in run if n >= peak * 0.25]
        bands.append((tops[0], rows[-1]))
    return bands[0][0], bands[-1][1]


def ink_columns(image, box, bg):
    x0, y0, x1, y1 = box
    px = image.load()
    cols = [x for x in range(max(0, x0), min(image.width, x1))
            if any(abs(px[x, y][0] - bg[0]) + abs(px[x, y][1] - bg[1]) + abs(px[x, y][2] - bg[2]) > 90
                   for y in range(max(0, y0), min(image.height, y1)))]
    return cols


def hex_rgb(color):
    try:
        r, g, b = app.winfo_rgb(color)
    except tk.TclError:
        return None
    return r // 257, g // 257, b // 257


def background(widget):
    for option in ("bg", "background"):
        try:
            rgb = hex_rgb(widget.cget(option))
            if rgb:
                return rgb
        except tk.TclError:
            pass
    try:
        style = widget.cget("style") or widget.winfo_class()
        return hex_rgb(app.style.lookup(style, "background")) or hex_rgb(M.COLORS["bg"])
    except (tk.TclError, AttributeError):
        return hex_rgb(M.COLORS["bg"])


def visible(widget, x0, y0, view):
    try:
        if not widget.winfo_viewable():
            return None
        box = (widget.winfo_rootx() - x0, widget.winfo_rooty() - y0,
               widget.winfo_rootx() - x0 + widget.winfo_width(), widget.winfo_rooty() - y0 + widget.winfo_height())
    except tk.TclError:
        return None
    if box[2] - box[0] < 4 or box[3] - box[1] < 4:
        return None
    if box[1] < view[1] or box[3] > view[3] or box[0] < view[0] or box[2] > view[2]:
        return None
    return box


def parts(widget, box, image_shot, bg):
    """The icon and text boxes inside a widget: a Label or Button with an
    image beside text gives two, anything else one."""
    try:
        image = widget.cget("image")
        image = str(image[0] if isinstance(image, (tuple, list)) and image else image)
        text = str(widget.cget("text"))
        compound = str(widget.cget("compound"))
    except tk.TclError:
        return [("ink", box)]
    if image and text and compound == "left":
        try:
            iw = int(app.tk.call("image", "width", image.split()[0].strip("{}")))
        except (tk.TclError, IndexError):
            return [("ink", box)]
        cols = ink_columns(image_shot, box, bg)
        if not cols:
            return [("ink", box)]
        # The content is centred, icon first: the icon's picture starts a
        # little before its first painted column.
        start = cols[0] - 1
        return [("icon", (start, box[1], start + iw, box[3])), ("text", (start + iw + 3, box[1], cols[-1] + 1, box[3]))]
    if image and not text:
        return [("icon", box)]
    return [("ink", box)]


def leaves(root):
    out, stack = [], [root]
    while stack:
        w = stack.pop()
        for c in w.winfo_children():
            if isinstance(c, tk.Toplevel):
                continue
            if isinstance(c, (tk.Label, ttk.Label, tk.Canvas, ttk.Button)) and not c.winfo_children():
                out.append(c)
            else:
                stack.append(c)
    return out


def audit(view, shot, x0, y0, viewport):
    draw_layer = shot.copy()
    draw = ImageDraw.Draw(draw_layer)
    gutter = app.px(app.PAGE_GUTTER)
    draw.line([(gutter, 0), (gutter, shot.height)], fill=(255, 0, 255), width=1)
    draw.line([(shot.width - gutter, 0), (shot.width - gutter, shot.height)], fill=(255, 0, 255), width=1)
    problems = []
    groups = {}
    for widget in leaves(app):
        box = visible(widget, x0, y0, viewport)
        if box is None or box[3] - box[1] > app.px(90):
            continue
        # Corner pictures of rounded panels are not content.
        if isinstance(widget, tk.Label) and not str(widget.cget("text")) and box[2] - box[0] <= app.px(18) and widget.winfo_manager() == "place":
            continue
        bg = background(widget)
        for kind, part in parts(widget, box, shot, bg):
            rows = ink_rows(shot, part, bg, dense=kind != "icon")
            if rows is None:
                continue
            centre = (rows[0] + rows[1]) / 2
            draw.rectangle(part, outline=(0, 200, 230))
            draw.line([(part[0], centre), (part[2], centre)], fill=(0, 200, 230))
            groups.setdefault(id(widget.master), []).append((widget, kind, part, centre))
            if kind == "icon":
                groups.setdefault(("button", id(widget)), []).append((widget, kind, part, centre))
            elif kind == "text":
                groups.setdefault(("button", id(widget)), []).append((widget, kind, part, centre))
    for members in groups.values():
        # Side by side: horizontally apart and overlapping vertically.
        for i, (wa, ka, a, ca) in enumerate(members):
            for wb, kb, b, cb in members[i + 1:]:
                if wa is wb and ka == kb:
                    continue
                if a[2] > b[0] and b[2] > a[0]:
                    continue  # stacked, not side by side
                if a[3] < b[1] or b[3] < a[1]:
                    continue
                # Only compare an icon with text, or one line with one line.
                tall = max(a[3] - a[1], b[3] - b[1])
                if tall > app.px(60):
                    continue
                if abs(ca - cb) > TOLERANCE:
                    problems.append(f"{view}: '{label_of(wa)}' ({ka}) centre {ca:.0f} vs '{label_of(wb)}' ({kb}) {cb:.0f}: {ca - cb:+.1f}px")
                    draw.rectangle(a, outline=(255, 40, 40), width=2)
                    draw.rectangle(b, outline=(255, 40, 40), width=2)
    return draw_layer, problems


def label_of(widget):
    try:
        text = str(widget.cget("text"))
    except tk.TclError:
        text = ""
    if not text and isinstance(widget, tk.Canvas):
        texts = [widget.itemcget(item, "text") for item in widget.find_all() if widget.type(item) == "text"]
        text = texts[0] if texts else "canvas"
    return (text or widget.winfo_class())[:28]


views = only or [v for v in app.page_titles() if v not in ("welcome", "signin")]
all_problems = []
for view in views:
    app.show_view(view)
    pump(0.8)
    folder = os.path.join(OUT, view)
    os.makedirs(folder, exist_ok=True)
    page = app.page_scrollframe(getattr(app, "view_host", None))
    offsets = [0]
    if page is not None:
        page.scroll_to_offsets(y=0)
        pump(0.3)
        step = max(200, page.viewport.winfo_height() - 160)
        top = page.max_y_offset()
        while offsets[-1] < top and len(offsets) < 6:
            offsets.append(min(top, offsets[-1] + step))
    seen = set()
    for n, offset in enumerate(offsets, 1):
        if page is not None:
            page.scroll_to_offsets(y=offset)
            pump(0.35)
        x0, y0 = app.winfo_rootx(), app.winfo_rooty()
        shot = ImageGrab.grab(bbox=(x0, y0, x0 + app.winfo_width(), y0 + app.winfo_height())).convert("RGB")
        viewport = (0, 0, shot.width, shot.height)
        if page is not None and n > 1:
            vp = page.viewport
            viewport = (0, vp.winfo_rooty() - y0, shot.width, vp.winfo_rooty() - y0 + vp.winfo_height())
        shot.save(os.path.join(folder, f"shot-{n}.png"))
        guided, problems = audit(view, shot, x0, y0, viewport)
        guided.save(os.path.join(folder, f"guides-{n}.png"))
        for line in problems:
            if line not in seen:
                seen.add(line)
                all_problems.append(line)
                print(line, flush=True)

print(f"{len(all_problems)} off-centre pairs over {len(views)} pages at {size}")
sys.stdout.flush()
os._exit(0)
