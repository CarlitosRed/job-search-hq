"""Regression tests for credential-folder permissions and repair."""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import csv
import importlib.util
from io import StringIO
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch


spec = importlib.util.spec_from_file_location(
    'agent_search_fixtures', Path(__file__).with_name('test_agent_search.py'))
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)

OPEN_ERROR = ('The search agent could not open its credential folder. '
              'Open Settings once so the site can repair it.')
REPAIR_ERROR = ('The search agent could not access its local credential store. '
                'Open Settings once so the site can repair the folder.')
READ_ERROR = 'The search agent could not read its local credential store.'
WINDOWS_ONLY = 'Windows NTFS ACLs and the Python 3.12.4+ mkdir behavior are required'


def icacls(path, *args):
    return subprocess.run(
        [str(Path(os.environ['SystemRoot']) / 'System32' / 'icacls.exe'), str(path), *args],
        check=True, capture_output=True, timeout=30).stdout


def owner_sid():
    """The account running these tests, which is the account running the site."""
    line = subprocess.run(['whoami', '/user', '/fo', 'csv', '/nh'], check=True,
                          capture_output=True, text=True, timeout=30).stdout
    return next(csv.reader([line.strip()]))[1]


def full_sid(sid):
    """Turn an SDDL alias such as LA (built-in Administrator on CI) into its full SID."""
    import ctypes
    from ctypes import wintypes
    security = ctypes.WinDLL('advapi32', use_last_error=True)
    to_sid, to_string = security.ConvertStringSidToSidW, security.ConvertSidToStringSidW
    to_sid.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p))
    to_string.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    free = ctypes.WinDLL('kernel32').LocalFree
    free.argtypes, free.restype = (ctypes.c_void_p,), ctypes.c_void_p
    binary, text = ctypes.c_void_p(), ctypes.c_void_p()
    if not to_sid(sid, ctypes.byref(binary)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not to_string(binary, ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.wstring_at(text.value)
        finally:
            free(text)
    finally:
        free(binary)


def acl(path):
    """Return (protected, set of (sid, rights, flags)) from the path's DACL as SDDL."""
    with TemporaryDirectory() as scratch:
        saved = Path(scratch) / 'acl.txt'
        icacls(path, '/save', str(saved))
        sddl = saved.read_text(encoding='utf-16-le').splitlines()[1]
    dacl = re.match(r'D:([A-Z]*)((?:\([^)]*\))*)', sddl)
    aces = {(full_sid(ace.split(';')[5]),) + tuple(ace.split(';')[i] for i in (2, 1))
            + (ace.split(';')[0],)
            for ace in re.findall(r'\(([^)]*)\)', dacl.group(2))}
    return 'P' in dacl.group(1), aces


# CHQ-3: only these three may open the credential folder, never the repo's other accounts.
SYSTEM, ADMINISTRATORS = 'S-1-5-18', 'S-1-5-32-544'


class FolderPermissions(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.auth = fixtures.shadow.engines.load('agent_search').auth
        self.store = self.auth.Store(self.root, 'fixture-owner')
        if os.name == 'nt':
            # Like the real repo folder: another account (here BUILTIN\Users) may modify it.
            icacls(self.root, '/grant', '*S-1-5-32-545:(OI)(CI)M')

    def assert_locked(self):
        """The folder has its own list: owner, SYSTEM, Administrators, nothing inherited."""
        allowed = {owner_sid(), SYSTEM, ADMINISTRATORS}
        protected, aces = acl(self.store.directory)
        self.assertTrue(protected, 'the folder must not inherit the repo folder permissions')
        self.assertEqual({sid for sid, *_ in aces}, allowed)
        for sid, rights, flags, kind in aces:
            self.assertEqual(kind, 'A', sid)
            self.assertEqual(rights, 'FA', sid)
            self.assertNotIn('ID', flags, sid)
            self.assertIn('OI', flags, sid)
            self.assertIn('CI', flags, sid)
        for path in self.store.directory.iterdir():
            _, aces = acl(path)
            self.assertEqual({sid for sid, *_ in aces}, allowed, path.name)

    def create_legacy_store(self):
        self.store.directory.parent.mkdir()
        os.mkdir(self.store.directory, 0o700)
        self.assertNotIn(b'(I)', icacls(self.store.directory))
        self.auth.write_private(self.store.path, {'key': fixtures.KEY})
        icacls(self.store.path, '/inheritance:d')
        self.assertNotIn(b'(I)', icacls(self.store.path))

    @unittest.skipUnless(os.name == 'nt', WINDOWS_ONLY)
    def test_fresh_store_grants_only_owner_system_and_administrators(self):
        self.store.set_key(fixtures.KEY)
        self.store.host_id()
        files = set(self.store.directory.iterdir())
        self.assertEqual(files, {self.store.path, self.store.path.with_suffix('.lock'),
                                 self.store.directory / '.install.json',
                                 self.store.directory / '.install.lock'})
        self.assert_locked()
        # No 0o700 lockout: the site still reads its key.
        self.assertTrue(self.store.read()['key'] == fixtures.KEY)

    @unittest.skipUnless(os.name == 'nt', WINDOWS_ONLY)
    def test_open_locks_an_inheriting_store_and_leaves_the_key_intact(self):
        # The state PR #80 left behind: the folder and its files inherit the repo's accounts.
        self.store.directory.mkdir(parents=True)
        self.auth.write_private(self.store.path, {'key': fixtures.KEY})
        self.assertFalse(acl(self.store.directory)[0])
        self.assertTrue(self.store.read()['key'] == fixtures.KEY)
        self.assertTrue(self.store.credential('api_key')[0] == fixtures.KEY)
        self.assert_locked()

    @unittest.skipUnless(os.name == 'nt', WINDOWS_ONLY)
    def test_open_repairs_legacy_acl_and_leaves_the_key_intact(self):
        self.create_legacy_store()
        self.assertTrue(self.store.read()['key'] == fixtures.KEY)
        self.assertTrue(self.store.credential('api_key')[0] == fixtures.KEY)
        self.assert_locked()

    @unittest.skipUnless(os.name == 'nt', WINDOWS_ONLY)
    def test_locked_store_is_not_rewritten_on_every_open(self):
        self.store.set_key(fixtures.KEY)
        with patch.object(subprocess, 'run') as run:
            self.store.read()
            self.store.credential('api_key')
        run.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', WINDOWS_ONLY)
    def test_failed_reset_sanitizes_command_output(self):
        self.create_legacy_store()
        output = StringIO()
        with (patch.object(subprocess, 'run', return_value=Mock(
                returncode=1, stdout=fixtures.KEY.encode(), stderr=fixtures.KEY.encode())),
              redirect_stdout(output), redirect_stderr(output)):
            with self.assertRaises(self.auth.Stop) as error:
                self.store.read()
        self.assertNotIn(fixtures.KEY, output.getvalue() + str(error.exception))
        self.assertEqual(str(error.exception), REPAIR_ERROR)

    @unittest.skipUnless(os.name == 'nt', WINDOWS_ONLY)
    def test_server_startup_repairs_existing_store_before_starting_app(self):
        self.create_legacy_store()
        server = fixtures.load('server')
        state = Path(self.enterContext(TemporaryDirectory()))
        (state / 'password.json').touch()

        def launch(*_args):
            self.assert_locked()
            return Mock()

        with (patch.object(server, 'ROOT', self.root), patch.object(server, 'HERE', state),
              patch.object(server, 'load_tracker', return_value=Mock(workbook_lock=lambda _: nullcontext())),
              patch.object(server, 'App', side_effect=launch) as app,
              patch.object(server, 'BoundedHTTPServer'),
              patch.object(sys, 'argv', ['server.py', '--state', str(state)]),
              redirect_stdout(StringIO())):
            (state / 'pc-index.html').touch()
            server.main()
        app.assert_called_once()

    @unittest.skipUnless(os.name == 'posix', 'POSIX file modes are required')
    def test_posix_store_and_its_files_are_private(self):
        self.addCleanup(os.umask, os.umask(0o022))
        self.store.set_key(fixtures.KEY)
        self.store.host_id()
        self.assertEqual(stat.S_IMODE(self.store.directory.stat().st_mode), 0o700)
        for path in self.store.directory.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, path.name)


class PermissionStop(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.AgentSearch()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture = fixture

    def test_denied_open_has_a_safe_engine_reason(self):
        output = StringIO()
        read_text = Path.read_text

        def deny_credential(path, *args, **kwargs):
            if path == self.fixture.store.path:
                raise PermissionError(fixtures.KEY)
            return read_text(path, *args, **kwargs)

        with (patch.object(Path, 'read_text', deny_credential),
              redirect_stdout(output), redirect_stderr(output)):
            result = self.fixture.search()
        public = repr(result) + output.getvalue()
        for secret in (fixtures.KEY, *[fixtures.tokens()[field]
                                       for field in self.fixture.auth.TOKEN_FIELDS[:3]]):
            self.assertNotIn(secret, public)
        self.assertEqual(result[-1], OPEN_ERROR)
        self.fixture.http.assert_not_called()

    def test_damaged_json_keeps_the_read_error(self):
        self.fixture.store.path.write_text(fixtures.KEY, encoding='utf-8')
        self.assertEqual(self.fixture.search()[-1], READ_ERROR)
        self.fixture.http.assert_not_called()


if __name__ == '__main__':
    unittest.main()
