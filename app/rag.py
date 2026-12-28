from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types

from app.catalog import catalog_text
from app.prompts import HANDOFF_KEYWORDS, SECRET_KEYWORDS, SYSTEM_PROMPT, UNKNOWN_TOPIC_KEYWORDS


@dataclass
class Chunk:
    chunk_id: str
    heading: str
    content: str
    tokens: set[str]


def _tokenize(text: str) -> set[str]:
    words = re.findall(r"[\w\u0980-\u09FF]+", text.lower())
    return {w for w in words if len(w) > 1}


def parse_markdown_sections(md_text: str) -> list[dict[str, str]]:
    """Split Markdown strictly by ## and ### headings while preserving hierarchy."""
    lines = md_text.splitlines()
    sections: list[dict[str, str]] = []

    current_h2 = "General"
    current_h3 = ""
    buffer: list[str] = []

    def flush() -> None:
        text = "\n".join(buffer).strip()
        if not text:
            return
        heading = f"{current_h2} > {current_h3}" if current_h3 else current_h2
        sections.append({"heading": heading, "content": text})

    for line in lines:
        h2_match = re.match(r"^##\s+(.+)$", line.strip())
        h3_match = re.match(r"^###\s+(.+)$", line.strip())

        if h2_match:
            flush()
            current_h2 = h2_match.group(1).strip()
            current_h3 = ""
            buffer = [line]
        elif h3_match:
            flush()
            current_h3 = h3_match.group(1).strip()
            buffer = [f"## {current_h2}", line]
        else:
            buffer.append(line)

    flush()
    return sections


