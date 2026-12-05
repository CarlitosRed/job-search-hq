"""Offline coverage: large public job-board answers are read, other hosts keep the small limit."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shadow = load('ai_shadow')
engines = shadow.engines
boards = engines.search.boards


class BoardReadSize(unittest.TestCase):
    def call(self, url):
        seen = {}

        def fake(request, deadline, max_bytes, **kwargs):
            seen['max_bytes'] = max_bytes
            seen['seconds'] = deadline - engines.time.monotonic()
            return b'{"jobs": []}'

        with patch.object(boards, 'fetch_bounded', fake):
            self.assertEqual(engines.api_request('GET', url), {'jobs': []})
        return seen

    def test_large_ats_boards_use_the_board_limit_and_a_longer_wait(self):
        for url in ('https://boards-api.greenhouse.io/v1/boards/example/jobs?content=true',
                    'https://api.ashbyhq.com/posting-api/job-board/example',
                    'https://api.lever.co/v0/postings/example?mode=json'):
            with self.subTest(url=url):
                seen = self.call(url)
                self.assertEqual(seen['max_bytes'], boards.MAX_BOARD_BYTES)
                self.assertGreater(boards.MAX_BOARD_BYTES, 15_000_000)
                self.assertGreaterEqual(seen['seconds'], 29)

    def test_other_hosts_keep_the_small_limit(self):
        for url in ('https://example.com/api/jobs', 'https://boards-api.greenhouse.io.example.com/jobs'):
            with self.subTest(url=url):
                seen = self.call(url)
                self.assertEqual(seen['max_bytes'], 8_000_000)
                self.assertLess(seen['seconds'], 11)


if __name__ == '__main__':
    unittest.main()
