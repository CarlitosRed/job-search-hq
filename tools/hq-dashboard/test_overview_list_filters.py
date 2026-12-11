"""CHQ-67 and CHQ-64 browser checks (fictional data only).

CHQ-67: the page opens on Overview; the daily-search and stale-board notices are small pills on the Overview
only; the Board hides the Skipped column behind a remembered switch.
CHQ-64: the List has one toolbar (views, filter dropdowns with counts, result count, sort, Clear all),
removable chips, compact rows with an inline stage control, and one Filters sheet on a phone.
"""
import importlib.util
import re
import sys
import unittest
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import openpyxl

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
spec = importlib.util.spec_from_file_location('test_pc_server_base', HERE / 'test_pc_server.py')
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
hq = base.hq

TODAY = date.today()
# (company, role, where, status, posted days ago, source, open check, (fit, score) or None)
JOBS = [
    ('Alpha Remote Co', 'Agent Engineer', 'Remote, any country', 'Tracked', 2, 'Example board', 'OPEN (fictional)', ('Apply now', 4.5)),
    ('Beta Hybrid Co', 'Data Analyst', 'Example City (hybrid)', 'Review', 5, 'Example board', 'OPEN (fictional)', ('Only with a reason', 3.8)),
    ('Gamma Onsite Co', 'Support Engineer', 'On-site, Example Town', 'Apply', 10, '', None, None),
    ('Delta Closed Co', 'Workflow Analyst', 'Remote, Americas', 'Review', 4, 'Example board', 'CLOSED (fictional)', None),
    ('Epsilon Applied Co', 'Automation Engineer', 'Remote, Europe', 'Applied', 12, 'Other board', 'OPEN (fictional)', ('Worth applying', 4.2)),
    ('Zeta Interview Co', 'AI Engineer', 'Remote, any country', 'Interview', 20, 'Example board', 'OPEN (fictional)', None),
    ('Eta Skipped Co', 'Prompt Engineer', 'Remote, any country', 'Skipped', 3, 'Example board', 'OPEN (fictional)', ('Skip', 2.4)),
    ('Theta Rejected Co', 'Python Developer', 'Remote, any country', 'Rejected', 8, 'Example board', None, None),
]
TODO = ['Alpha Remote Co', 'Beta Hybrid Co', 'Gamma Onsite Co']  # Delta is a closed posting: not To do.
PROGRESS = ['Epsilon Applied Co', 'Zeta Interview Co']
STALE = [{'board': f'Example <i>Board</i> {n}', 'since': '2026-01-01', 'reason': 'Incomplete <b>results</b>'}
         for n in range(1, 30)]
PAUSED = {'state': 'paused', 'tone': 'a', 'message': 'Daily search is paused. Last search on Jan 5 at 06:05.'}


