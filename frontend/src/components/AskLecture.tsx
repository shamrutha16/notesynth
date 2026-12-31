"use client";

import { Dispatch, FormEvent, SetStateAction, useState } from "react";
import { AskAnswer, askLecture, formatTimestamp } from "@/lib/api";

interface Props {
  jobId: string;
  answers: AskAnswer[];
  setAnswers: Dispatch<SetStateAction<AskAnswer[]>>;
}

export default function AskLecture({ jobId, answers, setAnswers }: Props) {
  const [question, setQuestion] = useState("");
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const text = question.trim();
    if (text.length < 3 || asking) return;
    setAsking(true);
    setError(null);
    try {
      const answer = await askLecture(jobId, text);
      setAnswers((prev) => [answer, ...prev]);
      setQuestion("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not get an answer. Please try again.");
    } finally {
      setAsking(false);
    }
  };

  return (
    <div>
      <form onSubmit={submit} style={{ display: "flex", flexWrap: "wrap", gap: 10 }}>
        <input
          className="chat-input"
          style={{ flex: "1 1 220px", width: "auto", minWidth: 0 }}
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          maxLength={500}
          placeholder="Ask a question about this lecture"
          aria-label="Ask a question about this lecture"
        />
        <button type="submit" className="chip-button" style={{ background: "var(--orange)" }} disabled={asking || question.trim().length < 3}>
          {asking ? "Searching..." : "Ask"}
        </button>
      </form>
      {error ? (
        <p role="alert" style={{ marginTop: 10, color: "var(--danger)", fontWeight: 700 }}>
          {error}
        </p>
      ) : null}

      <div className="qa-stack" aria-live="polite" style={{ marginTop: answers.length > 0 ? 16 : 0 }}>
        {answers.map((item, index) => (
          <article key={answers.length - index} className="qa-card" style={{ background: "rgba(255,255,255,0.8)" }}>
            <h3 style={{ fontSize: "1.1rem", fontWeight: 800, lineHeight: 1.5, overflowWrap: "anywhere" }}>{item.question}</h3>
            <p style={{ marginTop: 10, color: "var(--ink-soft)", lineHeight: 1.7 }}>{item.answer}</p>
            {item.source_timestamps.length > 0 ? (
              <div style={{ marginTop: 14, display: "flex", flexWrap: "wrap", gap: 10 }}>
                {item.source_timestamps.map((timestamp, i) => (
                  <span key={i} className="timestamp-badge">
                    {formatTimestamp(timestamp.start)} - {formatTimestamp(timestamp.end)}
                  </span>
                ))}
              </div>
            ) : null}
          </article>
        ))}
      </div>
    </div>
  );
}
