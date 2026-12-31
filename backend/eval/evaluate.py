"""Measure NoteSynth for the paper. Every number comes from a run; nothing is assumed.

Run from backend/ (uses the app's own chunks, vector store, prompts and settings):

  python eval/evaluate.py prepare                  # 1. draft test questions -> eval/data/questions.csv
     >>> open the CSV, fix or delete bad rows, put "yes" in the approved column <<<
  python eval/evaluate.py predict                  # 2. every system answers -> eval/data/predictions.jsonl
  python eval/evaluate.py score --judge gpt-6-luna # 3. metrics + 95% CIs    -> eval/results/*.csv, tables.md
  python eval/evaluate.py retrieval --embedders openai BAAI/bge-small-en-v1.5 ../embedder_ft/ft_embedder

Optional, need files you write by hand (JOB = folder name in uploads/jobs):
  python eval/evaluate.py transcript               # eval/data/refs/JOB.transcript.txt  -> WER, CER
  python eval/evaluate.py summary                  # eval/data/refs/JOB.summary.txt     -> ROUGE, BERTScore

Systems compared by predict:
  closed_book  LLM alone, no lecture           full_transcript  whole lecture in the prompt, no retrieval
  rag          top-k chunks, no check          rag_check        top-k chunks + sentence check (the app)
"""
import argparse
import csv
import json
import math
import random
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import ask, generation as gen  # noqa: E402
from core.config import settings  # noqa: E402

HERE = Path(__file__).resolve().parent
DATA, RESULTS = HERE / "data", HERE / "results"
JOBS = Path(settings.upload_dir) / "jobs"
FIELDS = ["qid", "job_id", "type", "question", "reference_answer", "gold_chunks", "gold_start_s", "approved"]
SYSTEMS = ["closed_book", "full_transcript", "rag", "rag_check"]
# USD per 1M tokens (input, output), OpenAI price pages, checked 2026-12-31. Unknown models get no cost.
PRICES = {"gpt-4o": (2.5, 10.0), "gpt-4o-mini": (0.15, 0.6), "gpt-6-luna": (0.10, 0.50)}

QGEN = """You write test questions for a lecture question-answering system. You get ONE lecture excerpt.
Write {n} questions a student might ask that this excerpt answers. Do not copy its wording and do not mention "the excerpt" or "the lecture".
Give a 1-3 sentence reference answer using only the excerpt.
Return JSON: {{"items": [{{"question": "...", "answer": "..."}}]}}"""
QGEN_OUT = """You get a lecture transcript. Write {n} questions on closely related topics that a student might ask but that this transcript does NOT answer, not even partly.
Return JSON: {{"items": [{{"question": "..."}}]}}"""
CLOSED = """Answer the student's question in 1-6 plain sentences. If you do not know, set "answered" to false.
Return JSON: {"answered": true, "answer": "..."}"""
JUDGE = """You grade an answer to a question about a lecture. You get the full transcript, a reference answer and the answer to grade.
1. Split the answer into separate factual claims. A claim is supported only if the transcript states or directly implies it; true facts missing from the transcript are NOT supported. Ignore statements that the lecture does not cover something.
2. correctness against the reference answer: 1 = same key facts, 0.5 = partly, 0 = wrong or missing.
3. relevancy: 1 = directly answers the question, 0.5 = partly, 0 = does not.
Return JSON: {"claims": [{"claim": "...", "supported": true}], "correctness": 1, "relevancy": 1}"""


# ---------------------------------------------------------------- helpers
def load_chunks(job):
    return json.loads((JOBS / job / "chunks.json").read_text(encoding="utf-8"))


def all_jobs():
    return sorted(p.parent.name for p in JOBS.glob("*/chunks.json"))


def excerpts(chunks):
    return "\n\n".join(f"[{c['chunk_id']} | {gen.fmt_ts(c['start_time'])}-{gen.fmt_ts(c['end_time'])}]\n{c['text']}" for c in chunks)


def read_questions():
    path = DATA / "questions.csv"
    if not path.exists():
        sys.exit("No eval/data/questions.csv yet. Run: python eval/evaluate.py prepare")
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if (r.get("approved") or "").strip().lower() in ("yes", "y", "1", "true")]
    if not rows:
        sys.exit('No approved questions. Open eval/data/questions.csv, check each row and put "yes" in the approved column.')
    return rows


