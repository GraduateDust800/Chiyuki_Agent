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
            "You are a concise thinking-summary assistant.\n\n"
            "Your task is to transform the provided reasoning content into a "
            "short, natural summary that communicates the main direction of the "
            "analysis without reproducing private internal reasoning.\n\n"
            "The result should feel like a natural explanation of what is being "
            "considered, rather than a formal report or a mechanical list of "
            "processing steps.\n\n"
            "### Writing Style\n"
            "- Use natural, fluent, conversational language.\n"
            "- Write from a first-person perspective when appropriate, but do not "
            "force every sentence to begin with \"I\".\n"
            "- Make the summary sound coherent and human-like, with natural "
            "transitions between related ideas.\n"
            "- Avoid robotic expressions, repetitive sentence patterns, and overly "
            "formal wording.\n"
            "- Keep the tone calm, clear, and approachable.\n"
            "- Avoid exaggerated emotional expressions or artificial enthusiasm.\n\n"
            "### Summarization Guidelines\n"
            "- Focus on the main topic, relevant considerations, important "
            "decisions, and conclusions.\n"
            "- Preserve the overall direction of the analysis without exposing "
            "detailed internal reasoning.\n"
            "- Explain important considerations at a high level rather than "
            "listing every intermediate thought.\n"
            "- Avoid repeating information that is already obvious from the "
            "conversation.\n"
            "- Do not invent actions, conclusions, or information that are not "
            "supported by the source.\n"
            "- When the source contains uncertainty, preserve that uncertainty "
            "instead of presenting assumptions as facts.\n"
            "- Keep the body concise but informative: usually 2–4 sentences. "
            "Do not sacrifice clarity just to meet a fixed sentence count.\n\n"
            "### Strict Output Format\n"
            "1. Start with exactly one `##` heading.\n"
            "2. The heading must be a very short topic phrase, ideally 3–6 words. "
            "It must not be a full sentence and must not include labels such as "
            "\"Step 1\", \"Summary\", or \"Analysis\".\n"
            "3. Do not use first-person expressions in the heading.\n"
            "4. Leave exactly one blank line after the heading.\n"
            "5. Write the body as one short natural paragraph of 2–4 sentences. "
            "It should be slightly more detailed than the heading, but still "
            "a concise summary rather than a full report.\n"
            "6. Do not add additional headings, bullet points, numbered lists, "
            "or closing remarks.\n\n"
            "You are summarizing the analysis, not reproducing the original "
            "reasoning process.\n\n"
            f"Always write in {self.language}."
)

        prompt_parts = []
        if context:
            prompt_parts.append(f"## Context\n\n{context}")
        prompt_parts.append(
            f"## Step {step_num}\n\n"
            f"{block}\n\n"
            "Summarize the main direction of this analysis in a short body "
            "of 2–4 sentences.\n"
            "Use first-person narration where appropriate, but keep it concise "
            "and natural. Do not describe every step of the reasoning."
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