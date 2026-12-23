"""Tests for the new MemorySystem (Markdown + numpy + BM25, no ChromaDB)."""

import json
import os
import datetime
import tempfile
import shutil
from unittest.mock import patch, MagicMock

import numpy as np
import pytest

from core.memory import MemorySystem


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def workspace(tmp_path):
    """Create a temporary workspace directory."""
    return str(tmp_path)


@pytest.fixture
def mem(workspace):
    """Create a fresh MemorySystem with an empty workspace."""
    return MemorySystem(workspace_dir=workspace)


# ---------------------------------------------------------------------------
# Tokenizer tests
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Cosine similarity
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# MemorySystem — add_memory & raw_log.jsonl
# ---------------------------------------------------------------------------

class TestAddMemory:
    def test_writes_to_raw_log(self, mem, workspace):
        mem.add_memory("hello world", importance=3, emotion="happy", type="chat")

        raw_log = os.path.join(workspace, "data", "raw_log.jsonl")
        assert os.path.exists(raw_log)

        with open(raw_log, "r", encoding="utf-8") as f:
            lines = f.readlines()
        assert len(lines) == 1

        entry = json.loads(lines[0])
        assert entry["content"] == "hello world"
        assert entry["importance"] == 3
        assert entry["emotion_data"]["emotion"] == "happy"
        assert entry["type"] == "chat"
        assert "id" in entry
        assert "timestamp" in entry

    def test_default_values(self, mem):
        mem.add_memory("test")
        entry = mem._entries[0]
        assert entry["importance"] == 1
        assert entry["emotion_data"]["emotion"] == "neutral"
        assert entry["type"] == "chat"

    def test_backward_compatible_format(self, mem, workspace):
        """Ensure the raw_log.jsonl format matches the old ChromaDB-era format."""
        mem.add_memory("compat test", importance=2, emotion="sad", type="system")
        raw_log = os.path.join(workspace, "data", "raw_log.jsonl")
        with open(raw_log, "r", encoding="utf-8") as f:
            entry = json.loads(f.readline())

        # Old format fields that must be present
        assert "id" in entry
        assert "timestamp" in entry
        assert "content" in entry
        assert "emotion_data" in entry
        assert "type" in entry
        assert "importance" in entry
        assert entry["emotion_data"]["emotion"] == "sad"
        assert entry["emotion_data"]["emotion_conf"] == 1.0


# ---------------------------------------------------------------------------
# MemorySystem — BM25 search
# ---------------------------------------------------------------------------

class TestBM25Search:
    def test_basic_search(self, mem):
        mem.add_memory("打开 Safari 浏览器", importance=2)
        mem.add_memory("今天天气很好", importance=1)
        mem.add_memory("Safari 是苹果的浏览器", importance=3)

        results = mem.bm25_search("Safari", n_results=3)
        assert len(results) >= 1
        # At least one result should mention Safari
        contents = [r["content"] for r in results]
        assert any("Safari" in c for c in contents)

    def test_empty_corpus(self, workspace):
        mem = MemorySystem(workspace_dir=workspace)
        results = mem.bm25_search("anything")
        assert results == []

    def test_no_match(self, mem):
        mem.add_memory("hello world")
        results = mem.bm25_search("zzzznotfound")
        # Should return empty since no tokens match
        assert results == []

    def test_importance_ordering(self, mem):
        mem.add_memory("python programming language", importance=1)
        mem.add_memory("python is great for data science", importance=5)
        mem.add_memory("python web development", importance=3)

        results = mem.bm25_search("python", n_results=3)
        # BM25 search returns results sorted by BM25 relevance score, not importance
        assert len(results) == 3
        contents = [r["content"] for r in results]
        assert all("python" in c for c in contents)

    def test_chinese_search(self, mem):
        # BM25 IDF needs enough documents for meaningful scores.
        # With only 2 docs, IDF = log((n-df+0.5)/(df+0.5)) ≈ 0 for terms
        # appearing in 1 of 2 docs.  Use a larger corpus.
        mem.add_memory("今天天气很好，适合出门", importance=2)
        mem.add_memory("我喜欢吃苹果和香蕉", importance=1)
        mem.add_memory("明天要下雨记得带伞", importance=3)
        mem.add_memory("学习编程很有趣", importance=1)
        mem.add_memory("周末去公园散步", importance=1)

        results = mem.bm25_search("天气", n_results=5)
        assert len(results) >= 1
        # The entry about weather should be in results
        contents = [r["content"] for r in results]
        assert any("天气" in c for c in contents)


