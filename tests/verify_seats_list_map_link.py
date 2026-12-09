"""Real dashboard: list/map hover, selection, local scrolling and reveal."""
import os
from pathlib import Path

from verify_seats_map_markers import dashboard_page, lattice, room_fixture


def main():
    failures, errors = [], []

    def check(label, passed, detail=None):
        print(('PASS ' if passed else 'FAIL ') + label + (f' — {detail}' if detail is not None else ''))
        if not passed:
            failures.append(label)

    positions = lattice(10, 10, 5, 5, 5, 0, 1)
    positions[1] = [5.3, 5]  # close neighbours normally shrink below 24 px
    with dashboard_page(room_fixture(60, 60, positions, unplaced=40),
                        {'width': 1440, 'height': 900}, errors) as page:
        page.set_default_timeout(5000)
        page.wait_for_selector('#assigned .device-row[data-seat-id="139"]', state='attached')
        page.evaluate('''() => {
          window.rowOf = id => document.querySelector(`#assigned .device-row[data-seat-id="${id}"]`);
          window.pinOf = id => document.querySelector(`#spatial g[data-seat-id="${id}"]`);
          window.markerScreen = id => {
            const dot=pinOf(id).querySelector('.element-dot').getBoundingClientRect();
            const box=document.querySelector('#spatial').getBoundingClientRect();
            return {x:dot.x+dot.width/2-box.x,y:dot.y+dot.height/2-box.y,w:box.width,h:box.height};
          };
          // Exercise the same full render path used by device_update while the
          // pointer remains still, including replacement of the list rows.
          window.linkHeartbeats=setInterval(()=>render(),250);
        }''')
        check('fixture starts with a compact marker',
              page.evaluate("pinOf(0).querySelector('.element-dot').getBoundingClientRect().width < 24"))
        page.locator('#assigned .device-row[data-seat-id="0"] small').hover()
        page.wait_for_timeout(2600)
        hovered = page.evaluate('''() => {
          const node=pinOf(0), dot=node.querySelector('.element-dot'), label=node.querySelector('.seat-device-label');
          return {row:rowOf(0).classList.contains('seat-map-hover'),
            top:node.parentElement.lastElementChild === node,
            big:dot.getBoundingClientRect().width >= 24 - .01,
            size:dot.getBoundingClientRect().width,
            label:!!label && getComputedStyle(label).display !== 'none',
            id:getComputedStyle(node.querySelector('.element-number')).display !== 'none'};
        }''')
        check('row hover keeps its marker full size, ID and label through heartbeat renders', all(hovered.values()), hovered)
        shots = os.environ.get('BOPOS_SHOTS')
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(shots) / 'list-map-hover.png'))
        page.mouse.move(0, 0)
        check('leaving the row clears linked hover', page.evaluate('Spatial.hoveredSeat == null && !rowOf(0).classList.contains("seat-map-hover")'))
        page.locator('#spatial g[data-seat-id="99"] .element-dot').hover(force=True)
        page.wait_for_timeout(2600)
        check('marker hover highlights its row through heartbeat renders without scrolling it',
              page.evaluate("rowOf(99).classList.contains('seat-map-hover') && document.querySelector('#assigned').scrollTop === 0"))
        page.wait_for_timeout(500)
        check('a hovered unbound Seat says "unassigned" as its label\'s second line, with no tooltip bubble',
              page.evaluate("""!pinOf(99).querySelector('title')
                && pinOf(99).querySelector('.seat-device-sub.unassigned')?.textContent === 'unassigned'
                && document.querySelector('#tip-bubble')?.hidden !== false"""))
        page.mouse.move(0, 0)
        check('leaving a redrawn marker clears linked hover',
              page.evaluate('Spatial.hoveredSeat == null && !rowOf(99).classList.contains("seat-map-hover")'))

        before = page.evaluate('window.scrollY')
        page.locator('#spatial g[data-seat-id="99"] .element-dot').click(force=True)
        local = page.evaluate('''() => {
          const row=rowOf(99).getBoundingClientRect(), list=document.querySelector('#assigned').getBoundingClientRect();
          return {inside:row.top>=list.top-1 && row.bottom<=list.bottom+1, y:window.scrollY,
            selected:selectedSeat,scroll:document.querySelector('#assigned').scrollTop};
        }''')
        check('map selection reveals the row only inside its own list',
              local['inside'] and local['y'] == before and local['selected'] == 99 and local['scroll'] > 0, local)
        page.mouse.move(0, 0)
        # A list selection reveals only as far as needed at the existing zoom.
        page.evaluate('''() => {
          Spatial.camera.scale=SpatialCamera.fit(...[document.querySelector('#spatial').clientWidth,
            document.querySelector('#spatial').clientHeight],60,60).scale*3;
          Spatial.camera.offset=[0,0]; Spatial.camera.fitted=false; Spatial.layout();
          document.querySelector('#assigned').scrollTop=0;
          window.linkScale=Spatial.camera.scale;
        }''')
        check('fixture target starts outside the zoomed map', page.evaluate('markerScreen(99).y > markerScreen(99).h'))
        # Local list scrolling avoids Playwright scrolling the outer page.
        page.evaluate('''() => { const list=document.querySelector('#assigned'); list.scrollTop=rowOf(99).offsetTop-list.offsetTop; }''')
        page.locator('#assigned .device-row[data-seat-id="99"] small').click(force=True)
        page.wait_for_timeout(300)
        reveal = page.evaluate('''() => ({...markerScreen(99),scale:Spatial.camera.scale,
          pulse:!!pinOf(99).querySelector('.seat-map-pulse')})''')
        check('list selection pans to a 40 px inset at the same zoom and pulses',
              40 <= reveal['x'] <= reveal['w']-40 and 40 <= reveal['y'] <= reveal['h']-40
              and abs(reveal['scale']-page.evaluate('linkScale')) < .0001 and reveal['pulse'], reveal)
        if shots:
            page.screenshot(path=str(Path(shots) / 'list-map-reveal.png'))
        pulse = page.evaluate('''() => { const ring=pinOf(99).querySelector('.seat-map-pulse');
          if(!ring) return null; const css=getComputedStyle(ring);
          return {count:css.animationIterationCount,events:__sent.filter(([type])=>type==='update_seat').length}; }''')
        check('pulse runs twice without moving the Seat on the wire', pulse and pulse['count'] == '2' and pulse['events'] == 0, pulse)
        page.wait_for_timeout(1300)
        check('the pulse finishes through heartbeat renders', page.evaluate("!pinOf(99).querySelector('.seat-map-pulse')"))
        page.locator('#assigned .device-row[data-seat-id="99"] small').click(force=True)
        check('selecting an already visible marker pulses without moving the camera',
              page.evaluate('''() => { const p=markerScreen(99); return !!pinOf(99).querySelector('.seat-map-pulse') &&
                p.x>=40 && p.x<=p.w-40 && p.y>=40 && p.y<=p.h-40 && Spatial.camera.scale===linkScale; }'''))

        # 3-open-seat-reveal: Open Seat on the Devices tab selects while the Seats tab is hidden.
        page.evaluate('''() => {
          selectSeat(0, "list"); activateTab("seats");
          Spatial.camera.scale=SpatialCamera.fit(...[document.querySelector('#spatial').clientWidth,
            document.querySelector('#spatial').clientHeight],60,60).scale*3;
          Spatial.camera.offset=[0,0]; Spatial.camera.fitted=false; Spatial.layout();
          activateTab("devices");
        }''')
        page.wait_for_timeout(300)
        check('Seat 99 starts outside the zoomed map while Seats is hidden',
              page.evaluate('''() => { activateTab("seats"); const o = markerScreen(99).y > markerScreen(99).h;
                activateTab("devices"); return o; }'''))
        page.evaluate('''() => { selectSeat(99); activateTab("seats"); }''')
        page.wait_for_timeout(700)
        opened = page.evaluate('''() => ({...markerScreen(99), scale:Spatial.camera.scale,
          pulse:!!pinOf(99).querySelector('.seat-map-pulse')})''')
        check('Open Seat from Devices brings a zoomed map to the Seat and pulses it',
              0 <= opened['x'] <= opened['w'] and 0 <= opened['y'] <= opened['h'] and opened['pulse'], opened)
        page.evaluate('selectSeat(55, "list")')
        page.wait_for_timeout(300)
        show = page.locator('#seat-show-map')
        check('Seat workspace has a default-rank Show on map action',
              show.count() == 1 and not show.get_attribute('class'))
        if show.count():
            show.click(force=True)
            page.wait_for_timeout(300)
            centred = page.evaluate('''() => ({...markerScreen(55),scale:Spatial.camera.scale,
              fit:SpatialCamera.fit(document.querySelector('#spatial').clientWidth,document.querySelector('#spatial').clientHeight,60,60).scale})''')
            check('Show on map centres the Seat above fit', abs(centred['x']-centred['w']/2)<1
                  and abs(centred['y']-centred['h']/2)<1 and centred['scale']>centred['fit'], centred)
            page.evaluate("Spatial.camera.offset=[0,0]; Spatial.layout(); const list=document.querySelector('#assigned'); list.scrollTop=rowOf(44).offsetTop-list.offsetTop")
            page.locator('#assigned .device-row[data-seat-id="44"] small').dblclick(force=True)
            page.wait_for_timeout(300)
            centre = page.evaluate('markerScreen(44)')
            check('double-clicking a row performs Show on map', abs(centre['x']-centre['w']/2)<1 and abs(centre['y']-centre['h']/2)<1, centre)
            page.emulate_media(reduced_motion='reduce')
            page.evaluate('Spatial.showOnMap(55)')
            check('reduced motion reveals immediately without an animated pulse',
                  page.evaluate('''() => {const p=markerScreen(55);return Math.abs(p.x-p.w/2)<1 && Math.abs(p.y-p.h/2)<1 &&
                    getComputedStyle(pinOf(55).querySelector('.seat-map-pulse')).animationName==='none';}'''))
            page.emulate_media(reduced_motion='no-preference')
        deselected = page.evaluate('''async () => {
          const before=JSON.stringify(Spatial.camera); selectSeat(null);
          await new Promise(resolve=>setTimeout(resolve,300));
          return selectedSeat == null && JSON.stringify(Spatial.camera) === before;
        }''')
        check('deselecting does not reveal Seat zero or move the camera', deselected)

        page.evaluate('selectSeat(139, "list")')
        # Keep the tray lookup tied to its component, independently of its ID.
        chip = page.locator('.seat-map-tray .seat-map-chip[data-seat-id="139"]')
        unplaced = chip.evaluate('''chip => {
          const c=chip.getBoundingClientRect(), box=chip.parentElement.getBoundingClientRect();
          return chip.classList.contains('seat-map-selected') && c.top>=box.top-1 && c.bottom<=box.bottom+1;
        }''')
        check('unplaced selection marks and locally reveals its chip', unplaced)
        check('Show on map is disabled for an unplaced Seat', show.count() == 1 and show.is_disabled())
        page.locator('#seat-open-control').click(force=True)
        page.wait_for_function("location.hash === '#control'", timeout=3000)
        check('Open in Control still opens the selected Seat target',
              page.locator('#control-column-host [data-live-scope="seat"][data-live-id="139"]').count() > 0)
        page.evaluate('clearInterval(linkHeartbeats)')
        check('no page errors', not errors, errors)
    if failures:
        raise SystemExit(f'{len(failures)} list/map link check(s) failed')
    print('Seats list/map link checks passed')


if __name__ == '__main__':
    main()
