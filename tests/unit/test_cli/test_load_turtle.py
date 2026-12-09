"""
Unit tests for tg-load-turtle's retry behaviour: which failures are retried,
that a retry does not resend finished files, and that the command stops.
"""

from unittest.mock import MagicMock, patch

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from trustgraph.cli.load_turtle import Loader, main


def keepalive_timeout():
    return ConnectionClosedError(
        Close(1011, "keepalive ping timeout"), None,
    )


@pytest.fixture
def turtle_files(tmp_path):
    files = []
    for i in range(3):
        f = tmp_path / f"part{i}.ttl"
        f.write_text(
            "@prefix ex: <http://example.org/> .\n"
            f"ex:s{i} ex:p ex:o{i} .\n"
        )
        files.append(str(f))
    return files


@pytest.fixture
def bulk():
    """The mocked bulk client; records which file each import came from."""
    with patch("trustgraph.cli.load_turtle.Api") as api_class:
        bulk = MagicMock()
        api_class.return_value.bulk.return_value = bulk
        bulk.sent = []

        def record(flow, triples, metadata):
            triples = list(triples)
            bulk.sent.append(triples[0].s)

        bulk.import_triples.side_effect = record
        yield bulk


def fail_once_on(bulk, subject, error):
    """Make the import of the file whose subject is `subject` fail once."""
    record = bulk.import_triples.side_effect
    failed = []

    def import_triples(flow, triples, metadata):
        triples = list(triples)
        if triples[0].s == subject and not failed:
            failed.append(True)
            raise error
        record(flow, iter(triples), metadata)

    bulk.import_triples.side_effect = import_triples


def run_main(files, *extra):
    argv = ["tg-load-turtle", "-i", "doc", *extra, *files]
    with patch("sys.argv", argv), \
         patch("trustgraph.cli.load_retry.time.sleep") as sleep:
        main()
    return sleep


class TestLoaderResume:

    def test_run_skips_files_already_completed(self, turtle_files, bulk):
        loader = Loader(files=turtle_files, flow="default",
                        collection="c", document_id="doc")
        loader.completed = 2

        loader.run()

        assert bulk.sent == ["http://example.org/s2"]
        assert loader.completed == 3

    def test_completed_counts_only_finished_files(self, turtle_files, bulk):
        fail_once_on(bulk, "http://example.org/s1", keepalive_timeout())
        loader = Loader(files=turtle_files, flow="default",
                        collection="c", document_id="doc")

        with pytest.raises(ConnectionClosedError):
            loader.run()

        assert loader.completed == 1


class TestMainRetries:

    def test_loads_every_file_once(self, turtle_files, bulk):
        sleep = run_main(turtle_files)

        assert bulk.sent == [
            "http://example.org/s0", "http://example.org/s1",
            "http://example.org/s2",
        ]
        sleep.assert_not_called()

    def test_retry_resumes_at_the_failed_file(self, turtle_files, bulk):
        fail_once_on(bulk, "http://example.org/s1", keepalive_timeout())

        sleep = run_main(turtle_files, "--retry-delay", "5")

        # part0 is not sent again; part1 is sent again from its start.
        assert bulk.sent == [
            "http://example.org/s0", "http://example.org/s1",
            "http://example.org/s2",
        ]
        sleep.assert_called_once_with(5)

    def test_permanent_error_exits_without_retrying(
            self, turtle_files, bulk, capsys):
        missing = turtle_files[0] + ".missing"

        with patch("sys.argv", ["tg-load-turtle", "-i", "doc", missing]), \
             patch("trustgraph.cli.load_retry.time.sleep") as sleep:
            with pytest.raises(SystemExit) as exit:
                main()

        assert exit.value.code == 1
        assert "No such file" in capsys.readouterr().out
        assert bulk.import_triples.call_count == 1
        sleep.assert_not_called()

    def test_gives_up_after_max_retries(self, turtle_files, bulk):
        bulk.import_triples.side_effect = ConnectionRefusedError("refused")

        with patch("sys.argv", ["tg-load-turtle", "-i", "doc",
                                "--max-retries", "2", *turtle_files]), \
             patch("trustgraph.cli.load_retry.time.sleep") as sleep:
            with pytest.raises(SystemExit) as exit:
                main()

        assert exit.value.code == 1
        assert bulk.import_triples.call_count == 3
        assert sleep.call_count == 2