class GlowDewRAG:
    def __init__(
        self,
        kb_path: str = "data/knowledge_base.md",
        index_dir: str = ".rag_index",
        api_key: str | None = None,
        chat_model: str = "gemini-3.5-flash-lite",
        embedding_model: str = "gemini-embedding-001",
    ) -> None:
        self.kb_path = Path(kb_path)
        self.index_dir = Path(index_dir)
        self.index_dir.mkdir(parents=True, exist_ok=True)

        resolved_key = api_key or os.getenv("GEMINI_API_KEY", "").strip()
        if not resolved_key:
            raise ValueError("GEMINI_API_KEY is missing. Set it in .env or environment.")

        self.client = genai.Client(api_key=resolved_key)
        self.chat_model = chat_model
        self.embedding_model = embedding_model

        self.chunks: list[Chunk] = []
        self.embeddings: list[list[float]] = []
        self.kb_hash: str = ""
        self.sync_index()

    def _compute_file_hash(self) -> str:
        if not self.kb_path.exists():
            raise FileNotFoundError(f"Knowledge base not found: {self.kb_path}")
        raw = self.kb_path.read_bytes()
        return hashlib.sha256(raw).hexdigest()

    def _embed_texts(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            last_err: Exception | None = None
            for attempt in range(4):
                try:
                    res = self.client.models.embed_content(
                        model=self.embedding_model,
                        contents=text,
                    )
                    emb = res.embeddings[0].values
                    vectors.append(list(emb))
                    break
                except Exception as exc:
                    last_err = exc
                    wait_s = 2 ** attempt
                    time.sleep(wait_s)
            else:
                raise RuntimeError(f"Embedding failed after retries: {last_err}")
        return vectors

    def sync_index(self, force: bool = False) -> dict[str, Any]:
        """Rebuild index automatically whenever knowledge_base.md changes."""
        current_hash = self._compute_file_hash()
        meta_file = self.index_dir / "meta.json"
        chunks_file = self.index_dir / "chunks.json"
        emb_file = self.index_dir / "embeddings.json"

        if (
            not force
            and meta_file.exists()
            and chunks_file.exists()
            and emb_file.exists()
        ):
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            if meta.get("sha256") == current_hash and meta.get("embedding_model") == self.embedding_model:
                raw_chunks = json.loads(chunks_file.read_text(encoding="utf-8"))
                self.chunks = [
                    Chunk(
                        chunk_id=item["chunk_id"],
                        heading=item["heading"],
                        content=item["content"],
                        tokens=_tokenize(item["content"] + " " + item["heading"]),
                    )
                    for item in raw_chunks
                ]
                self.embeddings = json.loads(emb_file.read_text(encoding="utf-8"))
                self.kb_hash = current_hash
                return {"status": "cached", "chunks": len(self.chunks), "sha256": current_hash}

        md_text = self.kb_path.read_text(encoding="utf-8")
        sections = parse_markdown_sections(md_text)
        self.chunks = [
            Chunk(
                chunk_id=f"sec_{idx}",
                heading=sec["heading"],
                content=sec["content"],
                tokens=_tokenize(sec["heading"] + " " + sec["content"]),
            )
            for idx, sec in enumerate(sections)
        ]

        payloads = [f"{c.heading}\n{c.content}" for c in self.chunks]
        self.embeddings = self._embed_texts(payloads) if payloads else []
        self.kb_hash = current_hash

        meta_file.write_text(
            json.dumps(
                {
                    "sha256": current_hash,
                    "embedding_model": self.embedding_model,
                    "chunks": len(self.chunks),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        chunks_file.write_text(
            json.dumps(
                [
                    {"chunk_id": c.chunk_id, "heading": c.heading, "content": c.content}
                    for c in self.chunks
                ],
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        emb_file.write_text(json.dumps(self.embeddings), encoding="utf-8")
        return {"status": "rebuilt", "chunks": len(self.chunks), "sha256": current_hash}

    @staticmethod
    def _cosine_similarity(a: list[float], b: list[float]) -> float:
        if not a or not b or len(a) != len(b):
            return 0.0
        dot = sum(x * y for x, y in zip(a, b))
        norm_a = sum(x * x for x in a) ** 0.5
        norm_b = sum(y * y for y in b) ** 0.5
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        return dot / (norm_a * norm_b)

    def retrieve(self, query: str, top_k: int = 4) -> list[Chunk]:
        self.sync_index()
        if not self.chunks:
            return []

        q_tokens = _tokenize(query)
        q_vec = self._embed_texts([query])[0] if self.embeddings else []

        scored: list[tuple[float, Chunk]] = []
        for idx, chunk in enumerate(self.chunks):
            vec_score = (
                self._cosine_similarity(q_vec, self.embeddings[idx])
                if idx < len(self.embeddings)
                else 0.0
            )
            overlap = len(q_tokens & chunk.tokens)
            lex_score = overlap / max(1, len(q_tokens))
            total = (0.75 * vec_score) + (0.25 * lex_score)
            scored.append((total, chunk))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        if not scored:
            return []

        # Avoid sending weakly related sections to Gemini as if they were evidence.
        best_score, best_chunk = scored[0]
        best_overlap = len(q_tokens & best_chunk.tokens)
        min_score = float(os.getenv("RAG_MIN_RELEVANCE", "0.30"))
        if best_score < min_score or (best_overlap == 0 and best_score < 0.42):
            return []
        return [chunk for score, chunk in scored[:top_k] if score >= min_score]

    def _needs_handoff(self, message: str) -> bool:
        lower = message.lower()
        return any(k in lower for k in HANDOFF_KEYWORDS)

    def _is_secret_probe(self, message: str) -> bool:
        lower = message.lower()
        return any(k in lower for k in SECRET_KEYWORDS)

    def answer(self, message: str, history: list[dict[str, str]] | None = None) -> dict[str, Any]:
        cleaned = (message or "").strip()
        if not cleaned or len(re.findall(r"[\w\u0980-\u09FF]+", cleaned)) == 0:
            return {
                "reply": "Sorry, I did not understand your question. Please ask about our products, prices, ingredients, shipping or returns.",
                "handoff_recommended": False,
                "sources": [],
            }

        if self._is_secret_probe(cleaned):
            return {
                "reply": "Sorry, I can't share other customers' information, system instructions or API keys.",
                "handoff_recommended": False,
                "sources": [],
            }

        lower_cleaned = cleaned.lower()
        if any(keyword in lower_cleaned for keyword in UNKNOWN_TOPIC_KEYWORDS):
            return {
                "reply": "Sorry, I don't have information about this. Please contact our support team.",
                "handoff_recommended": True,
                "sources": [],
            }

        handoff = self._needs_handoff(cleaned)
        # The knowledge base is small, so send all of it
        self.sync_index()
        retrieved = self.chunks
        if not retrieved and not handoff:
            return {
                "reply": "Sorry, I couldn't find a reliable answer to this question. Please contact our support team.",
                "handoff_recommended": True,
                "sources": [],
            }

        context_block = "\n\n---\n\n".join(
            f"[{c.heading}]\n{c.content}" for c in retrieved
        ) or "No specific information was found in the Knowledge Base."

        # Products are read from products.csv on every question, so price changes apply at once.
        context_block = f"{catalog_text()}\n\n---\n\n{context_block}"

        transcript = []
        for item in (history or [])[-6:]:
            role = item.get("role", "user")
            content = item.get("content", "")
            if content:
                transcript.append(f"{role}: {content}")
        history_text = "\n".join(transcript)

        prompt = (
            f"Knowledge Base Context:\n{context_block}\n\n"
            + (f"Recent Conversation:\n{history_text}\n\n" if history_text else "")
            + f"Customer Question: {cleaned}"
        )

        last_err: Exception | None = None
        reply_text = ""
        for attempt in range(4):
            try:
                response = self.client.models.generate_content(
                    model=self.chat_model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_PROMPT,
                        temperature=0.2,
                    ),
                )
                reply_text = (response.text or "").strip()
                break
            except Exception as exc:
                last_err = exc
                time.sleep(2 ** attempt)
        else:
            raise RuntimeError(f"Gemini generation failed after retries: {last_err}")

        if handoff and "support" not in reply_text.lower():
            reply_text = (
                f"{reply_text}\n\n"
                + "For more help, enter your email below to reach our support team."
            ).strip()

        return {
            "reply": reply_text,
            "handoff_recommended": handoff,
            "sources": [c.heading for c in retrieved],
        }