class OverviewListFilters(base.IntegrationSQLite):
    """Runs on the SQLite store, the production path."""

    def setUp(self):
        super().setUp()
        store_spec = importlib.util.spec_from_file_location('tracker_store_chq64', HERE.parent / 'tracker' / 'store.py')
        store = importlib.util.module_from_spec(store_spec)
        store_spec.loader.exec_module(store)
        store.db_path(self.book).unlink()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Fictional jobs'
        ws.append(['#', 'Company', 'Role', 'Where', 'Posted', 'My status', 'Date applied', 'Source', 'Notes', 'Link',
                   'Open check 2026-01-05'])
        for n, (company, role, where, status, age, source, check, _) in enumerate(JOBS, 1):
            applied = (TODAY - timedelta(days=max(age - 1, 0))).isoformat() if status in ('Applied', 'Interview', 'Rejected') else ''
            ws.append([n, company, role, where, (TODAY - timedelta(days=age)).isoformat(), status, applied, source,
                       'Example only', f'https://example.com/{n}', check])
        wb.save(self.book)
        wb.close()
        self.assertTrue(store.migrate(self.book, apply=True)['ok'])
        with closing(store.Store(store.db_path(self.book))) as storage, storage.db:
            for company, *_, judged in JOBS:
                if judged:
                    storage.db.execute('INSERT INTO judgements(job_id, current, fit, score) SELECT id, 1, ?, ? FROM jobs WHERE company=?',
                                       (judged[0], judged[1], company))
            storage.db.execute("UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='revision'")
        self.notices = {'daily_run': None, 'stale_boards': []}
        app_data = self.app.data
        self.enterContext(mock.patch.object(self.app, 'data', side_effect=lambda: dict(app_data(), **self.notices)))
        self.login()
        self.serve_tls()

    # ---------- helpers ----------
    def playwright(self):
        from playwright.sync_api import sync_playwright
        p = sync_playwright().start()
        self.addCleanup(p.stop)
        return p

    def open_page(self, p, viewport=None, device=None):
        from playwright.sync_api import expect
        browser = p.webkit.launch()

        def close():
            try:
                browser.close()
            except Exception:
                pass  # Playwright may already be stopping.
        self.addCleanup(close)
        options = dict(p.devices[device]) if device else {'viewport': viewport or {'width': 1440, 'height': 900}}
        context = browser.new_context(**options, ignore_https_errors=True)
        page = context.new_page()
        errors = []
        # WebKit reports a poll cancelled by page.reload() as 'access control checks'; that is not a page bug.
        page.on('pageerror', lambda e: None if 'due to access control checks' in str(e) else errors.append(str(e)))
        self.browser_login(page)
        expect(page.locator('#sync')).to_contain_text(f'{len(JOBS)} jobs', timeout=10000)
        self.addCleanup(lambda: self.assertEqual(errors, [], 'page errors'))
        return page

    def rows(self, page):
        return page.locator('.listcol .lcard')

    def expect_rows(self, page, companies):
        from playwright.sync_api import expect
        expect(self.rows(page)).to_have_count(len(companies))
        for company in companies:
            expect(self.rows(page).filter(has_text=company)).to_have_count(1)

    def toolbar(self, page):
        return page.get_by_role('toolbar', name='List filters')

    def facet(self, page, name):
        return self.toolbar(page).locator(f'.fdd[data-facet="{name}"]')

    def panel(self, page, name):
        return page.get_by_role('dialog', name=f'{name} filter')

    # ---------- CHQ-67 ----------
    def test_chq67_opens_on_overview_even_after_list_was_last(self):
        from playwright.sync_api import expect
        if True:
            p = self.playwright()
            page = self.open_page(p)
            expect(page.locator('.seg [data-v="overview"]')).to_have_attribute('aria-selected', 'true')
            self.assertEqual(page.evaluate('document.documentElement.dataset.view'), 'overview')
            page.click('.seg [data-v="list"]')
            expect(self.rows(page)).to_have_count(len(TODO))
            page.reload()
            expect(page.locator('#sync')).to_contain_text(f'{len(JOBS)} jobs', timeout=10000)
            expect(page.locator('.seg [data-v="overview"]')).to_have_attribute('aria-selected', 'true')
            expect(page.locator('.seg [data-v="list"]')).to_have_attribute('aria-selected', 'false')

    def test_chq67_notices_are_small_pills_on_the_overview_only(self):
        from playwright.sync_api import sync_playwright, expect
        self.notices = {'daily_run': PAUSED, 'stale_boards': STALE}
        with sync_playwright() as p:
            page = self.open_page(p)
            main = page.locator('#main')
            pills = main.get_by_role('group', name='Search status')
            expect(pills).to_be_visible()
            expect(main.locator('.banner[role="status"]')).to_have_count(0)
            expect(main.locator('details.stale-boards')).to_have_count(0)
            expect(pills.locator('.sys-pill')).to_have_text(['Daily search is paused', '29 boards partly read'])
            expect(pills.locator('.sys-pill').first).to_have_class(re.compile(r'\ba\b'))
            for n in range(2):
                self.assertLessEqual(pills.locator('.sys-pill').nth(n).bounding_box()['height'], 32)
            # Under the greeting, above the weekly target tile.
            order = page.evaluate("""() => {
                const h = document.querySelector('.ov-header'), s = document.querySelector('.sys-pills'),
                      w = document.querySelector('#weekly-target');
                return [!!(h.compareDocumentPosition(s) & Node.DOCUMENT_POSITION_FOLLOWING),
                        !w || !!(s.compareDocumentPosition(w) & Node.DOCUMENT_POSITION_FOLLOWING)];
            }""")
            self.assertEqual(order, [True, True])

            boards = pills.get_by_role('button', name='29 boards partly read')
            expect(boards).to_have_attribute('aria-expanded', 'false')
            boards.click()
            expect(boards).to_have_attribute('aria-expanded', 'true')
            pop = page.get_by_role('dialog', name='29 job boards not fully read')
            expect(pop).to_be_visible()
            expect(pop.locator('li')).to_have_count(5)
            expect(pop.locator('li').first).to_have_text(
                'Example <i>Board</i> 1: not fully read since Jan 1 (Incomplete <b>results</b>)')
            expect(pop.locator('li i, li b')).to_have_count(0)
            pop.get_by_role('button', name='Show all 29').click()
            expect(pop.locator('li')).to_have_count(29)
            page.keyboard.press('Escape')
            expect(pop).to_be_hidden()
            expect(boards).to_be_focused()
            expect(boards).to_have_attribute('aria-expanded', 'false')

            search = pills.get_by_role('button', name='Daily search is paused')
            search.click()
            expect(page.get_by_role('dialog', name='Daily search')).to_contain_text(PAUSED['message'])
            page.mouse.click(1430, 890)  # A click outside closes it.
            expect(page.get_by_role('dialog', name='Daily search')).to_be_hidden()

            for view in ('list', 'board'):
                page.click(f'.seg [data-v="{view}"]')
                expect(main.locator('.sys-pills')).to_have_count(0)
                expect(main.locator('.banner[role="status"]')).to_have_count(0)
                expect(main.locator('.stale-boards')).to_have_count(0)

            # One board: singular label. No notices: no pill group at all.
            self.notices = {'daily_run': None, 'stale_boards': STALE[:1]}
            page.reload()
            expect(page.locator('#sync')).to_contain_text(f'{len(JOBS)} jobs', timeout=10000)
            expect(page.locator('.sys-pill')).to_have_text(['1 board partly read'])
            self.notices = {'daily_run': None, 'stale_boards': []}
            page.reload()
            expect(page.locator('#sync')).to_contain_text(f'{len(JOBS)} jobs', timeout=10000)
            expect(page.locator('.sys-pills')).to_have_count(0)

    def test_chq67_board_hides_skipped_behind_a_remembered_switch(self):
        from playwright.sync_api import expect
        if True:
            p = self.playwright()
            page = self.open_page(p)
            page.click('.seg [data-v="board"]')
            expect(page.locator('.jobviews, [data-jv]')).to_have_count(0)
            expect(page.locator('.col[data-stage="skipped"]')).to_have_count(0)
            for stage in ('tracked', 'review', 'apply', 'applied', 'interview', 'offer', 'rejected'):
                expect(page.locator(f'.col[data-stage="{stage}"]')).to_have_count(1)
            expect(page.locator('.bcard')).to_have_count(len(JOBS) - 1)
            switch = page.get_by_role('checkbox', name='Show Skipped (1)')
            expect(switch).not_to_be_checked()
            switch.check()
            expect(page.locator('.col[data-stage="skipped"] .bcard', has_text='Eta Skipped Co')).to_have_count(1)
            page.reload()
            expect(page.locator('#sync')).to_contain_text(f'{len(JOBS)} jobs', timeout=10000)
            page.click('.seg [data-v="board"]')
            expect(page.get_by_role('checkbox', name='Show Skipped (1)')).to_be_checked()
            expect(page.locator('.col[data-stage="skipped"]')).to_have_count(1)
            page.get_by_role('checkbox', name='Show Skipped (1)').uncheck()
            expect(page.locator('.col[data-stage="skipped"]')).to_have_count(0)

    # ---------- CHQ-64 ----------
    def test_chq64_one_toolbar_replaces_the_three_filter_places(self):
        from playwright.sync_api import expect
        if True:
            p = self.playwright()
            page = self.open_page(p)
            page.click('.seg [data-v="list"]')
            bar = self.toolbar(page)
            expect(bar).to_be_visible()
            for gone in ('.jobviews', '#fbtn', '#group', '[data-jv="skipped"]', '[data-jv="closed"]'):
                expect(page.locator(gone)).to_have_count(0)
            expect(bar.locator('[data-jv]')).to_have_count(3)
            for key, label, count in (('todo', 'To do', 3), ('progress', 'In progress', 2), ('all', 'All', 8)):
                button = bar.locator(f'[data-jv="{key}"]')
                expect(button).to_contain_text(label)
                expect(button.locator('.n')).to_have_text(str(count))
            expect(bar.locator('[data-jv="todo"]')).to_have_attribute('aria-pressed', 'true')
            for name, label in (('posted', 'Posted'), ('place', 'Place'), ('posting', 'Posting'), ('fit', 'Fit'), ('more', 'More')):
                expect(self.facet(page, name)).to_contain_text(label)
                expect(self.facet(page, name)).to_have_attribute('aria-expanded', 'false')
            expect(bar.locator('#sort')).to_be_visible()
            expect(bar.locator('.fcount')).to_have_text('3 jobs')
            expect(bar.get_by_role('button', name='Clear all')).to_be_visible()

            # Compact rows: Role / Company, Location, Stage, Fit.
            expect(page.locator('.listcol .lrow-h')).to_have_text(re.compile(r'Role / Company\s*Location\s*Stage\s*Fit'))
            self.expect_rows(page, TODO)
            alpha = self.rows(page).filter(has_text='Alpha Remote Co')
            expect(alpha.locator('.ro')).to_have_text('Agent Engineer')
            expect(alpha.locator('.co')).to_have_text('Alpha Remote Co')
            expect(alpha.locator('.loc')).to_have_text('Remote, any country')
            expect(alpha.locator('select.row-stage')).to_have_value('Tracked')
            expect(alpha.locator('.fit-chip')).to_have_text('4.5')
            expect(alpha.locator('.fit-chip')).to_have_attribute('aria-label', '4.5 · Apply now')
            gamma = self.rows(page).filter(has_text='Gamma Onsite Co')
            expect(gamma.locator('.fit-chip')).to_have_attribute('aria-label', 'Not scored yet')
            self.rows(page).filter(has_text='Beta Hybrid Co').locator('.ro').click()
            expect(page.locator('.detail-wrap')).to_contain_text('Beta Hybrid Co')

            bar.locator('[data-jv="progress"]').click()
            self.expect_rows(page, PROGRESS)
            expect(bar.locator('.fcount')).to_have_text('2 jobs')
            bar.locator('[data-jv="all"]').click()
            expect(self.rows(page)).to_have_count(len(JOBS))

            # A view saved by the old five-view page falls back to To do.
            page.evaluate("""() => { const k = Object.keys(localStorage).find(k => k.endsWith('state'));
                const s = JSON.parse(localStorage.getItem(k)); s.jobView = 'skipped'; localStorage.setItem(k, JSON.stringify(s)); }""")
            page.reload()
            expect(page.locator('#sync')).to_contain_text(f'{len(JOBS)} jobs', timeout=10000)
            page.click('.seg [data-v="list"]')
            expect(self.toolbar(page).locator('[data-jv="todo"]')).to_have_attribute('aria-pressed', 'true')

    def test_chq64_filter_dropdowns_have_counts_chips_and_clear_all(self):
        from playwright.sync_api import expect
        if True:
            p = self.playwright()
            page = self.open_page(p)
            page.click('.seg [data-v="list"]')
            bar = self.toolbar(page)

            # Posted: one choice; counts show how many jobs each choice would give in this view.
            self.facet(page, 'posted').click()
            expect(self.facet(page, 'posted')).to_have_attribute('aria-expanded', 'true')
            posted = self.panel(page, 'Posted')
            expect(posted).to_be_visible()
            for label, count in (('Last 3 days', 1), ('1 week', 2), ('2 weeks', 3)):
                expect(posted.locator('label', has_text=label).locator('.n')).to_have_text(str(count))
            posted.get_by_label('1 week').check()
            self.expect_rows(page, ['Alpha Remote Co', 'Beta Hybrid Co'])
            expect(posted.get_by_role('button', name='Show 2 jobs')).to_be_visible()
            page.keyboard.press('Escape')
            expect(posted).to_be_hidden()
            expect(self.facet(page, 'posted')).to_be_focused()
            expect(self.facet(page, 'posted')).to_contain_text('Posted: 1 week')
            expect(self.facet(page, 'posted')).to_have_class(re.compile(r'\bon\b'))
            expect(bar.locator('.fcount')).to_have_text('2 jobs')
            expect(page.locator('.fchips .fchip')).to_have_text([re.compile('Posted: 1 week')])

            # Fit: today's score action names, with counts; only one panel open at a time.
            self.facet(page, 'fit').click()
            fit = self.panel(page, 'Fit')
            expect(fit.locator('label', has_text='Apply now').locator('.n')).to_have_text('1')
            expect(fit.locator('label', has_text='Not scored yet').locator('.n')).to_have_text('0')
            self.facet(page, 'place').click()
            expect(fit).to_be_hidden()
            expect(self.panel(page, 'Place')).to_be_visible()
            self.facet(page, 'fit').click()
            self.panel(page, 'Fit').get_by_label('Apply now').check()
            self.expect_rows(page, ['Alpha Remote Co'])
            self.panel(page, 'Fit').get_by_role('button', name='Show 1 job').click()
            expect(self.panel(page, 'Fit')).to_be_hidden()
            expect(page.locator('.fchips .fchip')).to_have_count(2)

            # Removing a chip removes only that filter.
            page.locator('.fchips .fchip', has_text='Posted').click()
            expect(page.locator('.fchips .fchip')).to_have_count(1)
            self.expect_rows(page, ['Alpha Remote Co'])
            bar.get_by_role('button', name='Clear all').click()
            expect(page.locator('.fchips .fchip')).to_have_count(0)
            self.expect_rows(page, TODO)
            expect(bar.locator('[data-jv="todo"]')).to_have_attribute('aria-pressed', 'true')

            # Posting keeps open / closed / not checked, apart from the stage.
            self.facet(page, 'posting').click()
            expect(self.panel(page, 'Posting').get_by_label('Open')).to_be_visible()
            page.keyboard.press('Escape')

            # More: work mode from the location text, company search, source, attention; Stage only under All.
            self.facet(page, 'more').click()
            more = self.panel(page, 'More')
            for heading in ('Work mode', 'Company', 'Source'):
                expect(more.get_by_role('heading', name=heading, exact=True)).to_be_visible()
            expect(more.get_by_role('heading', name='Stage', exact=True)).to_have_count(0)
            for mode, count in (('Remote', 1), ('Hybrid', 1), ('On-site', 1)):
                expect(more.locator('label:has([data-f="modes"])', has_text=mode).locator('.n')).to_have_text(str(count))
            expect(more.get_by_label('Needs attention')).to_be_visible()
            more.get_by_role('searchbox', name='Search companies').fill('gam')
            expect(more.locator('[data-f="companies"]')).to_have_count(1)
            more.get_by_role('searchbox', name='Search companies').fill('')
            expect(more.locator('label:has([data-f="sources"])', has_text='No source listed').locator('.n')).to_have_text('1')
            more.get_by_label('Hybrid', exact=True).check()
            self.expect_rows(page, ['Beta Hybrid Co'])
            expect(page.locator('.fchips .fchip')).to_have_text([re.compile('Work mode: Hybrid')])
            page.keyboard.press('Escape')
            bar.get_by_role('button', name='Clear all').click()

            bar.locator('[data-jv="all"]').click()
            self.facet(page, 'more').click()
            more = self.panel(page, 'More')
            expect(more.get_by_role('heading', name='Stage', exact=True)).to_be_visible()
            expect(more.locator('[data-f="stages"]')).to_have_count(8)
            more.get_by_label('Skipped', exact=True).check()
            self.expect_rows(page, ['Eta Skipped Co'])
            page.mouse.click(1430, 890)  # A click outside closes the panel.
            expect(more).to_be_hidden()

            # Filters persist across a reload.
            page.reload()
            expect(page.locator('#sync')).to_contain_text(f'{len(JOBS)} jobs', timeout=10000)
            page.click('.seg [data-v="list"]')
            self.expect_rows(page, ['Eta Skipped Co'])

    def test_chq64_inline_stage_change_confirms_and_undoes(self):
        from playwright.sync_api import expect
        if True:
            p = self.playwright()
            page = self.open_page(p)
            page.click('.seg [data-v="list"]')
            beta = self.rows(page).filter(has_text='Beta Hybrid Co')
            beta.locator('select.row-stage').select_option('Applied')
            toast = page.locator('#toast.on')
            expect(toast).to_contain_text('Moved to In progress')
            expect(toast).to_contain_text('Beta Hybrid Co')
            self.expect_rows(page, ['Alpha Remote Co', 'Gamma Onsite Co'])
            self.toolbar(page).locator('[data-jv="progress"]').click()
            self.expect_rows(page, ['Beta Hybrid Co', *PROGRESS])
            # Same date rule as the detail pane: Applied fills today's date.
            self.rows(page).filter(has_text='Beta Hybrid Co').locator('.ro').click()
            expect(page.locator('.detail-wrap input[type="date"]').first).to_have_value(TODAY.isoformat())
            page.reload()
            expect(page.locator('#sync')).to_contain_text(f'{len(JOBS)} jobs', timeout=10000)
            page.click('.seg [data-v="list"]')
            self.toolbar(page).locator('[data-jv="progress"]').click()
            self.expect_rows(page, ['Beta Hybrid Co', *PROGRESS])

            # Undo puts it back where it was.
            self.toolbar(page).locator('[data-jv="todo"]').click()
            alpha = self.rows(page).filter(has_text='Alpha Remote Co')
            alpha.locator('select.row-stage').select_option('Review')
            expect(page.locator('#toast.on')).to_contain_text('Moved to Review')
            expect(alpha.locator('select.row-stage')).to_have_value('Review')
            page.locator('#toast.on').get_by_role('button', name='Undo').click()
            expect(self.rows(page).filter(has_text='Alpha Remote Co').locator('select.row-stage')).to_have_value('Tracked')
            page.reload()
            expect(page.locator('#sync')).to_contain_text(f'{len(JOBS)} jobs', timeout=10000)
            page.click('.seg [data-v="list"]')
            expect(self.rows(page).filter(has_text='Alpha Remote Co').locator('select.row-stage')).to_have_value('Tracked')

    def test_chq64_phone_uses_one_filters_sheet(self):
        from playwright.sync_api import expect
        if True:
            p = self.playwright()
            page = self.open_page(p, device='iPhone 15')
            page.click('.seg [data-v="list"]')
            bar = self.toolbar(page)
            expect(bar.locator('[data-jv="todo"]')).to_be_visible()
            for name in ('posted', 'place', 'posting', 'fit', 'more'):
                expect(self.facet(page, name)).to_be_hidden()
            sheet_button = bar.get_by_role('button', name='Filters')
            expect(sheet_button).to_have_text('Filters')
            sheet_button.click()
            sheet = page.get_by_role('dialog', name='Filters')
            expect(sheet).to_be_visible()
            width = page.viewport_size['width']
            self.assertGreaterEqual(sheet.bounding_box()['width'], width - 2)
            for heading in ('Posted', 'Place', 'Posting', 'Fit', 'Work mode', 'Company', 'Source'):
                expect(sheet.get_by_role('heading', name=heading, exact=True)).to_be_visible()
            sheet.get_by_label('Last 3 days').check()
            sheet.get_by_role('button', name='Show 1 job').click()
            expect(sheet).to_be_hidden()
            self.expect_rows(page, ['Alpha Remote Co'])
            expect(bar.get_by_role('button', name='Filters (1)')).to_be_visible()
            overflow = page.evaluate('document.documentElement.scrollWidth - document.documentElement.clientWidth')
            self.assertLessEqual(overflow, 0)
            stage = self.rows(page).first.locator('select.row-stage')
            expect(stage).to_be_in_viewport()


def load_tests(loader, tests, pattern):
    # Run only the checks defined here, not the inherited server suite.
    names = sorted(n for n in vars(OverviewListFilters) if n.startswith('test_chq'))
    return unittest.TestSuite(OverviewListFilters(n) for n in names)


if __name__ == '__main__':
    unittest.main()
