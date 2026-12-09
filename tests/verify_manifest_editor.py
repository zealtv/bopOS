#!/usr/bin/env python3
"""Address-list editing, sibling drags, byte round trips and touch layout."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
sys.dont_write_bytecode = True
from dashboard_process import launch_dashboard
from manifest_editor_fixture import write_fixture
from verify_patches_tab import REPO, free_port, stop, wait_http
from verify_manifest_param_visibility import drag_before
from playwright.sync_api import expect, sync_playwright


def track_description_close(dialog):
    # Cancel/Escape leave the draft unchanged, so state alone cannot tell us
    # that their queued close event ran before the next dialog is opened.
    dialog.evaluate('''dialog => {
        dialog.dataset.closeObserved = 'false';
        dialog.addEventListener('close', () => {
            dialog.dataset.closeObserved = 'true';
        }, {once: true});
    }''')


def wait_description_closed(dialog, button, description):
    expect(dialog).to_have_attribute('data-close-observed', 'true')
    expect(dialog).not_to_be_visible()
    # Locators resolve the replacement button after Done re-renders its row.
    expect(button).to_be_visible()
    expect(button).to_be_focused()
    if description:
        expect(button).to_have_attribute('data-has-description', '')
        expect(button).to_have_attribute('data-tip', description)
    else:
        expect(button).not_to_have_attribute('data-has-description', '')
        expect(button).to_have_attribute('data-tip', 'Add a description')


def main():
    with tempfile.TemporaryDirectory(prefix='bopos-manifest-editor-') as temp:
        data, patches, assets, manifest = write_fixture(temp)
        # Existing descriptions must display and survive edits.
        content = json.loads(manifest.read_text())
        content['events'][0]['description'] = 'Play the selected file'
        content['events'][0]['fields'][0]['description'] = 'The file to play'
        content['events'][1].pop('dashboard')
        content.pop('io_modules')
        manifest.write_text(json.dumps(content, indent=2) + '\n')
        before = manifest.read_bytes()
        hp, lp, sp = free_port(socket.SOCK_STREAM), free_port(socket.SOCK_DGRAM), free_port(socket.SOCK_DGRAM)
        base = f'http://127.0.0.1:{hp}'
        with open(Path(temp) / 'server.log', 'w') as log:
            server = launch_dashboard([sys.executable, str(Path(REPO) / 'dashboard/server.py'),
                '--host', '127.0.0.1', '--port', str(hp), '--listen-port', str(lp), '--send-port', str(sp),
                '--osc-target', '127.0.0.1', '--data-dir', data, '--patches-dir', patches, '--assets-dir', assets,
                '--public-url', base, '--input-port', '0', '--stream-port', '0', '--sim-no-engine',
                '--sim-audio-backend', 'none'], cwd=REPO, stdout=log, stderr=subprocess.STDOUT)
            try:
                wait_http(base, server)
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    page = browser.new_page(viewport={'width':1440, 'height':1100})
                    errors = []
                    page.set_default_timeout(10000)
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.on('dialog', lambda dialog: dialog.accept())
                    page.goto(base + '#patches')
                    page.wait_for_selector('#ws-status.online', state='attached')
                    page.wait_for_selector('#initial-loading', state='hidden')
                    host = page.locator('#manifest-controls')
                    host.locator('.manifest-param').first.wait_for()
                    assert host.locator('.manifest-event').count() == 8
                    assert host.locator('input, select, textarea').count() == 0
                    assert host.locator('.manifest-c-desc, [data-edit-description]').count() == 0
                    described = host.locator('.manifest-event > .manifest-name[data-tip="Play the selected file"]')
                    described.hover()
                    page.wait_for_selector('[role="tooltip"]', state='visible')
                    assert page.locator('[role="tooltip"]').inner_text() == 'Play the selected file'
                    authoring = '#manifest-save, #manifest-add-event, #manifest-add-param, #manifest-add-io'
                    assert all(not c.is_visible() for c in page.locator(authoring).all())
                    fold = page.locator('[data-fold="manifest.controls"]')
                    assert fold.locator('.fold-summary').inner_text() == '9 parameters · 8 events'
                    assert host.locator('.manifest-path-label').all_text_contents() == [
                        'voice/', 'motion/', 'motion/axis/', 'texture/', 'point/', 'point/0/', 'point/1/']
                    # One heading per namespace, with a node's entries preceding sub-nodes.
                    voice = host.locator('.manifest-node[data-node-path="voice"] > .manifest-node-leaves')
                    assert voice.locator(':scope > .manifest-row').evaluate_all(
                        "rows => rows.map(r => r.classList.contains('manifest-event') ? 'e' : 'p')"
                    ) == ['e', 'e', 'p', 'p', 'p', 'p']
                    event = voice.locator('.manifest-event').first
                    event.locator('[data-fields-toggle]').click()
                    assert event.locator('.manifest-field').count() == 5
                    assert event.locator('.manifest-field > .manifest-name').first.get_attribute('data-tip') == 'The file to play'
                    assert event.locator('.manifest-field').nth(2).inner_text().find('soft') >= 0
                    fold.locator(':scope > summary .fold-title').click()
                    page.wait_for_function("localStorage.getItem('bopos-fold:manifest.controls') === '0'")
                    page.reload()
                    page.wait_for_selector('#manifest-controls .manifest-row', state='attached')
                    assert not fold.evaluate('e => e.open')
                    fold.locator(':scope > summary .fold-title').click()
                    page.click('#patch-edit')
                    page.wait_for_function('installation.editor?.active && !document.querySelector("#manifest-save").disabled')
                    assert all(c.is_visible() for c in page.locator(authoring).all())
                    page.click('#manifest-save')
                    page.wait_for_function("/^(Manifest saved|Saved with warning|Not saved)/.test(document.querySelector('#manifest-feedback').textContent)")
                    assert page.locator('#manifest-feedback').inner_text().startswith(('Manifest saved.', 'Saved with warning:')), page.locator('#manifest-feedback').inner_text()
                    assert manifest.read_bytes() == before, 'no-edit save rewrote a legacy manifest'
                    print('PASS: mixed tree, field/section folds, read-only authoring and exact no-edit byte round trip', flush=True)

                    # Description edits stay in the draft until Save manifest.
                    assert host.locator('.manifest-table-head').first.locator('span').all_text_contents()[-2:] == ['desc.', 'Remote']
                    dialog = page.locator('#manifest-description-dialog')
                    textarea = page.locator('#manifest-description-text')
                    def open_description(row):
                        button = row.locator(':scope > .manifest-c-desc > [data-edit-description]')
                        button.click()
                        assert dialog.is_visible()
                        assert textarea.evaluate('e => e === document.activeElement')
                        track_description_close(dialog)
                        return button
                    param = voice.locator(':scope > .manifest-param').first
                    button = open_description(param)
                    assert button.get_attribute('data-tip') == 'Add a description'
                    textarea.fill('a' * 201)
                    assert len(textarea.input_value()) == 200
                    textarea.fill('Output level')
                    if os.environ.get('BOPOS_MANIFEST_EDITOR_SCREENSHOTS'):
                        target = Path(os.environ['BOPOS_MANIFEST_EDITOR_SCREENSHOTS'])
                        target.mkdir(parents=True, exist_ok=True)
                        page.screenshot(path=str(target / 'description-dialog-desktop.png'))
                        page.set_viewport_size({'width':390, 'height':844})
                        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                        page.screenshot(path=str(target / 'description-dialog-phone.png'))
                        page.set_viewport_size({'width':1440, 'height':1100})
                    assert page.locator('#manifest-description-count').inner_text() == '12 / 200'
                    textarea.press('Enter')
                    wait_description_closed(dialog, button, 'Output level')
                    assert button.evaluate('e => e === document.activeElement')
                    assert button.get_attribute('data-has-description') is not None
                    assert button.get_attribute('data-tip') == 'Output level'
                    open_description(param)
                    textarea.fill('Discard this')
                    textarea.press('Escape')
                    wait_description_closed(dialog, button, 'Output level')
                    assert button.get_attribute('data-tip') == 'Output level'
                    open_description(param)
                    page.locator('#manifest-description-clear').click()
                    assert textarea.input_value() == ''
                    dialog.locator('[value="cancel"]').click()
                    wait_description_closed(dialog, button, 'Output level')
                    assert button.get_attribute('data-tip') == 'Output level'
                    open_description(param)
                    page.locator('#manifest-description-clear').click()
                    page.locator('#manifest-description-done').click()
                    wait_description_closed(dialog, button, '')
                    assert button.get_attribute('data-has-description') is None
                    open_description(param)
                    textarea.fill('Output level')
                    page.locator('#manifest-description-done').click()
                    wait_description_closed(dialog, button, 'Output level')
                    event = voice.locator(':scope > .manifest-event').first
                    event_button = open_description(event)
                    textarea.fill('Play the chosen file')
                    page.locator('#manifest-description-done').click()
                    wait_description_closed(dialog, event_button, 'Play the chosen file')
                    if not event.locator('.manifest-field').count():
                        event.locator('[data-fields-toggle]').click()
                    field = event.locator('.manifest-field').first
                    expect(field).to_be_visible()
                    positions = [row.locator(':scope > .manifest-c-desc').evaluate('e => e.getBoundingClientRect().left') for row in (param, event, field)]
                    assert max(positions) - min(positions) < 1, positions
                    assert event.locator('.manifest-c-fields').first.evaluate('e => e.getBoundingClientRect().right <= e.nextElementSibling.getBoundingClientRect().left')
                    field_button = open_description(field)
                    textarea.fill('Which file\n\tto play')
                    assert textarea.input_value() == 'Which file to play'
                    page.locator('#manifest-description-done').click()
                    wait_description_closed(dialog, field_button, 'Which file to play')
                    assert manifest.read_bytes() == before
                    page.click('#manifest-save')
                    page.wait_for_function("document.querySelector('#manifest-feedback').textContent.startsWith('Manifest saved.')")
                    stored = json.loads(manifest.read_text())['controls']
                    assert next(c for c in stored if c['name'] == 'gain' and c.get('path') == ['voice'])['description'] == 'Output level'
                    assert next(c for c in stored if c['name'] == 'play' and c.get('path') == ['voice'])['fields'][0]['description'] == 'Which file to play'
                    assert next(c for c in stored if c['name'] == 'play' and c.get('path') == ['voice'])['description'] == 'Play the chosen file'
                    before = manifest.read_bytes()
                    print('PASS: description column, dialog Done/Clear/Cancel/Escape, paste, focus, counter, tips and persisted save', flush=True)

                    # Server validation refuses identities that cannot use the short OSC address.
                    address = host.locator('.manifest-param').first.locator('[data-manifest-field="address"]')
                    original_address = address.input_value()
                    event_address = page.evaluate("paramIdentity(manifestDraft.controls.find(c => c.kind === 'event'))")
                    for invalid, reason in ((event_address, f"identity {event_address!r} is declared as both a parameter and an event"),
                                            ('os/gain', "identity 'os/gain' starts with reserved segment 'os'")):
                        address = host.locator('.manifest-param').first.locator('[data-manifest-field="address"]')
                        address.fill(invalid)
                        address.press('Tab')
                        page.click('#manifest-save')
                        page.wait_for_function("text => document.querySelector('#manifest-feedback').textContent.includes(text)", arg=reason)
                        assert manifest.read_bytes() == before, 'invalid save changed the manifest'
                        address = next(item for item in host.locator('.manifest-param [data-manifest-field="address"]').all()
                                       if item.input_value() == invalid)
                        address.fill(original_address)
                        address.press('Tab')
                    print('PASS: manifest refusals are readable in the editor and preserve the saved file', flush=True)

                    # Typing the whole address re-files at the destination's end, including a new namespace.
                    address = voice.locator('.manifest-param').first.locator('[data-manifest-field="address"]')
                    address.fill('texture/moved')
                    address.press('Tab')
                    moved = host.locator('.manifest-node[data-node-path="texture"] > .manifest-node-leaves > .manifest-param').last
                    assert moved.locator('[data-manifest-field="address"]').input_value() == 'texture/moved'
                    moved.locator('[data-manifest-field="address"]').fill('new/deep/moved')
                    moved.locator('[data-manifest-field="address"]').press('Tab')
                    new_node = host.locator('.manifest-node[data-node-path="new/deep"]')
                    assert new_node.locator('[data-manifest-field="address"]').input_value() == 'new/deep/moved'
                    new_node.locator('.manifest-path [data-add-control="event"]').click()
                    focused = page.locator(':focus')
                    assert focused.input_value() == 'new/deep/'
                    focused.fill('new/deep/fire')
                    focused.press('Tab')
                    print('PASS: typed addresses file into existing/new namespaces; Add prefills the namespace', flush=True)

                    # Keep both drag endpoints inside the viewport, including whole subtrees.
                    page.set_viewport_size({'width':1440, 'height':3000})
                    # Both kinds are siblings. Cross-namespace drops leave the ordered model unchanged.
                    rows = voice.locator(':scope > .manifest-row')
                    original = page.evaluate('manifestDraft.controls.map(paramIdentity)')
                    source_id = rows.nth(2).locator('[data-manifest-field="address"]').input_value()
                    drag_before(page, rows.nth(2).locator('[data-manifest-drag]'), rows.first)
                    order = page.evaluate('manifestDraft.controls.map(paramIdentity)')
                    assert order.index(source_id) < order.index('voice/play') and order != original
                    original = order
                    drag_before(page, voice.locator('.manifest-row').first.locator('[data-manifest-drag]'), new_node.locator('.manifest-param'))
                    assert page.evaluate('manifestDraft.controls.map(paramIdentity)') == original
                    # A nested namespace cannot be dragged into another parent's children.
                    drag_before(page, new_node.locator(':scope > .manifest-path > [data-manifest-drag]'), voice.locator('xpath=..').locator(':scope > .manifest-path'))
                    assert page.evaluate('manifestDraft.controls.map(paramIdentity)') == original
                    # Namespace grips move whole sibling subtrees, keeping every identity intact.
                    roots = host.locator('.manifest-node[data-node-path=""] > .manifest-node-kids > .manifest-node')
                    drag_before(page, roots.last.locator(':scope > .manifest-path > [data-manifest-drag]'), roots.first.locator(':scope > .manifest-path'))
                    assert roots.first.get_attribute('data-node-path') == 'new'
                    assert sorted(page.evaluate('manifestDraft.controls.map(paramIdentity)')) == sorted(original)
                    print('PASS: mixed sibling reorder, rejected cross-namespace drop and whole namespace move', flush=True)
                    page.click('#manifest-save')
                    page.wait_for_function("/^(Manifest saved|Saved with warning|Not saved)/.test(document.querySelector('#manifest-feedback').textContent)")
                    assert page.locator('#manifest-feedback').inner_text().startswith(('Manifest saved.', 'Saved with warning:')), page.locator('#manifest-feedback').inner_text()
                    saved = json.loads(manifest.read_text())
                    assert next(c for c in saved['controls'] if c['name'] == 'play' and c.get('path') == ['voice'])['description'] == 'Play the chosen file'
                    assert 'params' not in saved and 'events' not in saved
                    page.reload()
                    page.wait_for_selector('#manifest-controls [data-manifest-field="address"]')
                    assert page.evaluate('manifestDraft.controls.map(paramIdentity)') == [
                        '/'.join(c.get('path', []) + [c['name']]) for c in saved['controls']]
                    print('PASS: edited save preserves event metadata, mixed order and reload', flush=True)

                    for theme in ('light','dark'):
                        page.evaluate('theme => document.documentElement.dataset.theme=theme', theme)
                        for width,height in ((1440,900),(1024,768),(390,844)):
                            page.set_viewport_size({'width':width,'height':height})
                            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), (theme,width)
                            host.evaluate('e => e.scrollLeft=e.scrollWidth')
                            assert host.evaluate('e => (e.scrollLeft > 0) === (e.scrollWidth > e.clientWidth)'), (theme,width)
                    touch = browser.new_context(viewport={'width':390,'height':844}, has_touch=True)
                    phone = touch.new_page()
                    phone.set_default_timeout(10000)
                    phone.on('dialog', lambda d: d.accept())
                    phone.on('pageerror', lambda error: errors.append(str(error)))
                    phone.goto(base + '#patches')
                    phone.wait_for_selector('#initial-loading', state='hidden')
                    phone.wait_for_selector('#manifest-controls .manifest-remove')
                    assert phone.evaluate("matchMedia('(pointer:coarse)').matches")
                    assert phone.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    for selector in ('.manifest-remove','.manifest-row .manifest-drag-handle','.manifest-path .manifest-drag-handle'):
                        sizes = phone.locator('#manifest-controls ' + selector).evaluate_all(
                            'nodes => nodes.map(e => {const b=e.getBoundingClientRect(); return [b.width,b.height]})')
                        assert sizes and all(w >= 44 and h >= 44 for w,h in sizes), (selector,sizes)
                    assert phone.locator('#manifest-controls .manifest-desc-edit').first.evaluate('e => e.getBoundingClientRect().height >= 44')
                    phone_button = phone.locator('#manifest-controls .manifest-desc-edit').first
                    phone_description = phone_button.get_attribute('data-tip') if phone_button.get_attribute('data-has-description') is not None else ''
                    phone_button.tap()
                    phone.wait_for_selector('#manifest-description-dialog[open]')
                    phone_dialog = phone.locator('#manifest-description-dialog')
                    track_description_close(phone_dialog)
                    assert phone.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    phone.locator('#manifest-description-dialog [value="cancel"]').tap()
                    wait_description_closed(phone_dialog, phone_button, phone_description)
                    scroll = phone.locator('#manifest-controls')
                    scroll.evaluate('e => e.scrollLeft=e.scrollWidth')
                    remove = scroll.locator('.manifest-remove').first
                    assert remove.evaluate('e => getComputedStyle(e).opacity === "1"')
                    before_count = phone.evaluate('manifestDraft.controls.length')
                    remove.tap()
                    assert phone.evaluate('manifestDraft.controls.length') == before_count - 1
                    if os.environ.get('BOPOS_MANIFEST_EDITOR_SCREENSHOTS'):
                        target = Path(os.environ['BOPOS_MANIFEST_EDITOR_SCREENSHOTS'])
                        target.mkdir(parents=True, exist_ok=True)
                        phone.screenshot(path=str(target / 'touch-editor.png'))
                    touch.close()
                    assert not errors, errors
                    print('PASS: light/dark layouts, local phone scroll, 44px coarse-pointer grips/Remove and live touch removal', flush=True)
                    browser.close()
            finally:
                stop(server)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
