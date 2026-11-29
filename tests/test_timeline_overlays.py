"""Слои поверх монтажа, отмена/повтор и сохранение монтажа версии 2 (с чтением версии 1)."""
import json
import unittest

from ai_video_editor.core.overlay import MAX_LAYERS, Layer, OverlayTemplate
from ai_video_editor.core.timeline import SAVE_VERSION, Timeline, TimelineError, TimelineHistory, TimelineItem


def _item(start: float = 0.0, end: float = 5.0) -> TimelineItem:
    return TimelineItem(path="/media/a.mp4", kind="video", start=start, end=end, has_audio=True,
                        name="a", source_duration=60.0)


def _text(text: str = "Реклама", start: float = 1.0, end: float | None = 4.0) -> Layer:
    return Layer(kind="text", text=text, start=start, end=end)


class OverlayModelTests(unittest.TestCase):
    def test_add_replace_delete(self):
        t = Timeline([_item()])
        t.add_overlay(_text("A"))
        t.add_overlay(_text("B"), index=0)
        self.assertEqual([layer.text for layer in t.overlays], ["B", "A"])
        t.replace_overlay(1, _text("C"))
        self.assertEqual(t.overlays[1].text, "C")
        t.delete_overlay(0)
        self.assertEqual([layer.text for layer in t.overlays], ["C"])

    def test_invalid_layer_is_rejected_and_not_added(self):
        t = Timeline([_item()])
        with self.assertRaises(TimelineError):
            t.add_overlay(Layer(kind="text", text="  "))
        self.assertEqual(t.overlays, [])

    def test_layer_limit(self):
        t = Timeline([_item()])
        for n in range(MAX_LAYERS):
            t.add_overlay(_text(f"t{n}"))
        with self.assertRaises(TimelineError):
            t.add_overlay(_text("лишний"))

    def test_bad_indexes_raise(self):
        t = Timeline([_item()])
        with self.assertRaises(TimelineError):
            t.delete_overlay(0)
        with self.assertRaises(TimelineError):
            t.replace_overlay(0, _text())

    def test_export_overlay_combines_ad_under_timeline_layers(self):
        t = Timeline([_item()])
        t.add_overlay(_text("монтаж"))
        ad = OverlayTemplate(name="FunPay", layers=(_text("реклама", 0.0, None),))
        merged = t.export_overlay(ad)
        self.assertEqual([layer.text for layer in merged.layers], ["реклама", "монтаж"])
        self.assertEqual(merged.name, "FunPay")

    def test_export_overlay_none_when_nothing_to_draw(self):
        t = Timeline([_item()])
        self.assertIsNone(t.export_overlay(None))
        self.assertIsNone(t.export_overlay(OverlayTemplate(name="пусто")))

    def test_export_overlay_works_without_ad_template(self):
        t = Timeline([_item()])
        t.add_overlay(_text("только монтаж"))
        merged = t.export_overlay(None)
        self.assertEqual([layer.text for layer in merged.layers], ["только монтаж"])


class SaveFormatTests(unittest.TestCase):
    def test_round_trip_keeps_items_and_overlays(self):
        t = Timeline([_item(0, 5), _item(10, 12)])
        t.add_overlay(Layer(kind="text", text="Призыв", x=0.8, y=0.1, scale=0.2, start=2.0, end=None, name="метка"))
        loaded = Timeline.from_json(t.to_json())
        self.assertEqual(loaded.items, t.items)
        self.assertEqual(loaded.overlays, t.overlays)

    def test_saves_current_version(self):
        data = json.loads(Timeline([_item()]).to_json())
        self.assertEqual(data["version"], SAVE_VERSION)
        self.assertIn("overlays", data)

    def test_version_one_loads_without_overlays(self):
        legacy = json.dumps({"version": 1, "items": [{
            "path": "/media/a.mp4", "kind": "video", "start": 0.0, "end": 5.0, "has_audio": True,
            "name": "a", "source_duration": 60.0, "framing": "center"}]})
        loaded = Timeline.from_json(legacy)
        self.assertEqual(len(loaded.items), 1)
        self.assertEqual(loaded.overlays, [])

    def test_version_one_ignores_stray_overlays_key(self):
        legacy = json.dumps({"version": 1, "items": [], "overlays": [{"kind": "text", "text": "x"}]})
        self.assertEqual(Timeline.from_json(legacy).overlays, [])

    def test_newer_version_is_refused(self):
        with self.assertRaises(TimelineError):
            Timeline.from_json(json.dumps({"version": SAVE_VERSION + 1, "items": []}))

    def test_broken_json_is_reported_as_timeline_error(self):
        with self.assertRaises(TimelineError):
            Timeline.from_json("{не json")

    def test_broken_overlay_is_reported_not_silently_dropped(self):
        bad = json.dumps({"version": SAVE_VERSION, "items": [], "overlays": [{"kind": "text", "text": " "}]})
        with self.assertRaises(TimelineError):
            Timeline.from_json(bad)


class HistoryTests(unittest.TestCase):
    def test_undo_then_redo_restores_states(self):
        h = TimelineHistory()
        t = Timeline([_item(0, 5)])
        h.checkpoint(t)            # до правки
        t.items[0].end = 3.0
        restored = h.undo(t)
        self.assertEqual(restored.items[0].end, 5.0)
        again = h.redo(restored)
        self.assertEqual(again.items[0].end, 3.0)

    def test_new_edit_clears_redo(self):
        h = TimelineHistory()
        t = Timeline([_item()])
        h.checkpoint(t)
        t = h.undo(t)
        self.assertTrue(h.can_redo())
        h.checkpoint(t)
        self.assertFalse(h.can_redo())

    def test_undo_and_redo_cover_overlays(self):
        h = TimelineHistory()
        t = Timeline([_item()])
        h.checkpoint(t)
        t.add_overlay(_text("новый"))
        restored = h.undo(t)
        self.assertEqual(restored.overlays, [])
        self.assertEqual(h.redo(restored).overlays[0].text, "новый")

    def test_empty_history_returns_none(self):
        h = TimelineHistory()
        t = Timeline([_item()])
        self.assertIsNone(h.undo(t))
        self.assertIsNone(h.redo(t))
        self.assertFalse(h.can_undo())

    def test_limit_drops_oldest_steps(self):
        h = TimelineHistory(limit=2)
        t = Timeline([_item()])
        for n in range(4):
            h.checkpoint(t)
            t.items[0].end = 5.0 + n + 1
        steps = 0
        while h.undo(t) is not None:
            steps += 1
            t = h.undo(t) or t
            if steps > 5:
                break
        self.assertLessEqual(steps, 2)

    def test_undo_does_not_share_state_with_current(self):
        h = TimelineHistory()
        t = Timeline([_item()])
        h.checkpoint(t)
        restored = h.undo(t)
        restored.items[0].end = 99.0
        self.assertNotEqual(t.items[0].end, 99.0)


if __name__ == "__main__":
    unittest.main()
