"""
Text blocks with their position, read with pdfminer.

Every character remembers the text operator which painted it, so the renderer can
remove exactly the translated text from the page and keep everything else.
"""

import re
from collections import Counter
from dataclasses import dataclass
from dataclasses import field
from functools import partial
from statistics import median

from pdfminer.converter import PDFLayoutAnalyzer
from pdfminer.layout import LAParams
from pdfminer.layout import LTChar
from pdfminer.layout import LTCurve
from pdfminer.layout import LTImage
from pdfminer.layout import LTPage
from pdfminer.layout import LTTextBox
from pdfminer.layout import LTTextLine
from pdfminer.pdfinterp import PDFPageInterpreter
from pdfminer.pdfinterp import PDFResourceManager
from pdfminer.pdfpage import PDFPage

from paperless_plus.translation import TranslationError

INVISIBLE = 3
LIGATURES = {
    0xFB00: "ff",
    0xFB01: "fi",
    0xFB02: "fl",
    0xFB03: "ffi",
    0xFB04: "ffl",
    0xFB05: "st",
    0xFB06: "st",
    0x00AD: None,
}
# Two letters in a row, in a token without digits, make a segment translatable
WORD = re.compile(r"^\W*[^\W\d_]{2,}")
CODE = re.compile(r"^(?:[A-Z]{3}|\S+@\S+|(?:https?://|www\.)\S+)$")

# Bullets, numbers and codes which begin the entries of a list
ITEM = re.compile(r"^(?:[-\u2013\u2022\u25aa*]\s|\S*\d)")


@dataclass
class Line:
    text: str
    bbox: tuple
    baseline: float
    size: float
    chars: list
    # Printed as part of an image, with invisible text from OCR above
    hidden: bool = False


@dataclass
class Block:
    lines: list
    centered: bool = False

    @property
    def bbox(self):
        boxes = [line.bbox for line in self.lines]
        return (
            min(box[0] for box in boxes),
            min(box[1] for box in boxes),
            max(box[2] for box in boxes),
            max(box[3] for box in boxes),
        )

    @property
    def size(self):
        return median(line.size for line in self.lines)

    @property
    def leading(self):
        if len(self.lines) < 2:
            return self.size * 1.2
        span = self.lines[0].baseline - self.lines[-1].baseline
        return span / (len(self.lines) - 1)

    @property
    def chars(self):
        return [char for line in self.lines for char in line.chars]

    @property
    def text(self):
        text = self.lines[0].text
        for line in self.lines[1:]:
            if re.search(r"[^\W\d_]-$", text) and line.text[:1].islower():
                text = text[:-1] + line.text
            else:
                text = f"{text} {line.text}"
        return text

    @property
    def translatable(self):
        if "(cid:" in self.text:
            # The PDF does not say which letters these glyphs are
            return False
        return any(
            WORD.match(token)
            and not CODE.match(token)
            and not any(char.isdigit() for char in token)
            and not (self.hidden and sum(char.isalpha() for char in token) < 3)
            for token in self.text.split()
        )

    @property
    def hidden(self):
        return any(line.hidden for line in self.lines)


@dataclass
class PageLayout:
    page_id: int
    width: float
    height: float
    ctm: tuple
    blocks: list = field(default_factory=list)
    # Boxes which text must not grow into: other text, images and drawn lines
    obstacles: list = field(default_factory=list)
    skipped_rotated: int = 0


