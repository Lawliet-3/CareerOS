from html import unescape
from html.parser import HTMLParser


class _TextExtractor(HTMLParser):
    block_tags = {"br", "div", "h1", "h2", "h3", "h4", "li", "p", "section", "ul", "ol"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.block_tags:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.block_tags:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def html_to_text(value: str) -> str:
    parser = _TextExtractor()
    # Greenhouse returns HTML inside JSON with entities such as ``&lt;p&gt;``.
    # Decode once before parsing so markup does not leak into searchable job text.
    parser.feed(unescape(value))
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line)
