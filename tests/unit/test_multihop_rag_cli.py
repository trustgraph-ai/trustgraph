"""
Unit tests for the tg-invoke-multihop-rag CLI (trustgraph.cli.invoke_multihop_rag).
"""

from unittest.mock import MagicMock, patch
import pytest

from trustgraph.api import (
    Exploration,
    Focus,
    Grounding,
    MultiHopRagError,
    ProvenanceEvent,
    Question,
    RAGChunk,
    Synthesis,
    TextCompletionResult,
)
from trustgraph.cli import invoke_multihop_rag


class TestMultiHopRagCliParsing:

    @pytest.mark.parametrize("flag", ["-q", "--question", "--query"])
    def test_question_flag_aliases(self, flag):
        parser = invoke_multihop_rag.build_parser()
        args = parser.parse_args([flag, "What is TrustGraph?"])
        assert args.question == "What is TrustGraph?"

    def test_zero_defaults_for_optional_numeric_overrides(self):
        parser = invoke_multihop_rag.build_parser()
        args = parser.parse_args(["-q", "Test question"])

        assert args.doc_limit == 0
        assert args.fetch_limit == 0
        assert args.max_hops == 0
        assert args.total_doc_limit == 0
        assert args.flow_id == "default"
        assert args.collection == "default"
        assert args.no_streaming is False
        assert args.explainable is False

    @pytest.mark.parametrize("flag", [
        "--doc-limit",
        "--fetch-limit",
        "--max-hops",
        "--total-doc-limit",
    ])
    @pytest.mark.parametrize("bad_value", ["-1", "abc", "1.5"])
    def test_rejects_invalid_numeric_inputs(self, flag, bad_value):
        parser = invoke_multihop_rag.build_parser()
        with pytest.raises(SystemExit) as exc_info:
            parser.parse_args(["-q", "Q", flag, bad_value])
        assert exc_info.value.code == 2

    def test_max_hops_accepts_zero_and_one_rejects_greater_than_one(self, capsys):
        parser = invoke_multihop_rag.build_parser()
        assert parser.parse_args(["-q", "Q", "--max-hops", "0"]).max_hops == 0
        assert parser.parse_args(["-q", "Q", "--max-hops", "1"]).max_hops == 1

        with pytest.raises(SystemExit) as exc_info:
            parser.parse_args(["-q", "Q", "--max-hops", "2"])
        assert exc_info.value.code == 2
        stderr = capsys.readouterr().err
        assert "Part 1" in stderr
        assert "max-hops=2" in stderr

    def test_rejects_blank_question(self, capsys):
        with pytest.raises(SystemExit) as exc_info:
            invoke_multihop_rag.main(["-q", "   "])
        assert exc_info.value.code == 2
        assert "non-empty" in capsys.readouterr().err

    def test_help_documents_doc_limit_total_doc_limit_cap(self):
        parser = invoke_multihop_rag.build_parser()
        help_by_dest = {a.dest: (a.help or "") for a in parser._actions}
        assert "capped by --total-doc-limit" in help_by_dest["doc_limit"]
        assert "caps effective --doc-limit" in help_by_dest["total_doc_limit"]


