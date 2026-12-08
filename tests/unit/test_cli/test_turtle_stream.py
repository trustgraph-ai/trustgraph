"""
Unit tests for streaming Turtle parsing (trustgraph.cli.turtle_stream)
and its use by tg-load-turtle.

The streaming parse must give the same triples as rdflib's whole-file
parse, whatever the chunk size, including for statements that contain
'.' inside strings, IRIs, comments and escapes, and for blank node labels
used in different chunks.
"""

import io

import pytest
import rdflib
from rdflib.compare import isomorphic

from trustgraph.api.types import Literal, Uri
from trustgraph.cli.load_turtle import Loader
from trustgraph.cli.turtle_stream import (
    iter_statement_chunks, iter_turtle_triples,
)


AWKWARD_TURTLE = "".join([
    '@prefix ex: <http://example.org/> .\n',
    '@prefix xsd: <http://www.w3.org/2001/XMLSchema#>.\n',
    '@base <http://example.org/base/> .\n',
    'PREFIX sx: <http://example.org/sparql#>\n',
    '# A comment with a full stop. and "quotes" and an <angle\n',
    'ex:a ex:p "plain . string" ;\n',
    "     ex:q 'single . quoted' ;\n",
    '     ex:r """long\n',
    'string with a line ending in a full stop .\n',
    'and \' and " and "" inside""" ;\n',
    "     ex:s \'\'\'another\n",
    "long one .\'\'\' .\n",
    'ex:b ex:p <relative.iri> , <http://example.org/a.b#c.d> .\n',
    'ex:c ex:p 1.5 , 2 , -3.0e2 , true .\n',
    'ex:d ex:p "escaped \\" quote . " .\n',
    'ex:local\\.dots ex:p ex:x . # trailing comment.\n',
    'ex:e ex:p [ ex:q "inside . brackets" ; ex:r ( 1 2.5 ex:z ) ] .\n',
    'sx:f ex:p "tagged"@en-GB .\n',
    '_:k ex:p ex:o .\n',
    'ex:g ex:p "typed"^^xsd:string .\n',
    '_:k ex:q ex:o2 .\n',
    '[] ex:p "anonymous" .\n',
    'ex:h ex:p ex:i.\n',
    'ex:j ex:p "no space before the end".',
])

CHUNK_SIZES = [1, 2, 3, 5, 8, 13, 64, 1 << 20]


@pytest.fixture
def awkward_file(tmp_path):
    path = tmp_path / "awkward.ttl"
    path.write_text(AWKWARD_TURTLE, encoding="utf-8")
    return path


def whole_file_graph(path):
    g = rdflib.Graph()
    g.parse(str(path), format="turtle")
    return g


def streamed_graph(path, chunk_size):
    g = rdflib.Graph()
    for triple in iter_turtle_triples(str(path), chunk_size=chunk_size):
        g.add(triple)
    return g


class TestIterStatementChunks:

    @pytest.mark.parametrize("chunk_size", CHUNK_SIZES)
    def test_pieces_concatenate_to_the_input(self, chunk_size):
        pieces = list(
            iter_statement_chunks(io.StringIO(AWKWARD_TURTLE), chunk_size)
        )
        assert "".join(pieces) == AWKWARD_TURTLE

    @pytest.mark.parametrize("chunk_size", CHUNK_SIZES)
    def test_every_piece_parses_on_its_own_terms(self, chunk_size):
        """Each piece ends after a statement: never inside a string, IRI
        or comment."""
        pieces = list(
            iter_statement_chunks(io.StringIO(AWKWARD_TURTLE), chunk_size)
        )
        for piece in pieces[:-1]:
            assert piece.rstrip().endswith(".")
        assert not any(
            piece.startswith(("\n string", "long one", " inside"))
            for piece in pieces
        )

    def test_small_chunk_size_gives_one_statement_per_piece(self):
        doc = "<http://x/a> <http://x/p> 1 .\n<http://x/b> <http://x/p> 2 .\n"
        pieces = list(iter_statement_chunks(io.StringIO(doc), 1))
        # Trailing whitespace after the last statement is not yielded.
        assert pieces == [
            "<http://x/a> <http://x/p> 1 .",
            "\n<http://x/b> <http://x/p> 2 .",
        ]

    def test_reads_lazily(self):
        """The first piece is available before the whole stream is read."""

        class CountingStream(io.StringIO):
            reads = 0

            def read(self, size=-1):
                CountingStream.reads += 1
                return super().read(size)

        doc = "".join(
            f"<http://x/s{i}> <http://x/p> {i} .\n" for i in range(1000)
        )
        stream = CountingStream(doc)
        pieces = iter_statement_chunks(stream, chunk_size=100)
        next(pieces)
        assert stream.tell() < len(doc)
        assert CountingStream.reads < 5

    def test_empty_input(self):
        assert list(iter_statement_chunks(io.StringIO(""), 10)) == []


