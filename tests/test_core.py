import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ai_auto_operator"))

from ai_operator.models import PageObservation
from ai_operator.state import StateStore


class StateStoreTests(unittest.TestCase):
    def test_save_and_load_are_mission_scoped(self):
        with tempfile.TemporaryDirectory() as folder:
            store = StateStore(Path(folder) / "state.json")
            store.save("mission-a", phase="sending", turn=4)
            self.assertEqual(store.load("mission-a")["phase"], "sending")
            self.assertIsNone(store.load("mission-b"))

    def test_new_mission_does_not_inherit_previous_run_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            store = StateStore(Path(folder) / "state.json")
            store.save("mission-a", phase="sending", pending_prompt="old prompt", turn=9)
            store.save("mission-b", phase="ready", turn=0)
            data = store.load("mission-b")
            self.assertEqual(data["turn"], 0)
            self.assertNotIn("pending_prompt", data)

    def test_save_replaces_complete_json_atomically(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            store = StateStore(path)
            store.save("hash", phase="ready", pending_prompt="ادامه بده")
            data = store.load("hash")
            self.assertEqual(data["pending_prompt"], "ادامه بده")
            self.assertEqual(data["schema_version"], StateStore.SCHEMA_VERSION)
            self.assertFalse(list(Path(folder).glob("*.tmp")))

    def test_corrupt_state_is_quarantined(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            path.write_text("{broken", encoding="utf-8")
            self.assertIsNone(StateStore(path).load())
            self.assertTrue(path.with_suffix(".json.corrupt").exists())


class PageObservationTests(unittest.TestCase):
    def make_observation(self, **updates):
        values = dict(
            url="https://chatgpt.com/c/example",
            composer_visible=True,
            composer_enabled=True,
            generating=False,
            assistant_count=2,
            assistant_text="پاسخ",
            latest_user_text="ادامه بده",
            user_count=2,
        )
        values.update(updates)
        return PageObservation(**values)

    def test_ready_requires_all_conditions(self):
        self.assertTrue(self.make_observation().ready_for_input)
        self.assertFalse(self.make_observation(generating=True).ready_for_input)
        self.assertFalse(self.make_observation(composer_enabled=False).ready_for_input)
        self.assertFalse(self.make_observation(context_full=True).ready_for_input)
        self.assertFalse(self.make_observation(blocker="rate_limit").ready_for_input)


if __name__ == "__main__":
    unittest.main()
