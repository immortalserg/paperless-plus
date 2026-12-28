"""The rendered page, for text which is only visible as part of an image."""

import numpy as np
import pypdfium2

SCALE = 2.0
INK = 110
# Usual proportions of letters, relative to the font size
CAPITAL_HEIGHT = 0.72
SMALL_HEIGHT = 0.52


class Pixels:
    def __init__(self, document: pypdfium2.PdfDocument, index: int):
        page = document[index]
        # Coordinates count from the media box, but the crop box is rendered
        page.set_cropbox(*page.get_mediabox())
        self.image = np.asarray(page.render(scale=SCALE).to_pil().convert("RGB"))
        self.rows, self.columns = self.image.shape[:2]

    def _row(self, y):
        return min(max(round(self.rows - y * SCALE), 0), self.rows - 1)

    def _area(self, box):
        left = min(max(int(box[0] * SCALE), 0), self.columns - 1)
        right = min(max(int(box[2] * SCALE) + 1, left + 1), self.columns)
        top = self._row(box[3])
        bottom = min(max(self._row(box[1]) + 1, top + 1), self.rows)
        return left, right, top, bottom

    def colors(self, box):
        """Return the color of the paper in a box and the color of its text."""
        left, right, top, bottom = self._area(box)
        area = self.image[top:bottom, left:right].reshape(-1, 3).astype(int)
        # Paper covers more of a line than ink, and is mostly even
        values, counts = np.unique(area // 16, axis=0, return_counts=True)
        shade = values[counts.argmax()]
        paper = np.median(area[(area // 16 == shade).all(axis=1)], axis=0)
        distance = np.abs(area - paper).sum(axis=1)
        ink = area[distance >= np.quantile(distance, 0.95)]
        return (
            tuple(int(value) for value in paper),
            tuple(int(value) for value in np.median(ink, axis=0)),
        )

    def measure(self, text, box, baseline, size):
        """
        Return the box and font size of a line as printed. OCR positions words
        well, but its font size often differs from the letters on the paper.
        """
        paper, _ = self.colors(box)
        left, right, _, _ = self._area(box)
        difference = np.abs(self.image[:, left:right].astype(int) - paper).sum(axis=2)
        inked = (difference > INK).any(axis=1)
        gap = max(round(0.08 * size * SCALE), 1)

        def edge(row, step, limit):
            last = row
            while abs(row - last) <= gap and abs(row - start) <= limit:
                if not 0 <= row < self.rows:
                    break
                if inked[row]:
                    last = row
                row += step
            return last

        start = self._row(baseline + 0.2 * size)
        top = edge(start, -1, 2.0 * size * SCALE)
        bottom = edge(start, 1, 0.9 * size * SCALE)
        y1 = (self.rows - top) / SCALE
        y0 = (self.rows - bottom - 1) / SCALE
        tall = any(
            char.isupper() or char.isdigit() or char in "bdfhklt" for char in text
        )
        measured = (y1 - baseline) / (CAPITAL_HEIGHT if tall else SMALL_HEIGHT)
        if not 0.7 * size <= measured <= 2.2 * size:
            measured = size
        return (box[0], min(y0, box[1]), box[2], max(y1, box[3])), measured