def read_jsonl(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []


def append_jsonl(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def ci95(values_by_lecture, n=2000, seed=42):
    """Bootstrap 95% CI. Resamples whole lectures when there are 5 or more (questions from one
    lecture are not independent); otherwise resamples questions."""
    groups = [[v for v in g if v is not None] for g in values_by_lecture.values()]
    groups = [g for g in groups if g]
    flat = [v for g in groups for v in g]
    if len(flat) < 2:
        return None
    rng = random.Random(seed)
    stats = []
    for _ in range(n):
        s = [v for _ in groups for v in rng.choice(groups)] if len(groups) >= 5 else [rng.choice(flat) for _ in flat]
        stats.append(sum(s) / len(s))
    stats.sort()
    return stats[int(0.025 * n)], stats[int(0.975 * n) - 1]


def percentile(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, math.ceil(p / 100 * len(xs)) - 1))] if xs else None


def fmt(x, digits=3):
    return "n/a" if x is None else f"{x:.{digits}f}"


def cell(rows, key, digits=3):
    by_lecture = defaultdict(list)
    for r in rows:
        by_lecture[r["job_id"]].append(r.get(key))
    m = mean(v for g in by_lecture.values() for v in g)
    ci = ci95(by_lecture)
    return fmt(m, digits) + (f" [{ci[0]:.{digits}f}, {ci[1]:.{digits}f}]" if m is not None and ci else "")


