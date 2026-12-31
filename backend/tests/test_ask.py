"""Offline tests for "ask this lecture": real Chroma, fake embedder and fake LLM.

Run from backend/:  python -m pytest tests -q
"""
import json
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from api import routes
from core import ask, generation, jobstore, vectorstore
from core.config import settings
from main import app
from models.schemas import JobStatus, TranscriptChunk

TOPICS = ["gradient descent", "decision trees", "neural networks", "clustering kmeans"]
VOCAB = " ".join(TOPICS).split()


class FakeEmbed:
    """Bag-of-words vectors over the topic words."""

    def __call__(self, input):
        return [[float(t.lower().count(w)) for w in VOCAB] + [0.01] for t in input]


class FakeLLM:
    def __init__(self):
        self.reply = {"answered": True, "answer": "It follows the slope.", "chunks": ["c0000"]}
        self.check = None  # verdicts; default: every sentence is backed by a real quote
        self.user = ""

    def __call__(self, system, user):
        if system == ask.CHECK_SYSTEM:
            n = len(re.findall(r"^\d+\. ", user, re.M))
            quote = {"verdict": "supported", "quote": "today we discuss"}
            return json.dumps({"sentences": self.check if self.check is not None else [{"n": i + 1, **quote} for i in range(n)]})
        self.user = user
        return json.dumps(self.reply)


@pytest.fixture
def llm(monkeypatch, tmp_path):
    fake = FakeLLM()
    monkeypatch.setattr(settings, "chroma_persist_dir", str(tmp_path / "chroma"))
    monkeypatch.setattr(settings, "retrieval_top_k", 2)
    monkeypatch.setattr(jobstore, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(vectorstore, "get_embedding_function", FakeEmbed)
    monkeypatch.setattr(generation, "call_llm", fake)
    monkeypatch.setattr(routes, "llm_available", lambda: True)
    return fake


def make_job(index=True, status=JobStatus.COMPLETED):
    job_id = str(uuid.uuid4())
    jobstore.create_job(job_id, "lecture.mp3")
    jobstore.update_job_status(job_id, status, 100, "")
    chunks = [
        TranscriptChunk(chunk_id=f"c{i:04d}", text=f"Today we discuss {t}.", start_time=i * 100, end_time=i * 100 + 90,
                        segment_ids=[i], token_count=8)
        for i, t in enumerate(TOPICS)
    ]
    jobstore.save_chunks(job_id, [c.model_dump() for c in chunks])
    if index:
        assert vectorstore.embed_and_store_chunks(job_id, chunks)
    return job_id


def post(job_id, question):
    return TestClient(app).post(f"/api/v1/jobs/{job_id}/ask", json={"question": question})


def test_retrieves_relevant_chunk_and_returns_its_timestamps(llm):
    llm.reply = {"answered": True, "answer": "They split on features [c0001].", "chunks": ["c0001"]}
    r = post(make_job(), "How do decision trees work?")
    assert r.status_code == 200, r.text
    assert r.json()["answered"] is True
    assert r.json()["answer"] == "They split on features."
    assert r.json()["source_timestamps"] == [{"start": 100, "end": 190}]
    sent = re.findall(r"\[(c\d{4}) \|", llm.user)
    assert "c0001" in sent and len(sent) == 2  # top-k only, not the whole lecture


@pytest.mark.parametrize("reply", [
    {"answered": False, "answer": "", "chunks": []},
    {"answered": True, "answer": "Paris.", "chunks": []},           # no source
    {"answered": True, "answer": "Paris.", "chunks": ["c9999"]},    # invented source
    {"answered": True, "answer": "", "chunks": ["c0000"]},
    {"answered": "false", "answer": "Paris.", "chunks": ["c0000"]},
])
def test_ungrounded_answers_are_not_shown(llm, reply):
    llm.reply = reply
    r = post(make_job(), "gradient descent: capital of France?")
    assert r.status_code == 200
    assert r.json()["answered"] is False
    assert r.json()["answer"] == ask.NOT_COVERED
    assert r.json()["source_timestamps"] == []


def test_missing_index_is_rebuilt_from_saved_chunks(llm):
    assert post(make_job(index=False), "What is gradient descent?").json()["answered"] is True


def test_errors(llm, monkeypatch):
    assert post("nope", "What is this?").status_code == 404
    assert post(make_job(status=JobStatus.TRANSCRIBING), "What is this?").status_code == 409
    job_id = make_job()
    assert post(job_id, "   a  ").status_code == 422
    assert post(job_id, "x" * 501).status_code == 422
    monkeypatch.setattr(ask, "call_llm_json", lambda *a: 1 / 0)
    r = post(job_id, "What is gradient descent?")
    assert r.status_code == 502 and "division" not in r.text
    monkeypatch.setattr(ask, "retrieve_relevant_chunks", lambda *a: [])
    assert post(job_id, "What is gradient descent?").status_code == 503
    monkeypatch.setattr(routes, "llm_available", lambda: False)
    assert post(job_id, "What is gradient descent?").status_code == 503


def test_sentences_the_lecture_does_not_support_are_removed(llm):
    llm.reply = {"answered": True, "chunks": ["c0000"], "answer":
                 "The lecture discusses gradient descent. It was invented by Cauchy. It makes machines smart. "
                 "The lecture does not cover its history."}
    llm.check = [
        {"n": 1, "verdict": "supported", "quote": "Today we discuss gradient descent."},
        {"n": 2, "verdict": "unsupported"},
        {"n": 3, "verdict": "supported", "quote": "tasks in a way we would consider smart"},  # quote is not in the lecture
        {"n": 4, "verdict": "gap"},
    ]
    r = post(make_job(), "What is gradient descent?").json()
    assert r["answered"] is True
    assert r["answer"] == "The lecture discusses gradient descent. The lecture does not cover its history."


@pytest.mark.parametrize("check", [[], [{"n": 1, "verdict": "unsupported"}], [{"n": 1, "verdict": "gap"}], [{"n": 9, "verdict": "supported", "quote": "today we discuss"}], ["bad"]])
def test_answer_with_nothing_supported_is_not_shown(llm, check):
    llm.check = check
    r = post(make_job(), "What is gradient descent?").json()
    assert r["answered"] is False and r["answer"] == ask.NOT_COVERED
