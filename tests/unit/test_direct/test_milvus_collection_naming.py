"""
Unit tests for Milvus collection name sanitization functionality
"""

import re
import pytest
from trustgraph.direct.milvus_doc_embeddings import (
    make_safe_collection_name as make_doc_collection_name,
)
from trustgraph.direct.milvus_graph_embeddings import (
    make_safe_collection_name as make_graph_collection_name,
)

make_safe_collection_name = make_doc_collection_name


def _expected(workspace, collection, prefix):
    return f"{prefix}_{workspace.encode('utf-8').hex()}_{collection.encode('utf-8').hex()}"


class TestMilvusCollectionNaming:
    """Test cases for Milvus collection name generation and sanitization"""

    def test_make_safe_collection_name_basic(self):
        """Test basic collection name creation"""
        result = make_safe_collection_name(
            workspace="test_user",
            collection="test_collection",
            prefix="doc"
        )
        assert result == _expected("test_user", "test_collection", "doc")

    def test_make_safe_collection_name_with_special_characters(self):
        """Test collection name creation with special characters that need encoding"""
        result = make_safe_collection_name(
            workspace="user@domain.com",
            collection="test-collection.v2",
            prefix="entity"
        )
        assert result == _expected("user@domain.com", "test-collection.v2", "entity")
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", result)

    def test_make_safe_collection_name_with_unicode(self):
        """Test collection name creation with Unicode characters"""
        result = make_safe_collection_name(
            workspace="测试用户",
            collection="colección_española",
            prefix="doc"
        )
        assert result == _expected("测试用户", "colección_española", "doc")
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", result)

    def test_make_safe_collection_name_with_spaces(self):
        """Test collection name creation with spaces"""
        result = make_safe_collection_name(
            workspace="test user",
            collection="my test collection",
            prefix="entity"
        )
        assert result == _expected("test user", "my test collection", "entity")
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", result)

    def test_make_safe_collection_name_with_multiple_consecutive_special_chars(self):
        """Test collection name creation with multiple consecutive special characters"""
        result = make_safe_collection_name(
            workspace="user@@@domain!!!",
            collection="test---collection...v2",
            prefix="doc"
        )
        assert result == _expected("user@@@domain!!!", "test---collection...v2", "doc")
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", result)

    def test_make_safe_collection_name_with_leading_trailing_underscores(self):
        """Test collection name creation with leading/trailing special characters"""
        result = make_safe_collection_name(
            workspace="__test_user__",
            collection="@@test_collection##",
            prefix="entity"
        )
        assert result == _expected("__test_user__", "@@test_collection##", "entity")
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", result)

    def test_make_safe_collection_name_empty_user(self):
        """Test collection name creation with empty workspace"""
        result = make_safe_collection_name(
            workspace="",
            collection="test_collection",
            prefix="doc"
        )
        assert result == _expected("", "test_collection", "doc")
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", result)

    def test_make_safe_collection_name_empty_collection(self):
        """Test collection name creation with empty collection"""
        result = make_safe_collection_name(
            workspace="test_user",
            collection="",
            prefix="doc"
        )
        assert result == _expected("test_user", "", "doc")
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", result)

    def test_make_safe_collection_name_both_empty(self):
        """Test collection name creation with both workspace and collection empty"""
        result = make_safe_collection_name(
            workspace="",
            collection="",
            prefix="doc"
        )
        assert result == "doc__"
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", result)

    def test_make_safe_collection_name_only_special_characters(self):
        """Test collection name creation with only special characters"""
        result = make_safe_collection_name(
            workspace="@@@!!!",
            collection="---###",
            prefix="entity"
        )
        assert result == _expected("@@@!!!", "---###", "entity")
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", result)

    def test_make_safe_collection_name_whitespace_only(self):
        """Test collection name creation with whitespace-only strings"""
        result = make_safe_collection_name(
            workspace="   \n\t   ",
            collection="  \r\n  ",
            prefix="doc"
        )
        assert result == _expected("   \n\t   ", "  \r\n  ", "doc")
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", result)

    def test_make_safe_collection_name_mixed_valid_invalid_chars(self):
        """Test collection name creation with mixed valid and invalid characters"""
        result = make_safe_collection_name(
            workspace="user123@test",
            collection="coll_2023.v1",
            prefix="entity"
        )
        assert result == _expected("user123@test", "coll_2023.v1", "entity")

    def test_make_safe_collection_name_different_prefixes(self):
        """Test collection name creation with different prefixes"""
        user = "test_user"
        collection = "test_collection"

        doc_result = make_safe_collection_name(user, collection, "doc")
        entity_result = make_safe_collection_name(user, collection, "entity")
        custom_result = make_safe_collection_name(user, collection, "custom")

        assert doc_result == _expected(user, collection, "doc")
        assert entity_result == _expected(user, collection, "entity")
        assert custom_result == _expected(user, collection, "custom")

    def test_make_safe_collection_name_different_dimensions(self):
        """Test collection name creation - dimension handling no longer part of function"""
        user = "test_user"
        collection = "test_collection"
        prefix = "doc"

        # With new API, dimensions are handled separately, function always returns same result
        result = make_safe_collection_name(user, collection, prefix)

        assert result == _expected(user, collection, prefix)

    def test_make_safe_collection_name_long_names(self):
        """Test collection name creation with very long user/collection names"""
        long_user = "a" * 100
        long_collection = "b" * 100

        result = make_safe_collection_name(
            workspace=long_user,
            collection=long_collection,
            prefix="doc"
        )

        expected = _expected(long_user, long_collection, "doc")
        assert result == expected
        assert len(result) > 400  # Hex encoding doubles UTF-8 byte length

    def test_make_safe_collection_name_numeric_values(self):
        """Test collection name creation with numeric user/collection values"""
        result = make_safe_collection_name(
            workspace="user123",
            collection="collection456",
            prefix="doc"
        )
        assert result == _expected("user123", "collection456", "doc")

    def test_make_safe_collection_name_case_sensitivity(self):
        """Test that collection name creation distinguishes case"""
        upper = make_safe_collection_name(
            workspace="TestUser",
            collection="TestCollection",
            prefix="Doc"
        )
        lower = make_safe_collection_name(
            workspace="testuser",
            collection="testcollection",
            prefix="Doc"
        )
        assert upper == _expected("TestUser", "TestCollection", "Doc")
        assert upper != lower
        assert upper.lower() != lower.lower()

    def test_make_safe_collection_name_realistic_examples(self):
        """Test collection name creation with realistic user/collection combinations"""
        test_cases = [
            ("john.doe", "production-2024"),
            ("team@company.com", "ml_models.v1"),
            ("user_123", "test_collection"),
            ("αβγ-user", "测试集合"),
        ]

        results = set()
        for user, collection in test_cases:
            result = make_safe_collection_name(user, collection, "doc")
            assert result == _expected(user, collection, "doc")
            assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", result)
            results.add(result)
        assert len(results) == len(test_cases)

    def test_make_safe_collection_name_matches_qdrant_pattern(self):
        """Test that Milvus collection names use prefix_{hex_ws}_{hex_coll} without dimension"""
        user = "test.user@domain.com"
        collection = "test-collection.v2"

        doc_result = make_safe_collection_name(user, collection, "doc")
        entity_result = make_safe_collection_name(user, collection, "entity")

        assert doc_result == _expected(user, collection, "doc")
        assert entity_result == _expected(user, collection, "entity")

        # Verify structure matches expected pattern
        assert doc_result.startswith("doc_")
        assert entity_result.startswith("entity_")
        # Dimension is no longer part of the collection name