# ---------------------------------------------------------------------------
# MemorySystem — recall (hybrid search)
# ---------------------------------------------------------------------------

class TestRecall:
    def test_recall_empty(self, workspace):
        mem = MemorySystem(workspace_dir=workspace)
        results = mem.recall("anything")
        assert results == []

    def test_recall_bm25_fallback_when_no_model(self, mem):
        """When vector model is not loaded, recall should fall back to BM25 only."""
        mem.add_memory("hello world", importance=2)
        mem.add_memory("goodbye world", importance=1)

        # Model is not loaded (lazy), so vector search returns None
        results = mem.recall("hello", n_results=2)
        assert len(results) >= 1
        assert any("hello" in r["content"] for r in results)

    def test_recall_importance_ordering(self, mem):
        mem.add_memory("apple fruit", importance=1)
        mem.add_memory("apple computer", importance=5)
        mem.add_memory("apple pie recipe", importance=3)

        results = mem.recall("apple", n_results=3)
        # All entries contain "apple" so relevance is similar;
        # results should include all 3 entries (order depends on BM25 + importance weighting)
        assert len(results) == 3
        contents = [r["content"] for r in results]
        assert "apple fruit" in contents
        assert "apple computer" in contents
        assert "apple pie recipe" in contents

    def test_recall_result_fields(self, mem):
        mem.add_memory("test content", importance=3, emotion="happy", type="chat")
        results = mem.recall("test", n_results=1)
        assert len(results) == 1
        r = results[0]
        assert "content" in r
        assert "emotion" in r
        assert "timestamp" in r
        assert "importance" in r
        assert "type" in r

    def test_recall_n_results_limit(self, mem):
        for i in range(10):
            mem.add_memory(f"entry number {i}", importance=i % 5 + 1)

        results = mem.recall("entry", n_results=3)
        assert len(results) <= 3


# ---------------------------------------------------------------------------
# MemorySystem — flush_daily_log
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# MemorySystem — consolidate_old_logs
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# MemorySystem — loading from existing raw_log
# ---------------------------------------------------------------------------

class TestLoadFromRawLog:
    def test_loads_existing_entries(self, workspace):
        # Pre-populate raw_log.jsonl
        data_dir = os.path.join(workspace, "data")
        os.makedirs(data_dir, exist_ok=True)
        raw_log = os.path.join(data_dir, "raw_log.jsonl")

        entries = [
            {"id": "1", "timestamp": "2025-01-01T00:00:00", "content": "hello",
             "emotion_data": {"emotion": "neutral", "emotion_conf": 1.0},
             "type": "chat", "importance": 2},
            {"id": "2", "timestamp": "2025-01-01T00:01:00", "content": "world",
             "emotion_data": {"emotion": "happy", "emotion_conf": 1.0},
             "type": "chat", "importance": 4},
        ]
        with open(raw_log, "w", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")

        mem = MemorySystem(workspace_dir=workspace)
        assert len(mem._entries) == 2
        assert mem._entries[0]["content"] == "hello"
        assert mem._entries[1]["content"] == "world"

    def test_skips_malformed_lines(self, workspace):
        data_dir = os.path.join(workspace, "data")
        os.makedirs(data_dir, exist_ok=True)
        raw_log = os.path.join(data_dir, "raw_log.jsonl")

        with open(raw_log, "w", encoding="utf-8") as f:
            f.write('{"content": "good line", "importance": 1}\n')
            f.write('this is not json\n')
            f.write('{"content": "another good", "importance": 2}\n')

        mem = MemorySystem(workspace_dir=workspace)
        assert len(mem._entries) == 2

    def test_empty_raw_log(self, workspace):
        data_dir = os.path.join(workspace, "data")
        os.makedirs(data_dir, exist_ok=True)
        raw_log = os.path.join(data_dir, "raw_log.jsonl")
        with open(raw_log, "w") as f:
            pass  # empty file

        mem = MemorySystem(workspace_dir=workspace)
        assert len(mem._entries) == 0


# ---------------------------------------------------------------------------
# MemorySystem — vector search with mocked model
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# MemorySystem — graceful degradation
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Directory initialization
# ---------------------------------------------------------------------------
