"use client";

import { FormEvent, useEffect, useMemo, useState } from "react";
import Icon from "./Icon";

type Message = {
  id: string;
  role: "bot" | "user";
  text: string;
};

const FAQS = [
  {
    match: ["flashcard", "mcq", "quiz"],
    answer:
      "Both are written from your lecture. Flashcards have a question on the front, the answer on the back, and an easy, medium, or hard tag. MCQs give four options, then show the correct answer with an explanation. Each one lists the timestamps it came from.",
  },
  {
    match: ["ask a question", "ask the lecture", "ask about", "q&a"],
    answer:
      "Process a lecture, then open the Q&A tab and type your question in the box at the top. Answers come only from that lecture, with timestamps. If the lecture does not cover it, NoteSynth says so. This help chat only answers questions about using the app.",
  },
  {
    match: ["dashboard", "navigate", "results"],
    answer:
      "Use the tabs to switch between notes, summary, flashcards, MCQs, and Q&A. Your lecture details and the full transcript are next to them, and New lecture takes you back to the upload page.",
  },
  {
    match: ["what does this app do", "what is this", "what does notesynth do"],
    answer:
      "NoteSynth turns lecture audio into study material. Upload a file or record live, and it creates notes, a summary, flashcards, MCQs, and Q&A with timestamps from the audio.",
  },
  {
    match: ["not working", "error", "troubleshoot", "problem", "failed", "stuck"],
    answer:
      "Try uploading the file again. If you are recording, check that your browser is allowed to use the microphone. Long lectures can take several minutes to transcribe.",
  },
  {
    match: ["how do i use", "how to use", "how does this work"],
    answer:
      "Upload a lecture or record one, then wait while it is transcribed. When it finishes, you can switch between notes, summary, flashcards, MCQs, and Q&A.",
  },
  {
    match: ["upload", "record", "supported file", "file types"],
    answer:
      "Drag a file into the upload box or click it to browse. MP3, M4A, WAV, FLAC, WEBM, OGG, and MP4 all work. You can also switch to Record audio and record in your browser.",
  },
  {
    match: ["pricing", "price", "plans", "cost"],
    answer: "NoteSynth is a student project and has no paid plans.",
  },
];

const STARTER_MESSAGES: Message[] = [
  {
    id: "welcome",
    role: "bot",
    text: "Hey - I can help you use NoteSynth. To ask about a lecture, use the Q&A tab after it has been processed.",
  },
];

const QUICK_PROMPTS = [
  "What does this app do?",
  "How do I upload a lecture?",
  "How do I use the dashboard?",
  "How do flashcards and MCQs work?",
];

function getReply(input: string): string {
  const normalized = input.toLowerCase().trim();
  const hit = FAQS.find((faq) => faq.match.some((phrase) => normalized.includes(phrase)));
  if (hit) return hit.answer;
  return "I can only help with using the app: uploads, recording, results, flashcards, MCQs, and Q&A. To ask about your lecture, use the Q&A tab.";
}

export default function ChatWidget() {
  const [open, setOpen] = useState(false);
  const [input, setInput] = useState("");
  const [messages, setMessages] = useState<Message[]>(STARTER_MESSAGES);
  const [typing, setTyping] = useState<string | null>(null);

  const quickPrompts = useMemo(() => QUICK_PROMPTS, []);

  useEffect(() => {
    if (!typing) return;
    const target = typing;
    let index = 0;
    const id = window.setInterval(() => {
      index += 1;
      setMessages((prev) => {
        const rest = prev.filter((message) => message.id !== "typing");
        return [
          ...rest,
          {
            id: "typing",
            role: "bot",
            text: target.slice(0, index),
          },
        ];
      });
      if (index >= target.length) {
        window.clearInterval(id);
        setMessages((prev) =>
          prev.map((message) =>
            message.id === "typing" ? { ...message, id: `bot-${Date.now()}` } : message,
          ),
        );
        setTyping(null);
      }
    }, 18);

    return () => window.clearInterval(id);
  }, [typing]);

  const sendMessage = (text: string) => {
    const value = text.trim();
    if (!value || typing) return;

    setMessages((prev) => [...prev, { id: `user-${Date.now()}`, role: "user", text: value }]);
    setInput("");

    window.setTimeout(() => {
      setTyping(getReply(value));
    }, 180);
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    sendMessage(input);
  };

  return (
    <>
      {open && (
        <div className="chat-panel slide-in">
          <div className="panel-header">
            <div>
              <div style={{ display: "flex", alignItems: "center", gap: 10, fontWeight: 800 }}>
                <Icon name="chat" size={18} />
                Study Buddy
              </div>
              <p style={{ marginTop: 4, color: "var(--ink-soft)", fontSize: "0.9rem" }}>
                Quick product help, without leaving the page.
              </p>
            </div>
            <button className="icon-button" onClick={() => setOpen(false)} aria-label="Close chat">
              <Icon name="close" size={16} />
            </button>
          </div>

          <div className="panel-body">
            <div className="chat-log">
              {messages.map((message) => (
                <div key={message.id} className={`message ${message.role}`}>
                  {message.text}
                </div>
              ))}
            </div>

            <div className="quick-prompts">
              {quickPrompts.map((prompt) => (
                <button
                  key={prompt}
                  className="chip-button"
                  type="button"
                  onClick={() => sendMessage(prompt)}
                >
                  {prompt}
                </button>
              ))}
            </div>

            <form onSubmit={handleSubmit} style={{ display: "grid", gridTemplateColumns: "1fr auto", gap: 12, marginTop: 16 }}>
              <input
                className="chat-input"
                placeholder="Ask how to use NoteSynth"
                value={input}
                onChange={(event) => setInput(event.target.value)}
              />
              <button className="icon-button" type="submit" aria-label="Send question">
                <Icon name="send" size={18} />
              </button>
            </form>
          </div>
        </div>
      )}

      <div className="chat-launcher">
        <button className="floating-button" onClick={() => setOpen((value) => !value)}>
          <Icon name="chat" size={18} />
          {open ? "Hide Chat" : "Ask NoteSynth"}
        </button>
      </div>
    </>
  );
}
