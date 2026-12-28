# ruff: noqa: RUF001
from io import BytesIO
from io import StringIO
from pathlib import Path

import httpx
import ocrmypdf
import pikepdf
import pypdfium2
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from fpdf import FPDF
from PIL import ImageChops

from paperless_plus.translation import TranslationError
from paperless_plus.translation.provider import BATCH_CHARACTERS
from paperless_plus.translation.provider import LibreTranslate
from paperless_plus.translation.provider import split_long
from paperless_plus.translation.render import keeps_numbers
from paperless_plus.translation.render import translate_pdf

FONT = Path(ocrmypdf.__file__).parent / "data" / "NotoSans-Regular.ttf"
PARAGRAPH = (
    "Nous vous prions de trouver ci-joint la facture relative aux soins reçus le "
    "12.03.2026 dans notre établissement. Le montant est à régler dans un délai de "
    "trente jours à compter de la date de réception."
)
RUSSIAN = {
    "Clinique": "Клиника",
    "Désignation": "Наименование",
    "Total à payer": "Итого к оплате",
    PARAGRAPH: (
        "Направляем вам счёт за медицинские услуги, оказанные 12.03.2026 в нашем "
        "учреждении. Сумму необходимо оплатить в течение тридцати дней с даты "
        "получения счёта."
    ),
}


class Provider:
    def __init__(self, translations=RUSSIAN):
        self.translations = translations
        self.seen = []

    def detect(self, text):
        return "fr"

    def translate(self, texts, source, target):
        self.seen += texts
        return [self.translations.get(text, text) for text in texts]


def create(path, *, mode=None):
    pdf = FPDF(unit="pt", format="A4")
    pdf.add_font("Noto", fname=FONT)
    pdf.add_page()
    pdf.set_fill_color(30, 70, 140)
    pdf.rect(0, 0, 595, 60, "F")
    if mode:
        pdf.text_mode = mode
    pdf.set_font("Noto", size=20)
    pdf.set_text_color(255)
    pdf.text(40, 40, "Clinique")
    pdf.set_text_color(0)
    pdf.set_font("Noto", size=11)
    pdf.set_xy(40, 100)
    pdf.multi_cell(500, 15, PARAGRAPH, align="L")
    for y, name, amount in (
        (250, "Désignation", "42,10 EUR"),
        (274, "Total à payer", "169,60 EUR"),
    ):
        pdf.rect(40, y, 200, 24)
        pdf.rect(240, y, 100, 24)
        pdf.text(46, y + 16, name)
        pdf.text(246, y + 16, amount)
    pdf.output(path)
    return path


@pytest.fixture
def invoice(tmp_path):
    return create(tmp_path / "invoice.pdf")


def translate(path, provider=None, target="ru", **kwargs):
    output = BytesIO()
    report = translate_pdf(path, output, provider or Provider(), target, **kwargs)
    return report, output.getvalue()


def text_of(content, page=0):
    with pypdfium2.PdfDocument(content) as document:
        text = document[page].get_textpage().get_text_bounded()
    return " ".join(text.split())


def image_of(content, page=0):
    with pypdfium2.PdfDocument(content) as document:
        return document[page].render(scale=1).to_pil().convert("RGB")


