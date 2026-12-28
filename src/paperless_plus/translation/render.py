"""Write a translated copy of a PDF."""

import os
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from functools import partial
from io import BytesIO
from pathlib import Path

import ocrmypdf
import pikepdf
import pypdfium2
from fpdf import FPDF
from pdfminer.pdfexceptions import PDFException
from pikepdf import ContentStreamInstruction
from pikepdf import Name
from pikepdf import Operator

from paperless_plus.translation import TranslationError
from paperless_plus.translation.layout import read_layout
from paperless_plus.translation.pixels import Pixels

FONT_DIR = "/usr/share/fonts/truetype/liberation"
RTL = {"ar", "fa", "he", "ur", "yi", "ps", "sd"}
SHOW_TEXT = {"Tj", "TJ", "'", '"'}
SMALLEST_SCALE = 0.55
MAX_PAGES = 100


@dataclass
class Report:
    pages: int = 0
    source: str = ""
    translated: int = 0
    # Blocks left in the original language, mostly to protect their numbers
    kept_original: int = 0
    # Blocks whose original text is painted over but still selectable below
    covered: int = 0
    shrunk: int = 0
    # Blocks which do not fit even in the smallest size
    overflow: int = 0
    skipped_rotated: int = 0


def _numbers(text):
    return re.findall(r"\d+", unicodedata.normalize("NFKC", text))


def _identifiers(text):
    return {
        re.sub(r"\W", "", token)
        for token in text.split()
        if re.search(r"\d", token) and re.search(r"[A-Z]", token)
    }


def keeps_numbers(original, translated):
    """
    Amounts, dates and identifiers must survive, though a translation may move
    them or use other separators, such as "1.234,50" and "1 234,50".
    """
    before, after = _numbers(original), _numbers(translated)
    if sorted(before) != sorted(after) and "".join(before) != "".join(after):
        return False
    letters = re.sub(r"\W", "", translated)
    return all(identifier in letters for identifier in _identifiers(original))


def _family(name):
    name = name.lower()
    if re.search(r"courier|mono|consolas", name):
        family = "Mono"
    elif "sans" not in name and re.search(
        r"times|serif|roman|garamond|georgia|cambria|minion|palatino|bookman",
        name,
    ):
        family = "Serif"
    else:
        family = "Sans"
    bold = re.search(r"bold|black|heavy|demi", name)
    italic = re.search(r"italic|oblique", name)
    return family, bool(bold), bool(italic)


def _font_name(block):
    return next(char.fontname for char in block.chars if char.get_text().strip())


class Overlay:
    """All translated text, one page for each page of the document."""

    def __init__(self):
        self.pdf = FPDF(unit="pt")
        self.pdf.set_auto_page_break(auto=False)
        self.pdf.set_margin(0)
        self.pdf.c_margin = 0
        self.height = 0

    def add_page(self, width, height):
        self.pdf.add_page(format=(width, height))
        self.height = height

    def use_font(self, name):
        family, bold, italic = _family(name)
        style = {
            (False, False): "Regular",
            (True, False): "Bold",
            (False, True): "Italic",
            (True, True): "BoldItalic",
        }[bold, italic]
        key = f"{family}{style}"
        if key.lower() not in self.pdf.fonts:
            directory = Path(
                os.getenv("PAPERLESS_PLUS_TRANSLATE_FONT_DIR", FONT_DIR),
            )
            path = directory / f"Liberation{family}-{style}.ttf"
            if not path.is_file():
                # Installed with OCRmyPDF. Only one style, but always available
                path = Path(ocrmypdf.__file__).parent / "data" / "NotoSans-Regular.ttf"
            if not path.is_file():
                raise TranslationError(f"Font not found: {path}")
            self.pdf.add_font(key, fname=path)
        self.pdf.set_font(key, size=10)
        return self.pdf.fonts[key.lower()]

    def can_print(self, font_name, text):
        """Return False for a missing symbol, and fail for a missing alphabet."""
        cmap = self.use_font(font_name).cmap
        missing = {
            char for char in text if not char.isspace() and ord(char) not in cmap
        }
        letters = [char for char in missing if char.isalpha()]
        if letters:
            raise TranslationError(
                "The font has no letters for this language, for example "
                f"U+{ord(min(letters)):04X}.",
            )
        return not missing

    def width(self, text, size):
        self.pdf.set_font_size(size)
        return self.pdf.get_string_width(text)

    def rectangle(self, box, color):
        x0, y0, x1, y1 = box
        self.pdf.set_fill_color(*color)
        self.pdf.rect(x0, self.height - y1, x1 - x0, y1 - y0, style="F")

    def text(self, x, baseline, text, size, color):
        self.pdf.set_font_size(size)
        self.pdf.set_text_color(*color)
        self.pdf.text(x, self.height - baseline, text)