class _Device(PDFLayoutAnalyzer):
    def __init__(self, manager):
        super().__init__(manager, laparams=None)
        self.pages = []
        self.operator = None
        self.stream = None
        self.displacements = {}
        self.operator_counts = {}
        self.executions = Counter()
        self.page_ctm = None

    def begin_page(self, page, ctm):
        super().begin_page(page, ctm)
        self.page_ctm = ctm

    # Text in forms belongs to the page like any other text
    def begin_figure(self, name, bbox, matrix):
        pass

    def end_figure(self, _):
        pass

    def render_image(self, name, stream):
        self.cur_item.add(LTImage(name, stream, (*self.ctm[4:], *self._corner())))

    def _corner(self):
        a, b, c, d, e, f = self.ctm
        return (a + c + e, b + d + f)

    def render_char(self, matrix, font, fontsize, scaling, rise, cid, ncs, state):
        advance = super().render_char(
            matrix,
            font,
            fontsize,
            scaling,
            rise,
            cid,
            ncs,
            state,
        )
        char = self.cur_item._objs[-1]
        char.operator = self.operator
        char.invisible = self.invisible
        char.effective_size = abs(fontsize * matrix[3])
        char.baseline = matrix[5]
        char.level = (
            # OCR text follows slightly skewed lines of a scan
            abs(matrix[1]) < (0.1 if self.invisible else 1e-3) * abs(matrix[0])
            and abs(matrix[2]) < 0.4 * abs(matrix[3])
            and matrix[0] * fontsize > 0
            and matrix[3] * fontsize > 0
        )
        return advance

    def receive_layout(self, page):
        self.pages.append((page, self.page_ctm))


class _Interpreter(PDFPageInterpreter):
    def render_contents(self, resources, streams, ctm=(1, 0, 0, 1, 0, 0)):
        self.stream_key = self.device.stream
        self.count = 0
        super().render_contents(resources, streams, ctm)
        self.device.operator_counts[self.stream_key] = self.count

    def process_page(self, page):
        self.device.stream = ("page", page.pageid)
        self.device.executions[self.device.stream] += 1
        super().process_page(page)

    def do_TJ(self, seq):
        state = self.textstate
        operator = (self.stream_key, self.count)
        self.count += 1
        self.device.operator = operator
        self.device.invisible = state.render == INVISIBLE
        start = state.linematrix
        super().do_TJ(seq)
        scale = state.fontsize * state.scaling * 0.01 if state.font else 0
        if scale and not state.font.is_vertical():
            # The same movement without glyphs, as a number inside TJ
            self.device.displacements[operator] = (
                -(state.linematrix[0] - start[0]) * 1000 / scale
            )

    def do_Do(self, xobjid_arg):
        xobj = self.xobjmap.get(getattr(xobjid_arg, "name", None))
        key = ("form", getattr(xobj, "objid", None))
        self.device.stream = key
        self.device.executions[key] += 1
        super().do_Do(xobjid_arg)
        # The form changed the matrix of the device
        self.device.set_ctm(self.ctm)


def _segments(item, edges):
    """
    Split a line at drawn vertical lines and wide gaps, where a new table cell or
    column begins. OCR bridges such gaps with stretched spaces.
    """
    segment = []
    previous = None
    for char in item:
        if isinstance(char, LTChar) and char.get_text().strip():
            if previous is not None and (
                char.x0 - previous.x1 > 2.5 * char.effective_size
                or any(
                    previous.x1 - 1 <= edge <= char.x0 + 1
                    for edge, bottom, top in edges
                    if bottom <= char.baseline <= top
                )
            ):
                yield segment
                segment = []
            previous = char
        segment.append(char)
    yield segment


def _line(segment, pixels):
    chars = [char for char in segment if isinstance(char, LTChar)]
    visible = [char for char in chars if char.get_text().strip()]
    text = re.sub(
        r"\s+",
        " ",
        "".join(char.get_text() for char in segment).translate(LIGATURES),
    ).strip()
    if not text or not visible:
        return None
    line = Line(
        text=text,
        bbox=(
            min(char.x0 for char in visible),
            min(char.y0 for char in visible),
            max(char.x1 for char in visible),
            max(char.y1 for char in visible),
        ),
        baseline=median(char.baseline for char in visible),
        size=median(char.effective_size for char in visible),
        chars=chars,
    )
    if any(char.invisible for char in visible):
        line.hidden = True
        line.bbox, line.size = pixels().measure(
            text,
            line.bbox,
            line.baseline,
            line.size,
        )
    return line


