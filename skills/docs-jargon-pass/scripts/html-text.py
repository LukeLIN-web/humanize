#!/usr/bin/env python3
"""Print an HTML page as the text its reader meets, in page order, for the blind read.

    html-text.py PAGE.html [OUT.txt]        # stdout without OUT

Dropped: tags, CSS, scripts, embedded images. Kept: text nodes (SVG <text> and <title>
included), one line per block element, table cells separated by " | ", and what a reader gets
without it being a text node: `aria-label`, `alt` and `title` attributes, printed in place as
`[aria-label: ...]`. Not in the output: what a script draws at load time and marks drawn only
with CSS classes; those go into the supplementary text (SKILL.md). Standard library only.
"""
import html.parser
import sys

BLOCK = {"p", "li", "tr", "h1", "h2", "h3", "h4", "dt", "dd", "figcaption", "caption", "br", "div",
         "section", "footer", "header", "text", "title"}
READ_OUT = ("aria-label", "alt", "title")


class Text(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.out = []

    def handle_starttag(self, tag, attrs):
        self.skip += tag in ("script", "style")
        if tag in BLOCK:
            self.out.append("\n")
        if tag in ("td", "th"):
            self.out.append(" | ")
        for name, value in attrs:
            if name in READ_OUT and value and value.strip():
                self.out.append(f"[{name}: {' '.join(value.split())}] ")

    def handle_endtag(self, tag):
        self.skip -= tag in ("script", "style")

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.out.append(" ".join(data.split()) + " ")


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    parser = Text()
    with open(sys.argv[1], encoding="utf-8") as f:
        parser.feed(f.read())
    text = "".join(parser.out)
    if len(sys.argv) == 3:
        with open(sys.argv[2], "w", encoding="utf-8") as f:
            f.write(text)
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