class TestMultiHopRagCliExecution:

    def test_streaming_mode_default_prints_chunks_and_usage(self, capsys):
        mock_socket = MagicMock()
        mock_flow = MagicMock()
        mock_socket.flow.return_value = mock_flow
        mock_flow.multihop_rag.return_value = iter([
            RAGChunk(content="Hello "),
            RAGChunk(
                content="world",
                end_of_stream=True,
                in_token=42,
                out_token=10,
                model="test-llm",
            ),
        ])
        mock_api = MagicMock()
        mock_api.socket.return_value = mock_socket

        with patch.object(invoke_multihop_rag, "Api", return_value=mock_api):
            invoke_multihop_rag.main([
                "--query", "Say hi",
                "--flow-id", "f1",
                "--collection", "docs",
                "--doc-limit", "8",
                "--fetch-limit", "20",
                "--max-hops", "1",
                "--total-doc-limit", "16",
                "--show-usage",
            ])

        captured = capsys.readouterr()
        assert captured.out == "Hello world\n"
        assert "Input tokens: 42" in captured.err
        assert "Output tokens: 10" in captured.err
        assert "Model: test-llm" in captured.err

        mock_socket.flow.assert_called_once_with("f1")
        mock_flow.multihop_rag.assert_called_once_with(
            query="Say hi",
            collection="docs",
            doc_limit=8,
            fetch_limit=20,
            max_hops=1,
            total_doc_limit=16,
            streaming=True,
        )
        mock_socket.close.assert_called_once()

    def test_non_streaming_rest_mode(self, capsys):
        mock_flow_inst = MagicMock()
        mock_flow_inst.multihop_rag.return_value = TextCompletionResult(
            text="REST answer",
            in_token=15,
            out_token=5,
            model="rest-model",
        )
        mock_flow_mgr = MagicMock()
        mock_flow_mgr.id.return_value = mock_flow_inst
        mock_api = MagicMock()
        mock_api.flow.return_value = mock_flow_mgr

        with patch.object(invoke_multihop_rag, "Api", return_value=mock_api):
            invoke_multihop_rag.main([
                "--question", "What is this?",
                "--no-streaming",
                "--show-usage",
            ])

        captured = capsys.readouterr()
        assert captured.out == "REST answer\n"
        assert "Input tokens: 15" in captured.err
        assert "Model: rest-model" in captured.err

        mock_flow_mgr.id.assert_called_once_with("default")
        mock_flow_inst.multihop_rag.assert_called_once_with(
            query="What is this?",
            collection="default",
            doc_limit=0,
            fetch_limit=0,
            max_hops=0,
            total_doc_limit=0,
        )

    def test_explainable_mode_displays_provenance_and_answer(self, capsys):
        mock_socket = MagicMock()
        mock_flow = MagicMock()
        mock_socket.flow.return_value = mock_flow
        mock_flow.multihop_rag_explain.return_value = iter([
            ProvenanceEvent(
                explain_id="urn:tg:q:1",
                explain_graph="urn:graph:retrieval",
                entity=Question(uri="urn:tg:q:1", query="Explain X", timestamp="2026-01-01T00:00:00Z"),
            ),
            ProvenanceEvent(
                explain_id="urn:tg:g:1",
                explain_graph="urn:graph:retrieval",
                entity=Grounding(uri="urn:tg:g:1", concepts=["concept-a"]),
            ),
            ProvenanceEvent(
                explain_id="urn:tg:e:1",
                explain_graph="urn:graph:retrieval",
                entity=Exploration(uri="urn:tg:e:1", chunk_count=3),
            ),
            ProvenanceEvent(
                explain_id="urn:tg:f:1",
                explain_graph="urn:graph:retrieval",
                entity=Focus(uri="urn:tg:f:1"),
            ),
            ProvenanceEvent(
                explain_id="urn:tg:s:1",
                explain_graph="urn:graph:retrieval",
                entity=Synthesis(uri="urn:tg:s:1", document="urn:tg:doc:ans"),
            ),
            RAGChunk(content="Explained answer", end_of_stream=True),
        ])
        mock_api = MagicMock()
        mock_api.socket.return_value = mock_socket

        with patch.object(invoke_multihop_rag, "Api", return_value=mock_api), \
             patch.object(invoke_multihop_rag, "ExplainabilityClient"):
            invoke_multihop_rag.main(["-q", "Explain X", "-x"])

        captured = capsys.readouterr()
        assert captured.out == "Explained answer\n"
        assert "[question] urn:tg:q:1" in captured.err
        assert "[grounding] urn:tg:g:1" in captured.err
        assert "[exploration] urn:tg:e:1" in captured.err
        assert "Chunks retrieved: 3" in captured.err
        assert "[focus] urn:tg:f:1" in captured.err
        assert "[synthesis] urn:tg:s:1" in captured.err
        assert "Document: urn:tg:doc:ans" in captured.err
        mock_socket.close.assert_called_once()

    def test_runtime_error_exits_nonzero_and_closes_socket(self, capsys):
        mock_socket = MagicMock()
        mock_flow = MagicMock()
        mock_socket.flow.return_value = mock_flow
        mock_flow.multihop_rag.side_effect = MultiHopRagError("vector search failed")
        mock_api = MagicMock()
        mock_api.socket.return_value = mock_socket

        with patch.object(invoke_multihop_rag, "Api", return_value=mock_api):
            with pytest.raises(SystemExit) as exc_info:
                invoke_multihop_rag.main(["-q", "Boom"])

        assert exc_info.value.code == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "vector search failed" in captured.err
        mock_socket.close.assert_called_once()
