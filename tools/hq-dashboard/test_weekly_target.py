"""CHQ-47: the weekly applications target setting. Fictional settings only."""
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('hq_settings_chq47', HERE / 'hq_settings.py')
hq_settings = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hq_settings)
APP = HERE.parents[1]


class WeeklyTargetSetting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='hq-chq47-')
        self.root = Path(self.tmp.name)
        shutil.copyfile(APP / 'settings.example.json', self.root / 'settings.example.json')

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, settings):
        (self.root / 'settings.json').write_text(json.dumps(settings), encoding='utf-8')

    def test_default_is_five(self):
        self.assertEqual(hq_settings.weekly_target(hq_settings.load(self.root)), 5)
        self.write({'tracker': {'archive_after_days': 30}})
        self.assertEqual(hq_settings.weekly_target(hq_settings.load(self.root)), 5)

    def test_a_saved_target_is_read(self):
        self.write({'tracker': {'weekly_applications_target': 8}})
        self.assertEqual(hq_settings.weekly_target(hq_settings.load(self.root)), 8)

    def test_bad_targets_are_refused(self):
        for bad in (0, 51, -1, '5', 5.5, True, None):
            self.write({'tracker': {'weekly_applications_target': bad}})
            with self.assertRaises(ValueError, msg=repr(bad)):
                hq_settings.load(self.root)

    def test_save_keeps_other_settings(self):
        self.write({'owner_name': 'Fictional Person', 'tracker': {'archive_after_days': 30}})
        hq_settings.save_weekly_target(self.root, 7)
        saved = json.loads((self.root / 'settings.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['tracker'], {'archive_after_days': 30, 'weekly_applications_target': 7})
        self.assertEqual(saved['owner_name'], 'Fictional Person')
        self.assertEqual(hq_settings.weekly_target(hq_settings.load(self.root)), 7)

    def test_save_without_a_settings_file(self):
        hq_settings.save_weekly_target(self.root, 3)
        self.assertEqual(hq_settings.weekly_target(hq_settings.load(self.root)), 3)

    def test_save_refuses_a_bad_target_and_writes_nothing(self):
        self.write({'tracker': {'weekly_applications_target': 6}})
        before = (self.root / 'settings.json').read_text(encoding='utf-8')
        for bad in (0, 51, '9', 2.5, True, None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                hq_settings.save_weekly_target(self.root, bad)
        self.assertEqual((self.root / 'settings.json').read_text(encoding='utf-8'), before)


class OverviewHook(unittest.TestCase):
    def test_overview_calls_the_component_once(self):
        page = (HERE.parent / 'tracker' / 'index.html').read_text(encoding='utf-8')
        self.assertEqual(page.count('weeklyTargetTile()'), 1)

    def test_pc_page_includes_the_component(self):
        port = (HERE / 'port_tracker.py').read_text(encoding='utf-8')
        self.assertIn('weekly-target.js', port)


if __name__ == '__main__':
    unittest.main()