class TestTranslatePdf:
    def test_text_is_replaced_and_source_kept(self, invoice):
        before = invoice.read_bytes()
        provider = Provider()
        report, content = translate(invoice, provider)
        assert invoice.read_bytes() == before
        assert (report.translated, report.covered, report.overflow) == (4, 0, 0)
        # Paragraphs are one segment, amounts are not sent at all
        assert sorted(provider.seen) == sorted(RUSSIAN)
        text = text_of(content)
        for original, translated in RUSSIAN.items():
            assert original not in text
            assert translated in text
        assert "42,10 EUR" in text
        assert "169,60 EUR" in text

    def test_graphics_and_amounts_do_not_change(self, invoice):
        _, content = translate(invoice)
        original, translated = image_of(invoice), image_of(content)
        for area in ((236, 240, 360, 310), (0, 320, 595, 842), (300, 0, 595, 60)):
            difference = ImageChops.difference(
                original.crop(area),
                translated.crop(area),
            )
            assert difference.getbbox() is None

    def test_invisible_text_is_painted_over(self, tmp_path):
        printed = create(tmp_path / "printed.pdf")
        layer = create(tmp_path / "layer.pdf", mode="INVISIBLE")
        scan = tmp_path / "scan.pdf"
        with pikepdf.open(layer) as pdf:
            picture = BytesIO()
            with pypdfium2.PdfDocument(printed) as document:
                document[0].render(scale=2).to_pil().convert("RGB").save(
                    picture,
                    format="JPEG",
                    quality=95,
                )
            image = pdf.make_stream(
                picture.getvalue(),
                Type=pikepdf.Name.XObject,
                Subtype=pikepdf.Name.Image,
                Width=1191,
                Height=1684,
                ColorSpace=pikepdf.Name.DeviceRGB,
                BitsPerComponent=8,
                Filter=pikepdf.Name.DCTDecode,
            )
            page = pdf.pages[0]
            name = page.add_resource(image, pikepdf.Name.XObject)
            width, height = page.mediabox[2], page.mediabox[3]
            page.contents_add(
                f"\nq {width} 0 0 {height} 0 0 cm {name} Do Q\n".encode(),
            )
            pdf.save(scan)

        report, content = translate(scan)
        assert (report.translated, report.covered) == (4, 0)
        text = text_of(content)
        assert "Клиника" in text
        assert "Clinique" not in text
        picture = image_of(content)
        # White letters on the blue header, and no rest of the longer original
        header = picture.crop((40, 22, 140, 48)).getcolors(maxcolors=100000)
        assert any(min(color) > 200 for _, color in header)
        assert any(color[2] > 110 and color[0] < 60 for _, color in header)

    @pytest.mark.parametrize("rotate", [0, 90, 180, 270])
    def test_page_geometry(self, invoice, tmp_path, rotate):
        """A rotated page with an offset looks like the plain page."""
        path = tmp_path / "rotated.pdf"
        with pikepdf.open(invoice) as pdf:
            page = pdf.pages[0]
            width, height = float(page.mediabox[2]), float(page.mediabox[3])
            matrix, box = {
                0: ((1, 0, 0, 1, 0, 0), (width, height)),
                90: ((0, 1, -1, 0, height, 0), (height, width)),
                180: ((-1, 0, 0, -1, width, height), (width, height)),
                270: ((0, -1, 1, 0, 0, width), (height, width)),
            }[rotate]
            numbers = " ".join(str(number) for number in matrix)
            page.contents_add(
                f"q 1 0 0 1 100 50 cm {numbers} cm\n".encode(),
                prepend=True,
            )
            page.contents_add(b"\nQ")
            page.MediaBox = [100, 50, 100 + box[0], 50 + box[1]]
            page.Rotate = rotate
            pdf.save(path)
        report, content = translate(path)
        assert report.translated == 4
        difference = ImageChops.difference(
            image_of(content).resize((595, 842)),
            image_of(translate(invoice)[1]).resize((595, 842)),
        )
        assert max(high for _, high in difference.resize((60, 84)).getextrema()) < 60

    def test_text_in_a_shared_form_is_covered(self, invoice, tmp_path):
        path = tmp_path / "forms.pdf"
        with pikepdf.open(invoice) as source, pikepdf.new() as pdf:
            form = pdf.copy_foreign(source.pages[0].as_form_xobject())
            for _ in range(2):
                pdf.add_blank_page(page_size=(595.28, 841.89))
                name = pdf.pages[-1].add_resource(form, pikepdf.Name.XObject)
                pdf.pages[-1].contents_add(f"q {name} Do Q".encode())
            pdf.save(path)
        report, content = translate(path)
        assert (report.pages, report.translated, report.covered) == (2, 8, 8)
        assert "Клиника" in text_of(content, 1)

    def test_changed_numbers_keep_the_original(self, invoice):
        provider = Provider(
            {**RUSSIAN, PARAGRAPH: RUSSIAN[PARAGRAPH].replace("12.03", "12.08")},
        )
        report, content = translate(invoice, provider)
        assert (report.translated, report.kept_original) == (3, 1)
        assert PARAGRAPH in text_of(content)

    def test_long_translation_stays_in_its_cell(self, invoice):
        report, content = translate(
            invoice,
            Provider({"Désignation": "Очень длинное наименование услуги " * 2}),
        )
        assert report.shrunk == 1
        with pypdfium2.PdfDocument(content) as document:
            page = document[0].get_textpage()
            found = page.search("Очень").get_next()
            for index in range(found[0], found[0] + 60):
                assert page.get_charbox(index)[2] <= 241

    @pytest.mark.parametrize(
        ("target", "message"),
        [("fr", "already"), ("ar", "Right-to-left"), ("ja", "no letters")],
    )
    def test_unsupported_languages(self, invoice, target, message):
        with pytest.raises(TranslationError, match=message):
            translate(invoice, Provider({"Clinique": "診療所"}), target)

    def test_unusable_documents(self, invoice, tmp_path):
        with pytest.raises(TranslationError, match="does not differ"):
            translate(invoice, Provider({}))
        with pytest.raises(TranslationError, match="more than 0 pages"):
            translate(invoice, max_pages=0)
        broken = tmp_path / "broken.pdf"
        broken.write_bytes(b"no pdf")
        with pytest.raises(TranslationError, match="cannot be read"):
            translate(broken)
        with pikepdf.new() as pdf:
            pdf.add_blank_page()
            pdf.save(broken)
        with pytest.raises(TranslationError, match="no text"):
            translate(broken)
        with pikepdf.open(invoice) as pdf:
            pdf.save(broken, encryption=pikepdf.Encryption(user="a", owner="b"))
        with pytest.raises(TranslationError, match="password"):
            translate(broken)