@pytest.mark.parametrize(
    "fn,prefix",
    [
        (make_doc_collection_name, "doc"),
        (make_graph_collection_name, "entity"),
    ],
)
class TestMilvusCollectionNameCollisionResistance:
    """Regression tests ensuring make_safe_collection_name is injective."""

    def test_cross_workspace_boundary_no_collision(self, fn, prefix):
        """('org_a', 'docs') and ('org', 'a_docs') must not collide."""
        a = fn("org_a", "docs", prefix)
        b = fn("org", "a_docs", prefix)
        assert a != b
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", a)
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", b)

    def test_hyphen_vs_underscore_no_collision(self, fn, prefix):
        """('default', 'foo-bar') and ('default', 'foo_bar') must not collide."""
        a = fn("default", "foo-bar", prefix)
        b = fn("default", "foo_bar", prefix)
        assert a != b
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", a)
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", b)

    def test_case_sensitivity_no_collision_even_case_insensitively(self, fn, prefix):
        """('Default', 'docs') and ('default', 'docs') must differ even lowercased."""
        a = fn("Default", "docs", prefix)
        b = fn("default", "docs", prefix)
        assert a != b
        assert a.lower() != b.lower()

        c = fn("default", "Docs", prefix)
        assert c != b
        assert c.lower() != b.lower()

    def test_empty_vs_default_and_special_chars_no_collision(self, fn, prefix):
        """Empty strings, 'default', and distinct special-char names must not collide."""
        names = {
            fn("", "docs", prefix),
            fn("default", "docs", prefix),
            fn("@@@", "docs", prefix),
            fn("###", "docs", prefix),
            fn("   ", "docs", prefix),
        }
        assert len(names) == 5
        for name in names:
            assert re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", name)