def _wrap(overlay, text, size, width):
    lines = [""]
    for word in text.split(" "):
        candidate = f"{lines[-1]} {word}".strip()
        if lines[-1] and overlay.width(candidate, size) > width:
            lines.append(word)
        else:
            lines[-1] = candidate
    fits = all(overlay.width(line, size) <= width + 0.5 for line in lines)
    return lines, fits


def _free_area(block, page, obstacles):
    """How far a longer translation may extend to the right and downwards."""
    x0, y0, x1, y1 = block.bbox
    margin = min((other.bbox[0] for other in page.blocks), default=0)
    right = max(x1, page.width - max(margin, 12))
    for left_edge, bottom, right_edge, top in obstacles:
        if min(top, y1) - max(bottom, y0) <= 0.1 * (y1 - y0):
            continue
        # The far side counts for boxes drawn around the text
        for edge in (left_edge, right_edge):
            if edge >= x1 - 1:
                right = min(right, max(x1, edge - 0.4 * block.size))
    left = x0
    if block.centered:
        middle = (x0 + x1) / 2
        left = min(x0, middle - (right - middle))
        right = 2 * middle - left
    lowest = max(y0 - max(block.leading, 0.5 * (y1 - y0)), 12)
    for left_edge, bottom, right_edge, top in obstacles:
        if min(right_edge, right) - max(left_edge, left) <= 1:
            continue
        for edge in (bottom, top):
            if edge <= y0 + 1:
                lowest = max(lowest, min(y0, edge + 1))
    return left, right, lowest


def _draw_block(overlay, block, text, page, obstacles, color, report):
    left, right, lowest = _free_area(block, page, obstacles)
    size = block.size
    first = block.lines[0].baseline
    # Room which the descenders of the last line use below its baseline
    descent = block.lines[-1].baseline - block.bbox[1]
    scale = 1.0
    while True:
        lines, fits = _wrap(overlay, text, size * scale, right - left)
        leading = block.leading * scale
        bottom = first - leading * (len(lines) - 1) - descent * scale
        if fits and bottom >= lowest - 0.5:
            break
        if scale <= SMALLEST_SCALE:
            report.overflow += 1
            break
        scale = round(scale - 0.05, 2)
    report.shrunk += scale < 1
    for number, line in enumerate(lines):
        x = left
        if block.centered:
            x += (right - left - overlay.width(line, size * scale)) / 2
        overlay.text(x, first - number * leading, line, size * scale, color)


def _rgb(char):
    color = getattr(char.graphicstate, "ncolor", None)
    values = color if isinstance(color, (tuple, list)) else (color,)
    if not values or not all(isinstance(value, (int, float)) for value in values):
        return (0, 0, 0)
    values = [min(max(float(value), 0), 1) for value in values]
    if len(values) == 1:
        values *= 3
    elif len(values) == 4:
        values = [(1 - value) * (1 - values[3]) for value in values[:3]]
    elif len(values) != 3:
        return (0, 0, 0)
    return tuple(round(value * 255) for value in values)


def _strip_stream(target, operators, layout):
    """Replace text operators by an equal movement without glyphs."""
    instructions = list(pikepdf.parse_content_stream(target))
    result = []
    count = 0
    for instruction in instructions:
        name = str(instruction.operator)
        if name not in SHOW_TEXT:
            result.append(instruction)
            continue
        operator = (operators["key"], count)
        count += 1
        if operator not in operators["remove"]:
            result.append(instruction)
            continue
        if name == '"':
            word, char, _ = instruction.operands
            result += [
                ContentStreamInstruction([word], Operator("Tw")),
                ContentStreamInstruction([char], Operator("Tc")),
            ]
        if name in {"'", '"'}:
            result.append(ContentStreamInstruction([], Operator("T*")))
        movement = round(layout.displacements[operator], 3)
        result.append(
            ContentStreamInstruction([pikepdf.Array([movement])], Operator("TJ")),
        )
    return pikepdf.unparse_content_stream(result)


def _count_text(target):
    return sum(
        str(instruction.operator) in SHOW_TEXT
        for instruction in pikepdf.parse_content_stream(target)
    )


def _removable(layout, selected, targets):
    """Operators which can go: only translated text, in a stream used once."""
    selected_ids = {id(char) for block in selected for char in block.chars}
    blocked = set()
    for page in layout.pages:
        for block in page.blocks:
            for char in block.chars:
                if id(char) not in selected_ids and char.get_text().strip():
                    blocked.add(char.operator)
    usable = {
        key
        for key, target in targets.items()
        if layout.executions.get(key) == 1
        and layout.operator_counts.get(key) == _count_text(target)
    }
    return {
        char.operator
        for block in selected
        for char in block.chars
        if char.operator not in blocked
        and char.operator in layout.displacements
        and char.operator[0] in usable
    }


