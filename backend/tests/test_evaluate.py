"""Offline tests for eval/evaluate.py (fake LLM, fake embedder, real Chroma)."""
import csv
import importlib.util
import json
from pathlib import Path

import pytest

pytest.importorskip("rouge_score")
pytest.importorskip("jiwer")

from core import ask, generation as gen, jobstore, vectorstore
from core.config import settings
from models.schemas import TranscriptChunk
from tests.test_ask import TOPICS, FakeEmbed

spec = importlib.util.spec_from_file_location("evaluate", Path(__file__).parents[1] / "eval" / "evaluate.py")
ev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ev)


@pytest.fixture
def lab(monkeypatch, tmp_path):
    monkeypatch.setattr(ev, "DATA", tmp_path / "data")
    monkeypatch.setattr(ev, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(ev, "JOBS", tmp_path / "up" / "jobs")
    monkeypatch.setattr(jobstore, "UPLOAD_DIR", tmp_path / "up")
    monkeypatch.setattr(settings, "chroma_persist_dir", str(tmp_path / "chroma"))
    monkeypatch.setattr(settings, "retrieval_top_k", 2)
    monkeypatch.setattr(settings, "llm_model", "gpt-4o")
    monkeypatch.setattr(vectorstore, "get_embedding_function", FakeEmbed)
    chunks = [TranscriptChunk(chunk_id=f"c{i:04d}", text=f"Today we discuss {t}.", start_time=i * 100, end_time=i * 100 + 90, segment_ids=[i], token_count=8)
              for i, t in enumerate(TOPICS)]
    jobstore.save_chunks("job1", [c.model_dump() for c in chunks])
    calls = []

    def llm(system, user):
        calls.append(system)
        gen.on_usage and gen.on_usage(settings.llm_model, 1000, 100)
        if system.startswith("You write test questions"):
            return json.dumps({"items": [{"question": f"Explain: {user[17:-1]}?", "answer": user}]})
        if system.startswith("You get a lecture transcript"):
            return json.dumps({"items": [{"question": "What is reinforcement learning?"}]})
        if system == ask.CHECK_SYSTEM:
            return json.dumps({"sentences": [{"n": 1, "verdict": "supported", "quote": "Today we discuss"}, {"n": 2, "verdict": "unsupported"}]})
        if system == ev.JUDGE:
            answer = user.split("Answer to grade: ")[1]
            return json.dumps({"claims": [{"claim": "a", "supported": True}] + ([{"claim": "b", "supported": False}] if "smart" in answer else []), "correctness": 1, "relevancy": 1})
        if "reinforcement" in user.split("question:")[-1]:
            return json.dumps({"answered": system == ev.CLOSED, "answer": "Agents learn.", "chunks": []})
        return json.dumps({"answered": True, "answer": "They discuss it. Machines are smart.", "chunks": ["c0000", "c0001", "c0002", "c0003"]})

    monkeypatch.setattr(gen, "call_llm", llm)
    monkeypatch.setattr(ev, "embed", lambda name, texts: __import__("numpy").array(FakeEmbed()(texts)))
    return calls


def approve():
    p = ev.DATA / "questions.csv"
    rows = list(csv.DictReader(open(p, encoding="utf-8-sig")))
    for r in rows:
        r["approved"] = "yes"
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ev.FIELDS)
        w.writeheader()
        w.writerows(rows)


def table(name):
    return {(r.get("System") or r.get("Embedder")): r for r in csv.DictReader(open(ev.RESULTS / f"{name}.csv", encoding="utf-8"))}


def test_full_run(lab):
    ev.main(["prepare", "--per-chunk", "1", "--unanswerable", "1"])
    with pytest.raises(SystemExit):  # nothing approved yet
        ev.main(["predict"])
    approve()
    with pytest.raises(SystemExit):  # does not overwrite a reviewed file
        ev.main(["prepare"])
    ev.main(["predict"])
    assert len(ev.read_jsonl(ev.DATA / "predictions.jsonl")) == 5 * 4
    n = len(lab)
    ev.main(["predict"])
    assert len(lab) == n  # finished predictions are not paid for twice
    ev.main(["score", "--judge", "judge-model"])
    t = table("answers")
    assert t["rag"]["Faithfulness"].startswith("0.500")
    assert t["rag_check"]["Faithfulness"].startswith("1.000")  # the check removed the invented sentence
    assert t["rag"]["Refused (unanswerable)"].startswith("1.000")
    assert t["closed_book"]["Refused (unanswerable)"].startswith("0.000")
    perf = table("performance")
    assert perf["rag"]["Input tokens"] == "1000" and perf["rag"]["Cost per 1,000 questions (USD)"] == "3.50"
    assert settings.llm_model == "gpt-4o" and settings.verify_outputs is True
    ev.main(["retrieval", "--embedders", "x"])
    assert table("retrieval")["x"]["Hit@1"].startswith("1.000")


def test_rank_metrics():
    m = ev.rank_metrics(["a", "b", "c", "d", "e", "f"], {"b", "f"}, 5)
    assert m["hit1"] == 0 and m["hit3"] == 1 and m["mrr"] == 0.5 and m["recall"] == 0.5 and m["precision"] == 0.2
    assert m["ndcg"] == pytest.approx((1 / 1.5849625) / (1 + 1 / 1.5849625), abs=1e-6)


def test_transcript_and_summary(lab):
    d, r = ev.JOBS / "job1", ev.DATA / "refs"
    r.mkdir(parents=True)
    (d / "transcript.json").write_text(json.dumps({"segments": [{"text": "Hello, big"}, {"text": "word"}]}))
    (d / "summary.json").write_text(json.dumps({"summary": "**A** good summary [00:00-01:00]"}))
    (r / "job1.transcript.txt").write_text("hello big world")
    (r / "job1.summary.txt").write_text("a good summary")
    ev.main(["transcript", "--label", "small"])
    assert "33.33" in (ev.RESULTS / "transcription_small.csv").read_text()
    ev.main(["summary"])
    assert "1.000,1.000,1.000" in (ev.RESULTS / "summary.csv").read_text()


def test_openai_parameters_match_the_model():
    assert "max_tokens" in gen._openai_limits("gpt-4o")
    new = gen._openai_limits("gpt-6-luna")
    assert "max_completion_tokens" in new and "temperature" not in new and "max_tokens" not in new


def test_approve_keeps_rejections(lab):
    ev.main(["prepare", "--per-chunk", "1", "--unanswerable", "1"])
    p = ev.DATA / "questions.csv"
    rows = list(csv.DictReader(open(p, encoding="utf-8-sig")))
    rows[0]["approved"] = "no"
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ev.FIELDS)
        w.writeheader()
        w.writerows(rows)
    ev.main(["approve"])
    assert [r["qid"] for r in ev.read_questions()] == [r["qid"] for r in rows[1:]]
