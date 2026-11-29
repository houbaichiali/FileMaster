"""Ground-truth PDF builders: tables are drawn cell by cell so the expected structure is known exactly."""
from pathlib import Path

import pymupdf

PAGE = pymupdf.paper_rect("a4")
BLACK, GRAY, LIGHT, BLUE = (0, 0, 0), (0.78, 0.78, 0.78), (0.92, 0.92, 0.92), (0.8, 0.88, 1.0)


def draw_table(page, x, y, col_w, row_h, texts, merges=(), fills=None, bold_rows=(), align=None, border=0.8, size=10):
    """texts: {(r, c): str}; merges: [(r1, c1, r2, c2)]; fills: {(r, c): rgb}; align: {(r, c): 'l'|'c'|'r'}."""
    fills, align = fills or {}, align or {}
    covered = {(r, c) for (r1, c1, r2, c2) in merges for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)}
    spans = {(r1, c1): (r2, c2) for (r1, c1, r2, c2) in merges}
    xs = [x]
    for w in col_w:
        xs.append(xs[-1] + w)
    ys = [y]
    for h in row_h:
        ys.append(ys[-1] + h)
    for r in range(len(row_h)):
        for c in range(len(col_w)):
            if (r, c) in covered and (r, c) not in spans:
                continue
            r2, c2 = spans.get((r, c), (r, c))
            rect = pymupdf.Rect(xs[c], ys[r], xs[c2 + 1], ys[r2 + 1])
            page.draw_rect(rect, color=BLACK if border else None, fill=fills.get((r, c)), width=border or 0)
            text = texts.get((r, c))
            if text:
                font = "hebo" if r in bold_rows else "helv"
                tw = pymupdf.get_text_length(text, fontname=font, fontsize=size)
                a = align.get((r, c), "l")
                tx = rect.x0 + 4 if a == "l" else (rect.x1 - 4 - tw if a == "r" else rect.x0 + (rect.width - tw) / 2)
                ty = rect.y0 + (rect.height + size * 0.7) / 2
                page.insert_text((tx, ty), text, fontname=font, fontsize=size)
    return ys[-1]


def para(page, y, text, size=11, font="helv", x=60, width=475):
    rc = pymupdf.Rect(x, y, x + width, y + 400)
    page.insert_textbox(rc, text, fontname=font, fontsize=size)
    lines = max(1, int(pymupdf.get_text_length(text, fontname=font, fontsize=size) / width) + 1 + text.count("\n"))
    return y + lines * size * 1.25 + 8


def simple(path: Path) -> Path:
    doc = pymupdf.open()
    p = doc.new_page(width=PAGE.width, height=PAGE.height)
    p.insert_text((60, 80), "Quarterly report", fontname="hebo", fontsize=22)
    y = para(p, 100, "This paragraph introduces the table below and should remain a normal paragraph in Word.")
    texts = {(0, 0): "Product", (0, 1): "Units", (0, 2): "Price", (1, 0): "Zellige", (1, 1): "120", (1, 2): "12.50",
             (2, 0): "Marble", (2, 1): "45", (2, 2): "40.25", (3, 0): "Cedar wood", (3, 1): "8", (3, 2): "310.00"}
    end = draw_table(p, 60, y + 10, [200, 100, 100], [26, 24, 24, 24], texts, fills={(0, 0): GRAY, (0, 1): GRAY, (0, 2): GRAY},
                     bold_rows={0}, align={(r, c): "r" for r in range(1, 4) for c in (1, 2)})
    para(p, end + 20, "Closing remarks after the table, still plain text.")
    doc.save(path)
    return path


def complex_table(path: Path) -> Path:
    doc = pymupdf.open()
    p = doc.new_page(width=PAGE.width, height=PAGE.height)
    p.insert_text((60, 70), "Complex table", fontname="hebo", fontsize=18)
    t = {(0, 0): "Region", (0, 1): "Sales 2024", (0, 4): "Notes", (1, 1): "Q1", (1, 2): "Q2", (1, 3): "Q3",
         (2, 0): "North", (2, 1): "10", (2, 2): "12", (2, 3): "14", (2, 4): "growth",
         (4, 0): "South", (4, 1): "Merged block", (4, 4): "ok", (5, 0): "Total", (5, 1): "52", (5, 2): "60", (5, 3): "71", (5, 4): "-"}
    merges = [(0, 1, 0, 3), (0, 0, 1, 0), (0, 4, 1, 4), (2, 0, 3, 0), (4, 1, 5, 0 + 0) if False else (3, 4, 3, 4), (4, 1, 4, 3)]
    merges = [(0, 1, 0, 3), (0, 0, 1, 0), (0, 4, 1, 4), (2, 0, 3, 0), (4, 1, 4, 3), (4, 4, 5, 4)] if False else [(0, 1, 0, 3), (0, 0, 1, 0), (0, 4, 1, 4), (2, 0, 3, 0), (4, 1, 4, 3)]
    fills = {(0, 0): GRAY, (0, 1): BLUE, (0, 4): GRAY, (1, 1): LIGHT, (1, 2): LIGHT, (1, 3): LIGHT, (5, 0): GRAY, (5, 1): GRAY, (5, 2): GRAY, (5, 3): GRAY, (5, 4): GRAY}
    t.update({(3, 1): "11", (3, 2): "9", (3, 3): "15", (3, 4): "dip"})
    draw_table(p, 50, 100, [90, 70, 70, 70, 120], [24, 22, 22, 22, 28, 24], t, merges, fills, bold_rows={0, 5},
               align={(r, c): "r" for r in (2, 3, 5) for c in (1, 2, 3)})
    doc.save(path)
    return path