class TestIterTurtleTriples:

    @pytest.mark.parametrize("chunk_size", CHUNK_SIZES)
    def test_same_triples_as_whole_file_parse(self, awkward_file, chunk_size):
        expected = whole_file_graph(awkward_file)
        actual = streamed_graph(awkward_file, chunk_size)
        assert len(actual) == len(expected)
        assert isomorphic(actual, expected)

    @pytest.mark.parametrize("chunk_size", [1, 13, 1 << 20])
    def test_blank_node_label_is_one_node_across_chunks(
        self, awkward_file, chunk_size,
    ):
        ex = rdflib.Namespace("http://example.org/")
        g = streamed_graph(awkward_file, chunk_size)
        with_p = {s for s in g.subjects(ex.p, ex.o)}
        with_q = {s for s in g.subjects(ex.q, ex.o2)}
        assert len(with_p) == 1
        assert with_p == with_q

    def test_base_and_relative_iri(self, awkward_file):
        g = streamed_graph(awkward_file, 1)
        assert (
            rdflib.URIRef("http://example.org/b"),
            rdflib.URIRef("http://example.org/p"),
            rdflib.URIRef("http://example.org/base/relative.iri"),
        ) in g

    def test_byte_order_mark_is_ignored(self, tmp_path):
        path = tmp_path / "bom.ttl"
        path.write_bytes(
            b"\xef\xbb\xbf<http://x/a> <http://x/p> <http://x/b> .\n"
        )
        assert len(list(iter_turtle_triples(str(path)))) == 1

    def test_syntax_error_is_raised(self, tmp_path):
        path = tmp_path / "bad.ttl"
        path.write_text("<http://x/a> <http://x/p> .\n", encoding="utf-8")
        with pytest.raises(Exception):
            list(iter_turtle_triples(str(path)))

    def test_large_file_in_many_chunks(self, tmp_path):
        path = tmp_path / "large.ttl"
        with open(path, "w", encoding="utf-8") as f:
            f.write("@prefix ex: <http://example.org/> .\n")
            for i in range(5000):
                f.write(f'ex:s{i} ex:p "value {i} . with a dot" ; ex:q _:b{i % 7} .\n')
        expected = whole_file_graph(path)
        actual = streamed_graph(path, chunk_size=4096)
        assert len(actual) == len(expected) == 10000
        assert isomorphic(actual, expected)


class TestMemoryIsBounded:

    def test_peak_memory_well_below_whole_file_parse(self, tmp_path):
        """Streaming must not keep every term seen so far: emptying one
        graph with remove() does (its store indexes keep the keys), which
        brings peak memory close to a whole-file parse."""
        import tracemalloc

        path = tmp_path / "many.ttl"
        with open(path, "w", encoding="utf-8") as f:
            f.write("@prefix ex: <http://example.org/> .\n")
            for i in range(3000):
                f.write(f'ex:s{i} ex:p "value {i}" ; ex:q ex:o{i} .\n')

        def peak(fn):
            tracemalloc.start()
            try:
                fn()
                return tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()

        whole = peak(lambda: whole_file_graph(path))
        streamed = peak(
            lambda: sum(1 for _ in iter_turtle_triples(str(path), 2048))
        )
        # Measured on this input: about 0.35 when streaming, about 0.84
        # with the remove() approach.
        assert streamed < 0.6 * whole


class TestLoaderUsesStreaming:

    def test_load_triples_from_file_converts_terms(self, tmp_path):
        path = tmp_path / "terms.ttl"
        path.write_text(
            '@prefix ex: <http://example.org/> .\n'
            '@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n'
            'ex:a ex:name "Anna"@de ;\n'
            '     ex:age "42"^^xsd:integer ;\n'
            '     ex:knows ex:b .\n',
            encoding="utf-8",
        )
        loader = Loader(
            files=[str(path)], flow="default", collection="c",
            document_id="d",
        )
        triples = {
            (t.p, t.o): t for t in loader.load_triples_from_file(str(path))
        }
        assert len(triples) == 3

        name = triples[(Uri("http://example.org/name"), Literal("Anna", language="de"))]
        assert name.s == Uri("http://example.org/a")

        age_key = (
            Uri("http://example.org/age"),
            Literal("42", datatype="http://www.w3.org/2001/XMLSchema#integer"),
        )
        assert age_key in triples

        assert (
            Uri("http://example.org/knows"), Uri("http://example.org/b"),
        ) in triples

    def test_load_triples_from_file_is_a_generator(self, awkward_file):
        loader = Loader(
            files=[str(awkward_file)], flow="default", collection="c",
            document_id="d",
        )
        triples = loader.load_triples_from_file(str(awkward_file))
        assert iter(triples) is triples
        assert next(triples) is not None
