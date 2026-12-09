"""Real dashboard: zoom, pan, pinch and placement use the current camera."""
import math
import os
from verify_seats_map_markers import dashboard_page, room_fixture, lattice, facts, centre, drag, sent, label_facts

SHOTS = os.environ.get('BOPOS_SHOTS')


def camera(page):
    return page.evaluate('structuredClone(Spatial.camera)')


def room_at(page, point):
    return page.evaluate('''p => { const svg=document.querySelector('#spatial');
      const q=new DOMPoint(...p).matrixTransform(svg.getScreenCTM().inverse()); return [q.x,q.y]; }''', list(point))


def shot(page, name):
    if SHOTS:
        page.locator('#spatial-section').screenshot(path=os.path.join(SHOTS, name))


def fit(page):
    page.locator('#map-fit').click()
    page.wait_for_function('Spatial.camera.fitted', timeout=3000)
    page.evaluate('window.scrollTo(0,0)')


def main():
    errors = []
    placed = lattice(5, 10, 3.9, 6.5, 8, .3, seed=14)
    with dashboard_page(room_fixture(29, 64, placed, unplaced=1,
                                     named=[f'Post {i}' for i in range(50)]),
                        {'width':1440, 'height':1000}, errors) as page:
        page.set_default_timeout(5000)
        page.locator('#spatial').scroll_into_view_if_needed()
        box = facts(page)['svg']
        pointer = (box['x'] + box['w'] / 2, box['y'] + box['h'] / 2)
        before = camera(page)
        anchor = room_at(page, pointer)
        page.mouse.move(*pointer)
        page.mouse.wheel(0, -200)
        page.wait_for_function('k => Spatial.camera.scale > k', arg=before['scale'], timeout=3000)
        after = camera(page)
        got = room_at(page, pointer)
        # Only the long axis exceeds the view; the short axis is kept centred.
        assert abs(got[1] - anchor[1]) * after['scale'] <= 2
        print('PASS wheel zoom anchors the pointer')
        count = len(sent(page, 'add_seat'))
        # Choose an empty region near the bottom, clear of Seats.
        f = facts(page); box = f['svg']
        floor = (box['x'] + box['w'] / 2, box['y'] + box['h'] - 80)
        page.evaluate('selectSeat(50)')
        old = camera(page)
        drag(page, floor, (floor[0], floor[1] - 90))
        assert camera(page)['offset'] != old['offset']
        assert len(sent(page, 'add_seat')) == count
        assert page.evaluate('installation.seats[50].positions.length') == 0
        print('PASS floor drag pans without creating')
        page.evaluate('selectSeat(0)')
        updates = len(sent(page, 'update_seat'))
        page.mouse.click(*floor)
        assert len(sent(page, 'update_seat')) == updates
        page.evaluate('selectSeat(null)')
        page.mouse.click(*floor)
        assert len(sent(page, 'add_seat')) == count
        page.evaluate('selectSeat(50)')
        page.mouse.click(*floor)
        page.wait_for_function('installation.seats[50].positions.length === 1', timeout=3000)
        assert len(sent(page, 'add_seat')) == count
        print('PASS floor click places only the selected unplaced Seat')
        # Zoom to exactly three times fit through wheel input.
        fit(page)
        shot(page, 'zoom-29x64-fit.png')
        # A normal button move starts on the next frame and settles at 1.5x.
        initial = page.evaluate('''() => {const k=Spatial.camera.scale;
          document.querySelector('#map-zoom-in').click(); return [k,Spatial.camera.scale];}''')
        assert initial[0] == initial[1]
        page.wait_for_function('k => Math.abs(Spatial.camera.scale/k-1.5)<.001', arg=initial[0], timeout=3000)
        fit(page)
        fit_scale = camera(page)['scale']
        pointer = centre(facts(page)['svg'])
        page.mouse.move(*pointer)
        page.mouse.wheel(0, -math.log(3) / .0022)
        page.wait_for_function('k => Math.abs(Spatial.camera.scale/k-3)<.001', arg=fit_scale, timeout=3000)
        assert len(label_facts(page)['labels']) > 0
        shot(page, 'zoom-29x64-3x.png')
        f = facts(page); box = f['svg']
        visible = [d for d in f['dots'] if box['x']+60 < centre(d)[0] < box['x']+box['w']-90
                   and max(box['y']+60,250) < centre(d)[1] < min(box['y']+box['h']-90,900)]
        mover = visible[len(visible)//2]
        start = centre(mover); end = (start[0]+31, start[1]+27)
        want = room_at(page, end)
        n = len(sent(page, 'update_seat'))
        drag(page, start, end)
        page.wait_for_function("n => __sent.filter(s=>s[0]==='update_seat').length>n", arg=n, timeout=3000)
        update = sent(page, 'update_seat')[-1]
        assert update['id'] == mover['id'] and max(abs(a-b) for a,b in zip(want, update['positions'][0])) <= .02
        print('PASS Seat drag under 3x zoom sends the position under the pointer')
        # Review finding 1: a press in the outer reach (past the drawn marker) selects on
        # click but pans on drag; a press on the marker still drags the Seat.
        f = facts(page); box = f['svg']
        d = next(d for d in f['dots'] if d['id'] == mover['id'])
        c0 = centre(d); outer = (c0[0] + d['w'] / 2 + 8, c0[1])
        n = len(sent(page, 'update_seat')); old = camera(page)
        drag(page, outer, (outer[0] - 15, outer[1] - 60))
        assert len(sent(page, 'update_seat')) == n, 'a drag from the outer reach moved a Seat'
        assert camera(page)['offset'] != old['offset'], 'a drag from the outer reach did not pan'
        f = facts(page)
        d = next(d for d in f['dots'] if d['id'] == mover['id'])
        page.mouse.click(centre(d)[0] + d['w'] / 2 + 8, centre(d)[1])
        assert page.evaluate('selectedSeat') == mover['id'], 'a click in the outer reach did not select'
        print('PASS a drag from the marker\'s outer reach pans; a click there still selects')
        # Review finding 3: browser shortcuts (Cmd/Ctrl/Alt) pass through the map's keys.
        page.locator('#spatial').focus()
        held = page.evaluate('''() => { const out = [];
          for (const mod of ['metaKey', 'ctrlKey', 'altKey'])
            for (const key of ['-', '=', '0', 'ArrowLeft']) {
              const e = new KeyboardEvent('keydown', {key, bubbles: true, cancelable: true, [mod]: true});
              document.querySelector('#spatial').dispatchEvent(e);
              if (e.defaultPrevented) out.push(mod + key);
            } return out; }''')
        assert held == [], f'the map swallowed browser shortcuts: {held}'
        print('PASS Ctrl, Meta and Alt keys are left to the browser')
        # Edge scrolling continues even while the pointer is still.
        f = facts(page); box = f['svg']
        d = next(d for d in f['dots'] if box['x']+60 < centre(d)[0] < box['x']+box['w']-60
                 and max(box['y']+60,250) < centre(d)[1] < min(box['y']+box['h']-60,900))
        page.mouse.move(*centre(d)); page.mouse.down()
        page.mouse.move(box['x']+box['w']/2, box['y']+box['h']-5, steps=8)
        old = camera(page)
        page.wait_for_function('y => Spatial.camera.offset[1] > y+.1', arg=old['offset'][1], timeout=3000)
        page.mouse.up()
        print('PASS a Seat held at the edge scrolls the view')
        page.locator('#point-add').click()
        point = sent(page, 'set_point')[-1]['point']
        f = facts(page); box = f['svg']; middle = room_at(page, centre(box))
        assert max(abs(point[k]-middle[i]) for i,k in enumerate(('x','y'))) <= .02
        print('PASS Add point lands at the visible centre')
        # Opening the point editor wraps the responsive strip and resizes the map.
        page.wait_for_timeout(300)
        old = camera(page)
        page.evaluate('Spatial.render(installation, selectedSeat, selectSeat, ws, groupView())')
        assert camera(page) == old
        print('PASS heartbeat retains camera')
        ratio = page.evaluate('''() => {const r=document.querySelector('#spatial').getBoundingClientRect();
          return Spatial.camera.scale/SpatialCamera.fit(r.width,r.height,29,64).scale;}''')
        height = facts(page)['svg']['h']
        page.set_viewport_size({'width':1440,'height':850})
        page.wait_for_function('''({ratio,height}) => {const r=document.querySelector('#spatial').getBoundingClientRect();
          return Math.abs(r.height-height)>20 && Math.abs(Spatial.camera.scale/
            SpatialCamera.fit(r.width,r.height,29,64).scale-ratio)<.001;}''', arg={'ratio':ratio,'height':height}, timeout=3000)
        page.set_viewport_size({'width':1440,'height':1000})
        page.wait_for_function('''ratio => {const r=document.querySelector('#spatial').getBoundingClientRect();
          return Math.abs(Spatial.camera.scale/SpatialCamera.fit(r.width,r.height,29,64).scale-ratio)<.001;}''',
          arg=ratio, timeout=3000)
        print('PASS resizing preserves zoom relative to Fit')
        # Two touches replace any pending one-finger object gesture, and lifting
        # either finger must not complete a Seat edit or turn into a floor click.
        fit(page)
        result = page.evaluate('''() => {
          const svg=document.querySelector('#spatial'), r=svg.getBoundingClientRect();
          svg.setPointerCapture=()=>{};
          const fire=(type,id,x,y)=>svg.dispatchEvent(new PointerEvent(type,{bubbles:true,
            pointerType:'touch',pointerId:id,clientX:r.x+x,clientY:r.y+y}));
          const k=Spatial.camera.scale, n=__sent.length;
          const anchor=SpatialCamera.toRoom(Spatial.camera,r.width/2,r.height/2);
          fire('pointerdown',7,r.width/2-40,r.height/2);
          fire('pointerdown',8,r.width/2+40,r.height/2);
          fire('pointermove',7,r.width/2-90,r.height/2+20);
          fire('pointermove',8,r.width/2+90,r.height/2+20);
          fire('pointerup',7,r.width/2-90,r.height/2+20);
          fire('pointerup',8,r.width/2+90,r.height/2+20);
          const after=SpatialCamera.toRoom(Spatial.camera,r.width/2,r.height/2+20);
          return Spatial.camera.scale>k && __sent.length===n && !Spatial.dragging
            && Math.abs(after[1]-anchor[1])*Spatial.camera.scale<2;
        }''')
        assert result
        print('PASS two touch pointers pinch without editing')
        fit(page)
        # Listener wheel retains its existing meaning.
        page.evaluate('''() => {installation.simulation={active:true};
          installation.listener={x:3,y:52,heading:0,range:3};
          Spatial.render(installation, selectedSeat, selectSeat, ws, groupView());}''')
        puck = page.locator('#spatial .listener-body').bounding_box()
        old = camera(page)
        page.mouse.move(puck['x']+puck['width']/2, puck['y']+puck['height']/2)
        page.mouse.wheel(0,-100)
        page.wait_for_function('installation.listener.range > 3', timeout=3000)
        assert camera(page) == old
        print('PASS listener wheel changes range without zooming')
        page.emulate_media(reduced_motion='reduce')
        page.locator('#map-zoom-in').click()
        assert abs(camera(page)['scale']/old['scale']-1.5)<.001
        page.locator('#spatial').focus(); page.keyboard.press('0')
        assert camera(page)['fitted']
        assert page.locator('#map-zoom-out').is_disabled() and page.locator('#map-fit').is_disabled()
        page.keyboard.press('+')
        assert camera(page)['scale'] > old['scale']
        page.keyboard.press('-')
        page.keyboard.press('0')
        # Scroll out at fit must stay available to the page.
        assert page.evaluate('''() => {const e=new WheelEvent('wheel',{bubbles:true,cancelable:true,deltaY:100});
          document.querySelector('#spatial').dispatchEvent(e);return !e.defaultPrevented;}''')
        page.keyboard.press('+')
        page.evaluate("document.querySelector('#spatial').dispatchEvent(new WheelEvent('wheel',{bubbles:true,cancelable:true,deltaY:-1e6}))")
        assert page.locator('#map-zoom-in').is_disabled()
        print('PASS keyboard, limits, reduced motion and page scroll at fit')
        # Huge pans remain clamped to the room.
        page.evaluate('''() => {const svg=document.querySelector('#spatial'), r=svg.getBoundingClientRect();
          for(const [type,x,y] of [['pointerdown',r.x+r.width/2,r.y+r.height-50],
            ['pointermove',-1e5,-1e5],['pointerup',-1e5,-1e5]])
            svg.dispatchEvent(new PointerEvent(type,{bubbles:true,pointerId:1,clientX:x,clientY:y}));}''')
        c = camera(page); f = facts(page); box = f['svg']
        assert c['offset'][0] < 29 and c['offset'][1] < 64
        assert c['offset'][0] + box['w']/c['scale'] > 0 and c['offset'][1] + box['h']/c['scale'] > 0
    with dashboard_page(room_fixture(60,60,lattice(25,20,2.3,3,4,.25,seed=3)),
                        {'width':1280,'height':800}, errors) as page:
        page.locator('#spatial').scroll_into_view_if_needed()
        box = facts(page)['svg']; old = camera(page)
        page.mouse.move(*centre(box)); page.mouse.wheel(0,-math.log(3)/.0022)
        page.wait_for_function('k => Spatial.camera.scale > 2.9*k', arg=old['scale'], timeout=3000)
        shot(page, 'zoom-60x60-500.png')
    assert not errors, errors
    print('Seats map zoom checks passed')


if __name__ == '__main__':
    main()