def multipage(path: Path, rows: int = 70) -> Path:
    doc = pymupdf.open()
    header = {(0, 0): "ID", (0, 1): "Item", (0, 2): "Qty"}
    remaining, i = rows, 1
    while remaining > 0:
        p = doc.new_page(width=PAGE.width, height=PAGE.height)
        if i == 1:
            p.insert_text((60, 60), "Inventory", fontname="hebo", fontsize=18)
        fit = min(remaining, 38 if i == 1 else 40)
        texts = dict(header)
        for k in range(fit):
            texts[(k + 1, 0)] = str(i + k)
            texts[(k + 1, 1)] = f"Item {i + k}"
            texts[(k + 1, 2)] = str((i + k) * 3)
        draw_table(p, 60, 90, [60, 250, 100], [24] + [18] * fit, texts, fills={(0, c): GRAY for c in range(3)}, bold_rows={0}, size=9)
        remaining -= fit
        i += fit
    doc.save(path)
    return path


def borderless(path: Path) -> Path:
    doc = pymupdf.open()
    p = doc.new_page(width=PAGE.width, height=PAGE.height)
    p.insert_text((60, 70), "Borderless columns", fontname="hebo", fontsize=16)
    rows = [("Name", "City", "Score"), ("Amine", "Rabat", "91"), ("Salma", "Fes", "88"), ("Youssef", "Tanger", "95"), ("Imane", "Agadir", "79")]
    for r, row in enumerate(rows):
        for c, v in enumerate(row):
            p.insert_text((60 + c * 150, 110 + r * 22), v, fontname="hebo" if r == 0 else "helv", fontsize=11)
    doc.save(path)
    return path


def mixed(path: Path) -> Path:
    """Realistic flowing document laid out by MuPDF's HTML engine: heading, styled runs, list, image, table with colspan."""
    from PIL import Image
    img = Image.new("RGB", (240, 120), (90, 120, 200))
    import io
    buf = io.BytesIO(); img.save(buf, "PNG")
    arch = pymupdf.Archive(); arch.add(buf.getvalue(), "logo.png")
    html = """
    <h1>Annual Overview</h1>
    <p>This is a <b>bold statement</b>, some <i>italic emphasis</i> and a normal run that continues for long enough to wrap
    across several lines of the page so that paragraph reconstruction has real work to do in the converter.</p>
    <ul><li>First bullet point</li><li>Second bullet point</li></ul>
    <p><img src="logo.png" width="180" height="90"></p>
    <h2>Results</h2>
    <table cellpadding="4" style="border-collapse:collapse; border:1px solid black">
      <tr><td style="border:1px solid black;background-color:#dddddd"><b>Name</b></td><td colspan="2" style="border:1px solid black;background-color:#cce0ff"><b>Scores</b></td></tr>
      <tr><td style="border:1px solid black">Amine</td><td style="border:1px solid black">91</td><td style="border:1px solid black">88</td></tr>
      <tr><td style="border:1px solid black">Salma</td><td style="border:1px solid black">77</td><td style="border:1px solid black">95</td></tr>
    </table>
    <p>Text after the table.</p>"""
    story = pymupdf.Story(html=html, archive=arch)
    writer = pymupdf.DocumentWriter(str(path))
    more = 1
    while more:
        dev = writer.begin_page(PAGE)
        more, _ = story.place(PAGE + (54, 54, -54, -54))
        story.draw(dev)
        writer.end_page()
    writer.close()
    return path


def scanned(path: Path, source_builder, dpi: int = 200) -> Path:
    """Image-only PDF (no text layer): rasterise `source_builder`'s page, as a scanner would."""
    tmp = path.with_suffix(".src.pdf")
    source_builder(tmp)
    src = pymupdf.open(tmp)
    out = pymupdf.open()
    for page in src:
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        newp = out.new_page(width=page.rect.width, height=page.rect.height)
        newp.insert_image(newp.rect, pixmap=pix)
    out.save(path)
    return path