def translate_pdf(
    source,
    target_file,
    provider,
    target,
    language="auto",
    max_pages=MAX_PAGES,
):
    """
    Write a translation of the PDF `source` to the binary file `target_file`.

    `provider` needs detect(text) and translate(texts, source, target).
    """
    if target.split("-")[0].lower() in RTL:
        raise TranslationError("Right-to-left languages are not supported yet.")
    source = Path(source)
    try:
        pdf = pikepdf.open(source)
    except pikepdf.PasswordError as exc:
        raise TranslationError("The PDF is protected by a password.") from exc
    except pikepdf.PdfError as exc:
        raise TranslationError("The PDF cannot be read.") from exc

    with pdf, pypdfium2.PdfDocument(source) as rendered:
        # Consecutive calls are for the same page. Keep only that one in memory
        @lru_cache(maxsize=1)
        def get_pixels(index):
            return Pixels(rendered, index)

        try:
            layout = read_layout(source, max_pages, get_pixels)
        except PDFException as exc:
            raise TranslationError("The PDF cannot be read.") from exc
        report = Report(
            pages=len(layout.pages),
            skipped_rotated=sum(page.skipped_rotated for page in layout.pages),
        )
        candidates = [
            (page, block)
            for page in layout.pages
            for block in page.blocks
            if block.translatable
        ]
        if not candidates:
            raise TranslationError(
                "The PDF contains no text to translate. Scans need OCR first.",
            )
        texts = [block.text for _, block in candidates]
        if language == "auto":
            language = provider.detect(" ".join(texts))
        report.source = language
        if language.split("-")[0].lower() in RTL:
            raise TranslationError("Right-to-left languages are not supported yet.")
        if language.lower() == target.lower():
            raise TranslationError(f"The document is already in language {target}.")

        overlay = Overlay()
        chosen = {}
        translations = provider.translate(texts, language, target)
        for (page, block), original, text in zip(
            candidates,
            texts,
            translations,
            strict=True,
        ):
            text = re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip()
            if text == original:
                # Names and codes. Nothing to replace
                continue
            if (
                not text
                or not keeps_numbers(original, text)
                or not overlay.can_print(_font_name(block), text)
            ):
                report.kept_original += 1
                continue
            chosen[id(block)] = text
        selected = [block for _, block in candidates if id(block) in chosen]
        report.translated = len(selected)
        if not selected:
            raise TranslationError("The translation does not differ from the original.")

        pages = {page.objgen[0]: page for page in pdf.pages}
        targets = {("page", page.page_id): pages[page.page_id] for page in layout.pages}
        for kind, number in layout.executions:
            if kind == "form" and number:
                form = pdf.get_object(number, 0)
                if form.get("/Subtype") == Name.Form:
                    targets[kind, number] = form
        remove = _removable(layout, selected, targets)

        for index, page in enumerate(layout.pages):
            overlay.add_page(page.width, page.height)
            _draw_page(
                overlay,
                page,
                partial(get_pixels, index),
                chosen,
                remove,
                report,
            )

        for key in {operator[0] for operator in remove}:
            stream = _strip_stream(
                targets[key],
                {"key": key, "remove": remove},
                layout,
            )
            if key[0] == "page":
                targets[key].Contents = pdf.make_stream(stream)
            else:
                targets[key].write(stream)

        with pikepdf.open(BytesIO(bytes(overlay.pdf.output()))) as drawn:
            for page, drawn_page in zip(layout.pages, drawn.pages, strict=True):
                target_page = pages[page.page_id]
                form = pdf.copy_foreign(drawn_page.as_form_xobject())
                name = target_page.add_resource(form, Name.XObject)
                matrix = pikepdf.Matrix(*page.ctm).inverse()
                target_page.contents_add(b"q\n", prepend=True)
                target_page.contents_add(
                    b"\nQ\nq %s cm %s Do Q\n" % (matrix.encode(), str(name).encode()),
                )
            # The outline and tags still describe the original language
            pdf.Root.Lang = pikepdf.String(target)
            pdf.save(target_file)
    return report


def _draw_page(overlay, page, pixels, chosen, remove, report):
    blocks = [block for block in page.blocks if id(block) in chosen]
    prepared = []
    for block in blocks:
        visible = [char for char in block.chars if char.get_text().strip()]
        removed = all(char.operator in remove for char in visible)
        color = _rgb(visible[0])
        if block.hidden or not removed:
            for line in block.lines:
                x0, y0, x1, y1 = line.bbox
                paper, ink = pixels().colors(line.bbox)
                overlay.rectangle((x0 - 1, y0 - 1, x1 + 1, y1 + 1), paper)
            color = ink if block.hidden else color
        report.covered += not removed
        prepared.append((block, _font_name(block), color))

    for block, font_name, color in prepared:
        overlay.use_font(font_name)
        text = chosen[id(block)]
        obstacles = [
            *page.obstacles,
            *(other.bbox for other in page.blocks if other is not block),
        ]
        _draw_block(overlay, block, text, page, obstacles, color, report)