@pytest.mark.parametrize(
    ("original", "translated", "expected"),
    [
        ("Total 1.234,50 EUR", "Итого 1 234,50 EUR", True),
        ("le 12.03.2026 à 9 h", "в 9 ч 12.03.2026", True),
        ("Total 1.234,50 EUR", "Итого 1.234,05 EUR", False),
        ("Page 2", "Страница", False),
        ("IBAN LU28 0019", "IBAN LU28 0019", True),
        ("IBAN LU28 0019", "IBAN ЛУ28 0019", False),
    ],
)
def test_keeps_numbers(original, translated, expected):
    assert keeps_numbers(original, translated) == expected


class TestLibreTranslate:
    def client(self, **kwargs):
        self.sleeps = []
        return LibreTranslate(
            "http://translate:5000/",
            sleep=self.sleeps.append,
            **kwargs,
        )

    def test_batches_keep_order_and_long_text(self, httpx_mock):
        def answer(request):
            import json

            data = json.loads(request.content)
            assert len(data["q"]) <= 25
            assert sum(map(len, data["q"])) <= BATCH_CHARACTERS
            assert (data["source"], data["target"]) == ("fr", "ru")
            assert data["api_key"] == "secret"
            return httpx.Response(
                200,
                json={"translatedText": [t.upper() for t in data["q"]]},
            )

        httpx_mock.add_callback(answer, is_reusable=True)
        long_text = "Une phrase assez longue. " * 400
        texts = [f"texte {number}" for number in range(60)] + [long_text, "texte 1"]
        result = self.client(api_key="secret").translate(texts, "fr", "ru")
        assert result == [text.strip().upper() for text in texts]
        assert sum(len(r.content) for r in httpx_mock.get_requests()) < 30000

    def test_split_without_spaces(self):
        assert "".join(split_long("x" * 25, 10)) == "x" * 25

    def test_retries(self, httpx_mock):
        httpx_mock.add_exception(httpx.ConnectError("private text"))
        httpx_mock.add_response(status_code=429)
        httpx_mock.add_response(json=[{"language": "fr"}])
        assert self.client().detect("Bonjour") == "fr"
        assert self.sleeps == [2, 4]

    def test_errors(self, httpx_mock):
        httpx_mock.add_exception(httpx.ConnectError("private text"), is_reusable=True)
        with pytest.raises(TranslationError, match=r"not available: ConnectError$"):
            self.client().detect("Bonjour")

    def test_refused_and_unexpected_answers(self, httpx_mock):
        httpx_mock.add_response(status_code=400, json={"error": "xx is not supported"})
        with pytest.raises(TranslationError, match="xx is not supported"):
            self.client().translate(["a"], "fr", "xx")
        httpx_mock.add_response(json={"translatedText": []})
        with pytest.raises(TranslationError, match="unexpected"):
            self.client().translate(["a"], "fr", "ru")
        httpx_mock.add_response(json=[])
        with pytest.raises(TranslationError, match="not detected"):
            self.client().detect("a")
        with pytest.raises(TranslationError, match="Invalid language"):
            self.client().translate(["a"], "fr", "../ru")
        with pytest.raises(TranslationError, match="PAPERLESS_PLUS_TRANSLATE_URL"):
            LibreTranslate(None)


@pytest.mark.django_db
class TestCommand:
    @pytest.fixture
    def document(self, settings, tmp_path, monkeypatch):
        from paperless_testing.factories import DocumentFactory

        settings.ORIGINALS_DIR = tmp_path
        create(tmp_path / "a.pdf")
        monkeypatch.setenv("PAPERLESS_PLUS_TRANSLATE_URL", "http://translate:5000")
        monkeypatch.setattr(LibreTranslate, "detect", lambda *_: "fr")
        monkeypatch.setattr(
            LibreTranslate,
            "translate",
            lambda _, *args: Provider().translate(*args),
        )
        return DocumentFactory(filename="a.pdf", mime_type="application/pdf")

    def call(self, pk, output, target="ru"):
        out = StringIO()
        call_command(
            "document_translate",
            pk,
            target=target,
            output=str(output),
            stdout=out,
        )
        return out.getvalue()

    def test_writes_a_new_file(self, document, tmp_path):
        output = tmp_path / "translated.pdf"
        assert "translated: 4" in self.call(document.pk, output)
        content = output.read_bytes()
        assert "Клиника" in text_of(content)
        with pytest.raises(CommandError, match="already exists"):
            self.call(document.pk, output)
        assert output.read_bytes() == content

    def test_failure_leaves_no_file(self, document, tmp_path):
        output = tmp_path / "translated.pdf"
        with pytest.raises(CommandError, match="already in language"):
            self.call(document.pk, output, target="fr")
        assert not output.exists()
        with pytest.raises(CommandError, match="does not exist"):
            self.call(document.pk + 1, output)
        document.mime_type = "text/plain"
        document.save()
        with pytest.raises(CommandError, match="no PDF"):
            self.call(document.pk, output)