def _continues(line, following, right):
    """
    A paragraph goes on if the first word of the next line did not fit any more.
    Otherwise the author ended the line, as in addresses and table cells.
    """
    tolerance = 0.35 if line.hidden else 0.15
    if abs(line.size - following.size) > tolerance * line.size:
        return False
    gap = line.baseline - following.baseline
    if not 0 < gap < 1.9 * line.size:
        return False
    if abs(line.bbox[0] - following.bbox[0]) > 2.5 * line.size:
        return False
    if CODE.match(line.text.split()[0]) or CODE.match(following.text.split()[0]):
        return False
    if ITEM.match(line.text) and ITEM.match(following.text):
        return False
    if len(line.text) < 30 and not following.text[:1].islower():
        return False
    average = (following.bbox[2] - following.bbox[0]) / len(following.text)
    word = len(following.text.split()[0]) * average
    return line.bbox[2] + word + 0.5 * line.size >= right


def _is_centered(lines, width):
    middles = [(line.bbox[0] + line.bbox[2]) / 2 for line in lines]
    if len(lines) == 1:
        return abs(middles[0] - width / 2) < 3 and lines[0].bbox[0] > width * 0.2
    return (
        max(middles) - min(middles) < 2
        and max(line.bbox[0] for line in lines) - min(line.bbox[0] for line in lines)
        > 3
    )


def _blocks(box, width, edges, pixels):
    lines = []
    cells = []
    for item in box:
        if not isinstance(item, LTTextLine):
            continue
        parts = (_line(segment, pixels) for segment in _segments(item, edges))
        segments = [line for line in parts if line]
        # A split line belongs to a table, not to the paragraph around it
        (lines if len(segments) == 1 else cells).extend(segments)
    return [*_paragraphs(lines, width), *(Block([cell]) for cell in cells)]


def _paragraphs(lines, width):
    if not lines:
        return []
    if len(lines) > 1 and _is_centered(lines, width):
        return [Block(lines, centered=True)]
    blocks = [Block([lines[0]])]
    for line in lines[1:]:
        # The widest line which starts at the same position shows the text width
        right = max(
            other.bbox[2]
            for other in lines
            if abs(other.bbox[0] - line.bbox[0]) <= 2.5 * line.size
        )
        if _continues(blocks[-1].lines[-1], line, right):
            blocks[-1].lines.append(line)
        else:
            blocks.append(Block([line]))
    for block in blocks:
        block.centered = _is_centered(block.lines, width)
    return blocks


def _layout(page, ctm, pixels):
    result = PageLayout(page.pageid, page.width, page.height, ctm)
    flat = LTPage(page.pageid, page.bbox, page.rotate)
    for item in page:
        if isinstance(item, LTChar):
            if item.level:
                flat.add(item)
            else:
                result.skipped_rotated += 1
                result.obstacles.append(item.bbox)
        elif isinstance(item, (LTCurve, LTImage)):
            result.obstacles.append(item.bbox)
    edges = [
        (edge, bottom, top)
        for left, bottom, right, top in result.obstacles
        for edge in (left, right)
    ]
    flat.analyze(LAParams(boxes_flow=None, line_margin=1.0))
    for item in flat:
        if isinstance(item, LTTextBox):
            result.blocks += _blocks(item, page.width, edges, pixels)
    return result


@dataclass
class DocumentLayout:
    pages: list
    displacements: dict
    operator_counts: dict
    executions: dict


def read_layout(path, max_pages, get_pixels):
    """Read all pages. `get_pixels(index)` renders one if it was scanned."""
    manager = PDFResourceManager()
    device = _Device(manager)
    interpreter = _Interpreter(manager, device)
    with path.open("rb") as file:
        for number, page in enumerate(PDFPage.get_pages(file), start=1):
            if number > max_pages:
                raise TranslationError(
                    f"The document has more than {max_pages} pages.",
                )
            interpreter.process_page(page)
            # The object number identifies the page again in pikepdf
            device.pages[-1][0].pageid = page.pageid
    return DocumentLayout(
        [
            _layout(page, ctm, partial(get_pixels, index))
            for index, (page, ctm) in enumerate(device.pages)
        ],
        device.displacements,
        device.operator_counts,
        device.executions,
    )
