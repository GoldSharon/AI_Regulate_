"""Regenerate the three fictional circulars: python3 build_fixtures.py (ReportLab)."""

import hashlib
import json
from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas


DATA = Path(__file__).resolve().parent / 'data'
PAPER, INK, MUTED = '#FCFBF7', '#172822', '#4F5F58'
WIDTH, HEIGHT = letter
LEFT, RIGHT = 46, WIDTH - 46


def text(canvas, x, y, value, font='Helvetica', size=11, colour=INK):
    canvas.setFillColor(HexColor(colour))
    canvas.setFont(font, size)
    canvas.drawString(x, y, value)


def page(canvas, source, number, section):
    accent = source['colour']
    canvas.setFillColor(HexColor(PAPER))
    canvas.rect(0, 0, WIDTH, HEIGHT, fill=1, stroke=0)
    canvas.setFillColor(HexColor(accent))
    canvas.rect(0, HEIGHT - 9, WIDTH, 9, fill=1, stroke=0)
    text(canvas, LEFT, 740, 'CLAUSEWORK LAB   /   SIMULATION LIBRARY', 'Helvetica-Bold', 9, accent)
    text(canvas, LEFT, 683, f"{source['regulator']}   /   SCENARIO {source['edition']}", 'Helvetica-Bold', 11, MUTED)
    text(canvas, LEFT, 639, source['title'], 'Times-Bold', 35)
    text(canvas, LEFT, 607, source['intro'], size=10.5, colour=MUTED)
    canvas.setStrokeColor(HexColor(accent))
    canvas.line(LEFT, 576, RIGHT, 576)
    text(canvas, LEFT, 541, f'PART  0{number}', 'Helvetica-Bold', 9, accent)
    text(canvas, LEFT, 505, section, 'Times-Bold', 24)
    position = 426
    for clause in (item for item in source['clauses'] if item['page'] == number):
        text(canvas, LEFT, position, 'Clause ' + clause['clause'], 'Helvetica-Bold', 10, accent)
        quote = clause['quote']
        if stringWidth(quote, 'Helvetica', 11.5) > RIGHT - LEFT:
            raise ValueError(f"Clause {clause['clause']} is too wide; rework the fixture, not the extracted quote.")
        text(canvas, LEFT, position - 28, quote, size=11.5)
        position -= 106
    canvas.line(LEFT, 110, RIGHT, 110)
    text(canvas, LEFT, 88, 'FICTIONAL TRAINING CIRCULAR', 'Helvetica-Bold', 9, accent)
    text(canvas, LEFT, 65, 'Invented for a software demonstration. Not issued by a regulator; not legal guidance.', size=9, colour=MUTED)
    text(canvas, RIGHT - 30, 88, f'{number} / {len(source["sections"])}', 'Helvetica-Bold', 9, accent)
    canvas.showPage()


def build():
    output = DATA / 'circulars'
    output.mkdir(exist_ok=True)
    digests = {}
    for source in json.loads((DATA / 'circulars.json').read_text(encoding='utf-8')):
        destination = output / source['filename']
        canvas = Canvas(str(destination), pagesize=letter, invariant=1, pageCompression=1)
        canvas.setTitle('Fictional circular: ' + source['title'])
        canvas.setAuthor('Clausework Lab / Fictional training materials')
        canvas.setSubject('Mock scenario; not issued by RBI, SEBI or IRDAI.')
        for number, section in enumerate(source['sections'], 1):
            page(canvas, source, number, section)
        canvas.save()
        digests[source['id']] = hashlib.sha256(destination.read_bytes()).hexdigest()
    (output / 'checksums.json').write_text(json.dumps(digests, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    build()
