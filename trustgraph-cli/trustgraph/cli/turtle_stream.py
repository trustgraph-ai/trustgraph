"""
Streaming Turtle parsing for the bulk loaders: a file is read in blocks,
cut at statement boundaries, and the pieces are fed to one rdflib Turtle
parser, so memory stays bounded by the piece size instead of growing with
the file.

rdflib's Graph.parse() reads the whole document and builds the whole
graph before the first triple is available (about 1.5 KB of memory per
triple, 5.6 GB for a 263 MB file). Its SinkParser, however, keeps its
prefix bindings, base IRI and blank-node labels between feed() calls, so
feeding it complete statements piece by piece gives the same triples as
parsing the file at once, with _:labels still naming the same node across
pieces.

The statement splitter only has to know where a statement ends: at a '.'
outside IRIs, strings, comments, escapes, blank node property lists and
collections, followed by whitespace, a comment or the end of the input.
Everything else is left to rdflib.
"""

import re
from pathlib import Path
from typing import IO, Iterator, Tuple

import rdflib
from rdflib.plugins.parsers.notation3 import RDFSink, SinkParser

DEFAULT_CHUNK_SIZE = 1 << 20  # characters per piece fed to the parser

# Characters that can change the scanner state outside strings, IRIs and
# comments. The backslash covers escapes in prefixed names (ex:a\.b).
_SPECIAL = re.compile(r"""[<"'#.\[\]()\\]""")
_IRI_END = re.compile(r">")
_COMMENT_END = re.compile(r"\n")
_STRING_END = {
    '"': re.compile(r'\\|"'),
    "'": re.compile(r"\\|'"),
    '"""': re.compile(r'\\|"""'),
    "'''": re.compile(r"\\|'''"),
}


def iter_statement_chunks(
    stream: IO[str], chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> Iterator[str]:
    """Yield pieces of a Turtle document that each end after a complete
    statement or directive.

    Each piece is at least chunk_size characters long (unless it is the
    last), and the concatenation of all pieces is the input. Pieces are
    cut only after a statement-terminating '.', so SPARQL-style PREFIX and
    BASE directives, which have no terminator, always stay inside a piece
    together with what follows them.
    """

    buf = ""
    pos = 0            # next index of buf to scan
    state = None       # None, "<", "#", or a string delimiter
    depth = 0          # nesting of [ ] and ( )
    last_end = 0       # buf index just after the last statement end
    eof = False

    while not eof:
        block = stream.read(chunk_size)
        eof = not block
        buf += block
        n = len(buf)
        i = pos

        while i < n:

            if state is None:
                m = _SPECIAL.search(buf, i)
                if m is None:
                    i = n
                    break
                i = m.start()
                c = buf[i]

                if c == "\\":
                    if i + 1 >= n and not eof:
                        break
                    i += 2

                elif c == "<":
                    state = "<"
                    i += 1

                elif c == "#":
                    state = "#"
                    i += 1

                elif c in "\"'":
                    if i + 3 > n and not eof:
                        break
                    if buf.startswith(c * 3, i):
                        state = c * 3
                        i += 3
                    else:
                        state = c
                        i += 1

                elif c in "[(":
                    depth += 1
                    i += 1

                elif c in "])":
                    depth = max(depth - 1, 0)
                    i += 1

                else:  # "."
                    if i + 1 >= n and not eof:
                        break
                    following = buf[i + 1] if i + 1 < n else ""
                    if depth == 0 and (
                        following == "" or following.isspace()
                        or following == "#"
                    ):
                        last_end = i + 1
                    i += 1

            elif state == "<":
                m = _IRI_END.search(buf, i)
                if m is None:
                    i = n
                    break
                state = None
                i = m.end()

            elif state == "#":
                m = _COMMENT_END.search(buf, i)
                if m is None:
                    i = n
                    break
                state = None
                i = m.end()

            else:  # inside a string
                m = _STRING_END[state].search(buf, i)
                if m is None:
                    # Keep a possible partial closing delimiter for the
                    # next block.
                    i = max(i, n - len(state) + 1)
                    break
                if m.group() == "\\":
                    if m.start() + 1 >= n and not eof:
                        i = m.start()
                        break
                    i = m.start() + 2
                else:
                    state = None
                    i = m.end()

        pos = i

        if last_end >= chunk_size or (eof and last_end > 0):
            yield buf[:last_end]
            buf = buf[last_end:]
            pos -= last_end
            last_end = 0

    if buf.strip():
        # Trailing text without a statement end: let the parser report it
        # (or accept it, for a final SPARQL-style directive).
        yield buf


def iter_turtle_triples(
    path, chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> Iterator[Tuple[rdflib.term.Node, rdflib.term.Node, rdflib.term.Node]]:
    """Yield the rdflib (s, p, o) triples of a Turtle file, holding at
    most about one chunk of the file in memory.

    Unlike Graph.parse(), duplicate triples are only removed within a
    chunk; a triple repeated far apart in the file is yielded twice.
    """

    sink = RDFSink(rdflib.Graph())
    parser = SinkParser(
        sink, baseURI=Path(path).absolute().as_uri(), turtle=True,
    )
    parser.startDoc()

    with open(path, encoding="utf-8-sig") as stream:
        for chunk in iter_statement_chunks(stream, chunk_size):
            # A fresh graph per chunk: emptying one with remove() leaves
            # every subject, predicate and object in the memory store's
            # indexes, so memory would still grow with the file. The sink
            # writes top-level statements to sink.graph; the parser keeps
            # prefixes, base and blank node labels itself.
            graph = rdflib.Graph()
            sink.graph = graph
            parser.feed(chunk)
            yield from graph

    parser.endDoc()
