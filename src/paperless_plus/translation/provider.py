"""LibreTranslate client for many short text segments."""

import re
import time
from itertools import groupby

import httpx

from paperless_plus.translation import TranslationError

LANGUAGE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")
BATCH_SEGMENTS = 25
BATCH_CHARACTERS = 4000
DETECT_CHARACTERS = 2000
ATTEMPTS = 4
RETRY_STATUS = {429, 500, 502, 503, 504}


def split_long(text, limit=BATCH_CHARACTERS):
    """Split at sentence or word boundaries. Nothing is dropped."""
    parts = []
    while len(text) > limit:
        window = text[:limit]
        cut = max(window.rfind(mark) + 1 for mark in (". ", "! ", "? ", "; "))
        cut = cut if cut > limit // 3 else window.rfind(" ")
        cut = cut if cut > 0 else limit
        parts.append(text[:cut].strip())
        text = text[cut:].strip()
    return [*parts, text]


class LibreTranslate:
    def __init__(self, url, api_key="", *, timeout=120, sleep=time.sleep):
        self.url = str(url or "").strip().rstrip("/")
        if not self.url.startswith(("http://", "https://")):
            raise TranslationError(
                "PAPERLESS_PLUS_TRANSLATE_URL must be the http(s) address of "
                "LibreTranslate.",
            )
        self.api_key = api_key
        self.timeout = timeout
        self.sleep = sleep

    def _post(self, path, payload):
        if self.api_key:
            payload = {**payload, "api_key": self.api_key}
        problem = ""
        for attempt in range(ATTEMPTS):
            if attempt:
                self.sleep(2**attempt)
            try:
                response = httpx.post(
                    f"{self.url}{path}",
                    json=payload,
                    timeout=self.timeout,
                )
            except httpx.HTTPError as exc:
                # The exception does not contain the text of the document
                problem = type(exc).__name__
                continue
            if response.status_code in RETRY_STATUS:
                problem = f"HTTP {response.status_code}"
                continue
            try:
                data = response.json()
            except ValueError:
                data = None
            if response.status_code != 200:
                detail = data.get("error") if isinstance(data, dict) else ""
                raise TranslationError(
                    f"LibreTranslate refused the request: HTTP "
                    f"{response.status_code} {str(detail or '')[:200]}".strip(),
                )
            return data
        raise TranslationError(f"LibreTranslate is not available: {problem}")

    def detect(self, text):
        data = self._post("/detect", {"q": text[:DETECT_CHARACTERS]})
        try:
            return str(data[0]["language"])
        except (IndexError, KeyError, TypeError) as exc:
            raise TranslationError("The source language was not detected.") from exc

    def translate(self, texts, source, target):
        """Translate the texts and return them in the same order."""
        for language in (source, target):
            if not LANGUAGE.match(language):
                raise TranslationError(f"Invalid language code: {language}")
        # Repeated headers and footers are only sent once
        unique = list(dict.fromkeys(texts))
        pieces = [
            (index, piece)
            for index, text in enumerate(unique)
            for piece in split_long(text)
        ]
        translated = []
        batch = []
        for piece in pieces:
            size = sum(len(text) for _, text in batch) + len(piece[1])
            if batch and (len(batch) == BATCH_SEGMENTS or size > BATCH_CHARACTERS):
                translated += self._translate_batch(batch, source, target)
                batch = []
            batch.append(piece)
        if batch:
            translated += self._translate_batch(batch, source, target)
        result = {
            unique[index]: " ".join(text for _, text in group)
            for index, group in groupby(translated, key=lambda item: item[0])
        }
        return [result[text] for text in texts]

    def _translate_batch(self, batch, source, target):
        data = self._post(
            "/translate",
            {
                "q": [text for _, text in batch],
                "source": source,
                "target": target,
                "format": "text",
            },
        )
        texts = data.get("translatedText") if isinstance(data, dict) else None
        if (
            not isinstance(texts, list)
            or len(texts) != len(batch)
            or not all(isinstance(text, str) for text in texts)
        ):
            raise TranslationError("LibreTranslate returned an unexpected answer.")
        return [
            (index, text.strip()) for (index, _), text in zip(batch, texts, strict=True)
        ]
