import re
from .models import SummaryModelClient


class ThinkingSummarizer:
    def __init__(self, summary_client: SummaryModelClient, language: str = "en"):
        self.summary_client = summary_client
        self.language = language

    def _clean_result(self, text: str) -> str:
        """Strip trailing noise that small models often append."""
        text = text.strip()
        patterns = [
            r'\n*-{2,}\s*$',
            r'\n*—{2,}\s*$',
            r'\n*_{2,}\s*$',
            r'\n*={2,}\s*$',
            r'\n*~{2,}\s*$',
            r'\n*#+\s*$',
            r'\n{0,2}End of summary\.?\s*$',
            r'\n{0,2}Summary (done|complete|end)\.?\s*$',
            r'\n{0,2}\(Note:.*?\)\s*$',
            r'\n{0,2}Note:.*$',
            r'\n{0,2}P\.?S\.?:.*$',
            r'\n{0,2}This (summary|concludes|covers).*$',
            r'\n{0,2}The end\.?\s*$',
        ]
        for pattern in patterns:
            text = re.sub(pattern, '', text, flags=re.IGNORECASE)
        return text.strip()

    def split_into_blocks(self, text: str) -> list:
        blocks = re.split(r'\n{2,}', text)
        return [b.strip() for b in blocks if b.strip()]

    def summarize_block(self, block: str, step_num: int, on_chunk=None,
                        context: str = "") -> str:
        system_prompt = (
            "You are a specialized summarization assistant.\n"
            "Your sole task is to summarize your own thought process.\n"
            "You are given the recent conversation context so the summary stays "
            "relevant to what the user actually asked.\n"
            "Output format (strict):\n"
            "1. First line: a `##` heading with a SHORT topic phrase "
            "describing what this step is about. "
            "Do NOT use the first person in the heading "
            "(e.g. `## Analyzing user input`, not `## I analyzed user input`). "
            "No trailing punctuation.\n"
            "2. One blank line.\n"
            "3. Then the reasoning, written in the FIRST PERSON ('I'), "
            "but keep it SHORT and to the point: only the essential steps, "
            "decisions, or conclusions. Aim for 1-3 short sentences "
            "(roughly under 60 words). No filler, no restating the obvious, "
            "no redundant explanation.\n"
            "Do NOT output multiple `##` headings.\n"
            "Do NOT add closing remarks, notes, or extra sections.\n"
            f"You must always use {self.language} to output a summary."
        )

        prompt_parts = []
        if context:
            prompt_parts.append(f"## Context\n\n{context}")
        prompt_parts.append(
            f"## Step {step_num}\n\n{block}\n\n"
            "First write the title (a topic phrase, without using the first person), "
            "then leave a blank line, "
            "and then write a CONCISE first-person description "
            "(1-3 short sentences, only the key points):"
        )
        prompt = "\n\n".join(prompt_parts)

        try:
            result = self.summary_client.summarize(system_prompt, prompt, on_chunk=on_chunk)
            if not result.strip():
                raise ValueError("empty summary response")
            return self._clean_result(result)
        except Exception as e:
            fallback = (
                f"## Step {step_num}\n\n"
                f"- I summarized this step briefly: {block[:200]}..."
            )
            if on_chunk:
                on_chunk(fallback)
            return fallback