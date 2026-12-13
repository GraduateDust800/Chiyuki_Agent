"""Whitespace hygiene for outgoing QQ messages.

Two bugs motivated these tests:

* a ``[Sticker:…]`` marker that matched nothing used to be deleted on its own,
  leaving the newline before *and* after it behind - i.e. a blank line in the
  middle of the reply;
* a reply that ended up in a single bubble (smart segmentation declined to
  split it, or segmentation was off) still carried the model's blank lines, so
  QQ showed an empty line inside one message.

Both must stay fixed: no outgoing message may contain a blank line, and a
dropped marker may never turn one reply into a burst of tiny messages.
"""
from __future__ import annotations

import unittest

from plugins.qq_adapter import adapter as adapter_mod
from plugins.qq_adapter.segmentation import segment_reply, tidy_message_text
from plugins.stickers import (
    inline_marker_spans,
    remove_marker_at,
    strip_inline_markers,
    tidy_spacing,
)


def _make_planner(resolvable):
    """A QQAdapter instance with just enough wiring for sticker planning."""
    planner = object.__new__(adapter_mod.QQAdapter)
    planner._MAX_INLINE_STICKERS = 3
    planner._dbg = lambda *args, **kwargs: None
    planner._resolve_inline_sticker = (
        lambda query: ({"id": query}, f"/tmp/{query}.png")
        if query in resolvable else None
    )
    return planner


class StripMarkersTest(unittest.TestCase):
    def test_standalone_marker_takes_its_line_with_it(self):
        # The marker owns the line: the reply must read as two consecutive
        # lines, not two paragraphs with a hole between them.
        self.assertEqual(strip_inline_markers("A\n[Sticker:x]\nB"), "A\nB")

    def test_paragraph_break_is_preserved(self):
        # A marker between two paragraphs still leaves a paragraph break, but
        # never a run of blank lines.
        self.assertEqual(strip_inline_markers("A\n\n[Sticker:x]\n\nB"), "A\n\nB")

    def test_inline_marker_leaves_no_double_space(self):
        self.assertEqual(strip_inline_markers("开头 [Sticker:x] 结尾"), "开头 结尾")

    def test_leading_marker_line_is_dropped(self):
        self.assertEqual(strip_inline_markers("[Sticker:x]\n只有正文"), "只有正文")

    def test_tidy_spacing_collapses_blank_runs(self):
        self.assertEqual(tidy_spacing("\n\nA\n\n\n\nB\n\n"), "A\n\nB")


class RemoveMarkerAtTest(unittest.TestCase):
    def test_standalone_marker_swallows_its_newline(self):
        text = "A\n[Sticker:y]\nB"
        start, end, _ = inline_marker_spans(text)[0]
        cleaned, offset = remove_marker_at(text, start, end)
        self.assertEqual(cleaned, "A\nB")
        self.assertEqual(offset, 2)

    def test_inline_marker_removed_in_place(self):
        text = "A [Sticker:y] B"
        start, end, _ = inline_marker_spans(text)[0]
        cleaned, offset = remove_marker_at(text, start, end)
        self.assertEqual(cleaned, "A  B")
        self.assertEqual(offset, 2)


class InlinePlanTest(unittest.TestCase):
    def test_dropped_marker_leaves_no_blank_line(self):
        planner = _make_planner({"ok"})
        text = "第一段\n\n[Sticker:ok]\n\n第二段\n[Sticker:不存在]\n\n第三段"
        plan, cleaned = planner._plan_inline_stickers(text)
        self.assertIsNotNone(plan)
        runs = [value for kind, value in plan if kind == "text"]
        self.assertEqual(runs, ["第一段", "第二段\n\n第三段"])
        for run in runs:
            self.assertNotIn("\n\n\n", run)

    def test_all_dropped_falls_back_to_one_message(self):
        planner = _make_planner(set())
        plan, cleaned = planner._plan_inline_stickers(
            "今天好开心呀~\n[Sticker:不存在]\n主人也要开心哦")
        self.assertIsNone(plan)
        self.assertEqual(cleaned, "今天好开心呀~\n主人也要开心哦")

    def test_marker_alone_on_its_line_does_not_split_the_text(self):
        planner = _make_planner({"摸头"})
        plan, _ = planner._plan_inline_stickers(
            "喵~ 主人辛苦了\n[Sticker:摸头]\n记得早点休息呀")
        self.assertEqual([kind for kind, _ in plan], ["text", "sticker", "text"])
        self.assertEqual([value for kind, value in plan if kind == "text"],
                         ["喵~ 主人辛苦了", "记得早点休息呀"])

    def test_sticker_cap_drops_extra_markers(self):
        planner = _make_planner({"a"})
        text = "\n".join([f"第{i}段 [Sticker:a]" for i in range(5)])
        plan, _ = planner._plan_inline_stickers(text)
        self.assertEqual(sum(1 for kind, _ in plan if kind == "sticker"), 3)


class TidyMessageTextTest(unittest.TestCase):
    def test_blank_lines_collapse_inside_one_message(self):
        raw = "第一段\n\n第二段\n\n\n第三段"
        self.assertEqual(tidy_message_text(raw), "第一段\n第二段\n第三段")

    def test_trailing_spaces_and_edges_are_trimmed(self):
        self.assertEqual(tidy_message_text("\n  A  \n\nB\n"), "A\nB")

    def test_rule_segmentation_still_uses_blank_lines(self):
        # Blank lines are message boundaries first; tidy runs per chunk after.
        chunks = segment_reply("第一段\n\n第二段", max_segments=3, max_length=0)
        self.assertEqual(chunks, ["第一段", "第二段"])
        self.assertEqual([tidy_message_text(c) for c in chunks],
                         ["第一段", "第二段"])


if __name__ == "__main__":
    unittest.main()