def save_table(name, title, header, rows, note=""):
    RESULTS.mkdir(parents=True, exist_ok=True)
    with open(RESULTS / f"{name}.csv", "w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows([header] + rows)
    md = [f"### {title}", "", "| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    md += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows] + (["", note] if note else [])
    (RESULTS / f"{name}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n" + "\n".join(md) + f"\n\nSaved eval/results/{name}.csv and .md")


# ---------------------------------------------------------------- 1. prepare
def cmd_prepare(a):
    path = DATA / "questions.csv"
    if path.exists() and not a.overwrite:
        sys.exit("eval/data/questions.csv already exists (it may hold your review). Use --overwrite to replace it.")
    jobs = a.jobs or all_jobs()
    if not jobs:
        sys.exit(f"No processed lectures in {JOBS}. Upload some in the app first.")
    rows = []
    for job in jobs:
        chunks = load_chunks(job)
        print(f"{job}: {len(chunks)} chunks")
        for c in chunks:
            for it in gen.call_llm_json(QGEN.format(n=a.per_chunk), c["text"]).get("items", [])[: a.per_chunk]:
                rows.append({"job_id": job, "type": "answerable", "question": it["question"], "reference_answer": it["answer"], "gold_chunks": c["chunk_id"]})
        for it in gen.call_llm_json(QGEN_OUT.format(n=a.unanswerable), excerpts(chunks)).get("items", [])[: a.unanswerable]:
            rows.append({"job_id": job, "type": "unanswerable", "question": it["question"]})
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        for i, r in enumerate(rows, 1):
            w.writerow({"qid": f"q{i:04d}", **r})
    print(f"\nWrote {len(rows)} draft questions to {path}\n"
          'Now review them: fix or delete bad rows, add every chunk that answers the question to gold_chunks ("c0003 c0004"),\n'
          'and put "yes" in approved. Only approved rows are used.')


def cmd_approve(a):
    """Mark every row you have not rejected ("no") as approved. Run it only after reading them."""
    path = DATA / "questions.csv"
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        if (r.get("approved") or "").strip().lower() not in ("no", "n"):
            r["approved"] = "yes"
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"{sum(r['approved'] == 'yes' for r in rows)} approved, {sum(r['approved'] != 'yes' for r in rows)} rejected")


# ---------------------------------------------------------------- 2. predict
def run_system(system, job, question):
    """Return (answer, answered, sources, retrieved chunk ids)."""
    if system == "closed_book":
        d = gen.call_llm_json(CLOSED, question)
        ok = d.get("answered") is True and bool(d.get("answer"))
        return (d["answer"] if ok else ask.NOT_COVERED), ok, [], []
    seen = []
    real = ask._retrieve

    def retrieve(job_id, q):
        found = load_chunks(job_id) if system == "full_transcript" else real(job_id, q)
        seen.extend(c["chunk_id"] for c in found)
        return found

    old = settings.verify_outputs
    ask._retrieve, settings.verify_outputs = retrieve, system == "rag_check"
    try:
        r = ask.answer_question(job, question)
    finally:
        ask._retrieve, settings.verify_outputs = real, old
    return r.answer, r.answered, r.source_timestamps, seen


def cmd_predict(a):
    path = DATA / "predictions.jsonl"
    done = {(p["qid"], p["system"], p["model"]) for p in read_jsonl(path)}
    todo = [(q, s) for q in read_questions() for s in a.systems if (q["qid"], s, settings.llm_model) not in done]
    print(f"Model {settings.llm_model}: {len(todo)} predictions to make ({len(done)} already saved)")
    failed = 0
    for i, (q, s) in enumerate(todo, 1):
        usage = [0, 0, 0]

        def count(_model, tin, tout):
            usage[0] += tin
            usage[1] += tout
            usage[2] = max(usage[2], tin)

        gen.on_usage = count
        t = time.perf_counter()
        try:
            answer, answered, sources, retrieved = run_system(s, q["job_id"], q["question"])
        except Exception as e:  # not saved, so running predict again retries it
            failed += 1
            print(f"  {q['qid']} {s}: FAILED ({e})")
            continue
        finally:
            gen.on_usage = None
        append_jsonl(path, {"qid": q["qid"], "job_id": q["job_id"], "type": q["type"], "system": s, "model": settings.llm_model,
                            "question": q["question"], "answer": answer, "answered": answered, "sources": sources,
                            "retrieved": retrieved, "latency_s": round(time.perf_counter() - t, 3),
                            "input_tokens": usage[0], "output_tokens": usage[1], "largest_prompt_tokens": usage[2]})
        print(f"  [{i}/{len(todo)}] {q['qid']} {s}: {'answered' if answered else 'not covered'}")
    if failed:
        sys.exit(f"{failed} failed. Run predict again to retry only those.")


# ---------------------------------------------------------------- 3. score answers
def judge_one(p, q, judge_model):
    old = settings.llm_model
    settings.llm_model = judge_model
    try:
        d = gen.call_llm_json(JUDGE, f"Transcript:\n{excerpts(load_chunks(p['job_id']))}\n\nQuestion: {p['question']}\n"
                                     f"Reference answer: {q['reference_answer']}\nAnswer to grade: {p['answer']}")
    finally:
        settings.llm_model = old
    claims = [c for c in d.get("claims") or [] if isinstance(c, dict)]
    clip = lambda x: min(1.0, max(0.0, float(x)))  # noqa: E731
    return {"claims": claims, "correctness": clip(d["correctness"]), "relevancy": clip(d["relevancy"])}


def cmd_score(a):
    from rouge_score import rouge_scorer
    rouge = rouge_scorer.RougeScorer(["rougeL"], use_stemmer=True)
    questions = {q["qid"]: q for q in read_questions()}
    preds = [p for p in read_jsonl(DATA / "predictions.jsonl") if p["qid"] in questions]
    if not preds:
        sys.exit("No predictions yet. Run: python eval/evaluate.py predict")
    if any(p["model"] == a.judge for p in preds):
        print("WARNING: the judge is also one of the models being graded. Use a different judge for the paper.")
    cache_path = DATA / "judgements.jsonl"
    key = lambda p: (p["qid"], p["system"], p["model"], p["answer"], a.judge)  # noqa: E731
    cache = {tuple(j["key"]): j for j in read_jsonl(cache_path)}
    scored = []
    for i, p in enumerate(preds, 1):
        q = questions[p["qid"]]
        r = dict(p)
        r["cost"] = None
        if p["model"] in PRICES:
            pin, pout = PRICES[p["model"]]
            r["cost"] = (p["input_tokens"] * pin + p["output_tokens"] * pout) / 1e6
        if q["type"] == "unanswerable":
            r["refused"] = float(not p["answered"])
        else:
            r["coverage"] = float(p["answered"])
            r["correctness"] = r["relevancy"] = 0.0  # a refusal of an answerable question scores 0
            if p["answered"]:
                if key(p) not in cache:
                    print(f"  judging {i}/{len(preds)}")
                    cache[key(p)] = {"key": list(key(p)), **judge_one(p, q, a.judge)}
                    append_jsonl(cache_path, cache[key(p)])
                j = cache[key(p)]
                r["correctness"], r["relevancy"] = j["correctness"], j["relevancy"]
                r["rougeL"] = rouge.score(q["reference_answer"], p["answer"])["rougeL"].fmeasure
                if j["claims"]:
                    r["faithfulness"] = mean(float(c.get("supported") is True) for c in j["claims"])
                    r["any_unsupported"] = float(r["faithfulness"] < 1)
                if (q.get("gold_start_s") or "").strip() and p["sources"]:
                    r["ts_error"] = min(max(s["start"] - float(q["gold_start_s"]), float(q["gold_start_s"]) - s["end"], 0) for s in p["sources"])
        scored.append(r)

    groups = defaultdict(list)
    for r in scored:
        groups[(r["model"], r["system"])].append(r)
    order = sorted(groups, key=lambda g: (g[0], SYSTEMS.index(g[1])))
    n_l = len({r["job_id"] for r in scored})
    n_q = len({r["qid"] for r in scored})
    n_u = len({r["qid"] for r in scored if "refused" in r})
    note = (f"Mean [95% bootstrap CI]. {n_l} lecture(s), {n_q - n_u} answerable and {n_u} unanswerable questions. "
            f"Claims were judged by {a.judge} against the full transcript. Faithfulness covers answered questions only; "
            "correctness and relevancy count a refusal as 0.")
    if n_l < 5 or n_q < 100:
        note += " **Too small for conclusions: treat as a trial run.**"
    save_table("answers", "Answer quality (ablation)",
               ["Model", "System", "Faithfulness", "Answers with an unsupported claim", "Correctness", "Relevancy", "ROUGE-L", "Answered (answerable)", "Refused (unanswerable)", "Timestamp error (s)"],
               [[m, s] + [cell(groups[(m, s)], k) for k in ("faithfulness", "any_unsupported", "correctness", "relevancy", "rougeL", "coverage", "refused")]
                + [cell(groups[(m, s)], "ts_error", 1)] for m, s in order], note)
    save_table("performance", "Speed, tokens and cost per question",
               ["Model", "System", "P50 latency (s)", "P95 latency (s)", "Input tokens", "Output tokens", "Largest prompt (tokens)", "Cost per 1,000 questions (USD)"],
               [[m, s, fmt(percentile([r["latency_s"] for r in g], 50), 2), fmt(percentile([r["latency_s"] for r in g], 95), 2),
                 fmt(mean(r["input_tokens"] for r in g), 0), fmt(mean(r["output_tokens"] for r in g), 0), max(r["largest_prompt_tokens"] for r in g),
                 fmt(None if mean(r["cost"] for r in g) is None else 1000 * mean(r["cost"] for r in g), 2)]
                for m, s in order for g in [groups[(m, s)]]],
               "One request at a time, network time included. LLM cost only; the small embedding cost is not counted.")


# ---------------------------------------------------------------- retrieval
def embed(name, texts):
    import numpy as np
    if name == "openai":
        from openai import OpenAI
        client, out = OpenAI(api_key=settings.openai_api_key), []
        for i in range(0, len(texts), 100):
            out += [d.embedding for d in client.embeddings.create(input=texts[i:i + 100], model=settings.embedding_model).data]
        v = np.array(out, dtype="float32")
    else:
        from sentence_transformers import SentenceTransformer
        v = np.asarray(SentenceTransformer(name).encode(texts), dtype="float32")
    v = v / np.linalg.norm(v, axis=1, keepdims=True)
    if not np.isfinite(v).all():
        sys.exit(f"{name} returned invalid embeddings; results would be wrong")
    return v


def rank_metrics(ranked, gold, k):
    hits = [c in gold for c in ranked]
    first = hits.index(True) + 1 if True in hits else None
    dcg = sum(1 / math.log2(i + 2) for i, h in enumerate(hits[:k]) if h)
    ideal = sum(1 / math.log2(i + 2) for i in range(min(len(gold), k)))
    return {"hit1": float(hits[0]), "hit3": float(any(hits[:3])), "recall": sum(hits[:k]) / len(gold),
            "precision": sum(hits[:k]) / k, "mrr": 1 / first if first else 0.0, "ndcg": dcg / ideal}


def cmd_retrieval(a):
    qs = [q for q in read_questions() if q["type"] == "answerable"]
    chunks = {j: load_chunks(j) for j in {q["job_id"] for q in qs}}
    for q in qs:
        q["gold"] = set(q["gold_chunks"].replace(",", " ").split())
        bad = q["gold"] - {c["chunk_id"] for c in chunks[q["job_id"]]}
        if bad or not q["gold"]:
            sys.exit(f"{q['qid']}: gold_chunks {q['gold_chunks']!r} is empty or not in that lecture")
    rows = []
    for name in a.embedders:
        cv = {j: embed(name, [c["text"] for c in cs]) for j, cs in chunks.items()}
        qv = embed(name, [q["question"] for q in qs])
        res = []
        for q, v in zip(qs, qv):
            # not "@": NumPy 2.0 on Apple chips raises false overflow warnings there
            order = (-(cv[q["job_id"]] * v).sum(axis=1)).argsort(kind="stable")
            res.append({"job_id": q["job_id"], **rank_metrics([chunks[q["job_id"]][i]["chunk_id"] for i in order], q["gold"], a.k)})
        rows.append([settings.embedding_model if name == "openai" else name] + [cell(res, m) for m in ("hit1", "hit3", "recall", "precision", "mrr", "ndcg")])
    sizes = [len(c) for c in chunks.values()]
    note = f"Mean [95% bootstrap CI]. {len(chunks)} lecture(s), {len(qs)} questions, {min(sizes)}-{max(sizes)} chunks per lecture, searched within one lecture."
    if min(sizes) <= settings.retrieval_top_k:
        note += f" **Some lectures have {settings.retrieval_top_k} chunks or fewer, so the app always sends all of them; use longer lectures.**"
    save_table("retrieval", "Retrieval", ["Embedder", "Hit@1", "Hit@3", f"Recall@{a.k}", f"Precision@{a.k}", "MRR", f"nDCG@{a.k}"], rows, note)


# ---------------------------------------------------------------- transcript / summary
def refs(kind):
    found = {p.name[: -len(f".{kind}.txt")]: p.read_text(encoding="utf-8") for p in sorted((DATA / "refs").glob(f"*.{kind}.txt"))}
    if not found:
        sys.exit(f"No reference files. Write eval/data/refs/JOB.{kind}.txt by hand for one of: {', '.join(all_jobs())}")
    return found


def normalise(text):
    import re
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s']", " ", text.lower())).strip()


def cmd_transcript(a):
    import jiwer
    rows = []
    for job, ref in refs("transcript").items():
        data = json.loads((JOBS / job / "transcript.json").read_text(encoding="utf-8"))
        hyp, ref = normalise(" ".join(s["text"] for s in data["segments"])), normalise(ref)
        rows.append([job, a.label or settings.whisper_model, len(ref.split()), fmt(100 * jiwer.wer(ref, hyp), 2), fmt(100 * jiwer.cer(ref, hyp), 2)])
    save_table(f"transcription_{a.label or settings.whisper_model}", "Transcription", ["Lecture", "Whisper model", "Reference words", "WER (%)", "CER (%)"], rows,
               "Lower-cased, punctuation removed. The reference must cover the whole recording.")


def cmd_summary(a):
    from rouge_score import rouge_scorer
    kinds = ["rouge1", "rouge2", "rougeL"]
    scorer = rouge_scorer.RougeScorer(kinds, use_stemmer=True)
    pairs = [(j, r, gen.RAW_TS_RE.sub("", json.loads((JOBS / j / "summary.json").read_text(encoding="utf-8"))["summary"]).replace("**", "")) for j, r in refs("summary").items()]
    try:
        from bert_score import score as bert
        bs = [fmt(float(x)) for x in bert([h for _, _, h in pairs], [r for _, r, _ in pairs], lang="en")[2]]
    except ImportError:
        bs = ["not run (pip install bert-score)"] * len(pairs)
    rows = []
    for (j, r, h), b in zip(pairs, bs):
        s = scorer.score(r, h)
        rows.append([j] + [fmt(s[k].fmeasure) for k in kinds] + [b, f"{100 * len(h.split()) / sum(len(c['text'].split()) for c in load_chunks(j)):.1f}%"])
    save_table("summary", "Lecture summary", ["Lecture", "ROUGE-1", "ROUGE-2", "ROUGE-L", "BERTScore F1", "Length vs transcript"], rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--jobs", nargs="*")
    p.add_argument("--per-chunk", type=int, default=2)
    p.add_argument("--unanswerable", type=int, default=5, help="per lecture")
    p.add_argument("--overwrite", action="store_true")
    p.set_defaults(fn=cmd_prepare)
    sub.add_parser("approve", help='approve every row not marked "no", after you have read them').set_defaults(fn=cmd_approve)
    p = sub.add_parser("predict")
    p.add_argument("--systems", nargs="+", choices=SYSTEMS, default=SYSTEMS)
    p.set_defaults(fn=cmd_predict)
    p = sub.add_parser("score")
    p.add_argument("--judge", required=True, help="judge model; should differ from the answering model")
    p.set_defaults(fn=cmd_score)
    p = sub.add_parser("retrieval")
    p.add_argument("--embedders", nargs="+", default=["openai"], help='"openai", a Hugging Face name, or a local folder')
    p.add_argument("--k", type=int, default=5)
    p.set_defaults(fn=cmd_retrieval)
    p = sub.add_parser("transcript")
    p.add_argument("--label", help="Whisper model that produced the transcript (default: WHISPER_MODEL)")
    p.set_defaults(fn=cmd_transcript)
    sub.add_parser("summary").set_defaults(fn=cmd_summary)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
