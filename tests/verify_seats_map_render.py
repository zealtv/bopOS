"""Retained SVG nodes, map keyboard navigation and bounded 500-Seat timings."""
import os
from pathlib import Path

from verify_seats_map_markers import dashboard_page, lattice, room_fixture


def main():
    errors, failures = [], []

    def check(label, passed, detail=None):
        print(('PASS ' if passed else 'FAIL ') + label + (f' — {detail}' if detail is not None else ''))
        if not passed:
            failures.append(label)

    with dashboard_page(room_fixture(60, 60, lattice(25, 20, 2.3, 3, 4, .25, 3)),
                        {'width': 1440, 'height': 900}, errors) as page:
        page.set_default_timeout(5000)
        page.wait_for_function("document.querySelectorAll('#spatial g[data-seat-id]').length === 500")
        page.evaluate('''() => {
          window.drawMap = () => Spatial.render(installation, selectedSeat, selectSeat, ws, groupView());
          window.seatNode = id => document.querySelector(`#spatial g[data-seat-id="${id}"]`);
          window.originalNodes = [...document.querySelectorAll('#spatial g[data-seat-id]')];
        }''')
        mutations = page.evaluate('''() => {
          const root = seatNode(0).parentNode;
          const observer = new MutationObserver(()=>{});
          observer.observe(root, {childList:true,subtree:true,attributes:true,characterData:true});
          drawMap();
          const unchanged = observer.takeRecords().length;
          installation.seats[7].bound = 'render-device';
          installation.devices['render-device'] = {uid:'render-device', online:true, engine_alive:1};
          drawMap();
          const records = observer.takeRecords(); observer.disconnect();
          return {unchanged, occupancyOnly: records.length > 0 && records.every(record =>
            record.target.closest?.('g[data-seat-id]') === seatNode(7)),
            retained: originalNodes.every(node => node === seatNode(Number(node.dataset.seatId)))};
        }''')
        check('unchanged render makes no Seat mutations', mutations['unchanged'] == 0, mutations)
        check('occupancy changes only the affected Seat and retains every root',
              mutations['occupancyOnly'] and mutations['retained'])

        # The hovered Seat's second label line survives a heartbeat on the same retained root.
        page.locator('#spatial g[data-seat-id="7"] .element-dot').hover(force=True)
        # In this dense room the pointer may land on a neighbour's reach: follow whichever Seat it hovers.
        page.wait_for_function("Spatial.hoveredSeat != null && seatNode(Spatial.hoveredSeat).querySelector('.seat-device-sub') !== null", timeout=1500)
        tip = page.evaluate('''() => {
          const id=Spatial.hoveredSeat, before=seatNode(id), text=before.querySelector('.seat-device-sub').textContent;
          drawMap(); const sub=seatNode(id).querySelector('.seat-device-sub');
          return {id, text, kept: !!sub && sub.textContent===text, same: seatNode(id)===before,
            bubble: document.querySelector('#tip-bubble')?.hidden === false}; }''')
        check('hovered Seat keeps its device line across a heartbeat, on the same root, with no bubble',
              tip['kept'] and tip['same'] and not tip['bubble'], tip)
        page.mouse.move(0, 0)

        geometry = page.evaluate('''() => {
          installation.seats[8].positions.push([24,24]);
          installation.seats[9].positions=[];
          installation.seats[501]={id:501,name:'Added',positions:[[30,30]],groups:[]};
          delete installation.seats[10]; drawMap();
          const changed = seatNode(8) === originalNodes[8] && seatNode(8).querySelectorAll('g.element').length===2;
          const removed = !seatNode(9) && !seatNode(10) && !!seatNode(501);
          installation.seats[8].positions.pop(); delete installation.seats[501];
          installation.seats[9]={id:9,positions:[[24,4]],groups:[]};
          installation.seats[10]={id:10,positions:[[26,4]],groups:[]}; drawMap();
          return {changed,removed};
        }''')
        check('element changes retain the Seat root; additions, removals and unplacing reconcile', all(geometry.values()), geometry)

        # Roving focus does not select until Enter/Space, and survives heartbeats.
        page.evaluate('selectSeat(0); drawMap(); document.activeElement?.blur()')
        check('the map has one Seat tab stop', page.locator('#spatial g[data-seat-id][tabindex="0"]').count() == 1)
        page.locator('#spatial g[data-seat-id="0"]').focus()
        page.keyboard.press('Shift+Tab')
        page.keyboard.press('Tab')
        check('Tab enters at the selected Seat', page.evaluate('document.activeElement.dataset.seatId') == '0')
        page.keyboard.press('ArrowRight')
        focused = page.evaluate('Number(document.activeElement.dataset.seatId)')
        check('ArrowRight moves focus without selecting', focused != 0 and page.evaluate('selectedSeat') == 0, focused)
        page.evaluate('drawMap()')
        check('heartbeat retains the focused Seat', page.evaluate('Number(document.activeElement.dataset.seatId)') == focused)
        page.keyboard.press('Enter')
        check('Enter selects the focused Seat', page.evaluate('selectedSeat') == focused)
        check('selection keeps keyboard focus and draws its ring', page.evaluate("""id => document.activeElement === seatNode(id) && !!seatNode(id).querySelector('.seat-map-ring')""", focused))
        page.keyboard.press('ArrowDown')
        next_seat = page.evaluate('Number(document.activeElement.dataset.seatId)')
        page.keyboard.press('Space')
        check('Space selects after arrow navigation', next_seat != focused and page.evaluate('selectedSeat') == next_seat)
        page.evaluate('document.activeElement.blur()')

        # Listener arrows keep heading/range semantics, independently of Seats.
        page.evaluate('''() => {
          installation.simulation={active:true}; installation.listener={x:30,y:30,heading:90,range:3}; drawMap();
          document.querySelector('#spatial g[data-listener]').focus();
        }''')
        page.keyboard.press('ArrowRight')
        page.keyboard.press('ArrowUp')
        listener = page.evaluate('({heading: installation.listener.heading, range: installation.listener.range})')
        check('listener arrows still nudge heading and range', listener == {'heading':91, 'range':3.1}, listener)
        page.evaluate('''() => { installation.simulation.active=false; drawMap(); }''')

        cancelled = page.evaluate('''() => {
          const svg=document.querySelector('#spatial'), capture=svg.setPointerCapture;
          svg.setPointerCapture=()=>{};
          const root=seatNode(0), original=root.querySelector('g.element').getAttribute('transform');
          const event=(type,x=0,y=0)=>new PointerEvent(type,{bubbles:true,pointerId:90,clientX:x,clientY:y});
          root.querySelector('circle[data-point]').dispatchEvent(event('pointerdown'));
          svg.dispatchEvent(event('pointermove',250,220));
          const moved=root.querySelector('g.element').getAttribute('transform')!==original;
          svg.dispatchEvent(event('pointercancel'));
          svg.setPointerCapture=capture;
          return moved && root===seatNode(0) && root.querySelector('g.element').getAttribute('transform')===original;
        }''')
        check('cancelling a drag restores unchanged model geometry on the retained Seat', cancelled)

        # A shape change during a held Seat drag updates marks immediately, with
        # no Seat subtree mutations and no changes to unaffected observed nodes.
        observed = page.evaluate('''async () => {
          const snapshot = points => ({driver:{source:'input',sender:'127.0.0.1',sent_at:1},since:1,
            live:true,can_take_over:false,points});
          const point = id => ({id,x:id+2,y:12,r:2});
          const frame = async points => { Spatial.observe(snapshot(points));
            await new Promise(resolve=>requestAnimationFrame(resolve)); };
          await frame({1:point(1),2:point(2)});
          const stable=document.querySelector('#spatial [data-observed-id="2"]');
          const root=seatNode(0).parentNode, observer=new MutationObserver(()=>{});
          observer.observe(root,{childList:true,subtree:true,attributes:true});
          const svg=document.querySelector('#spatial'); const capture=svg.setPointerCapture;
          svg.setPointerCapture=()=>{};
          seatNode(0).querySelector('circle[data-point]').dispatchEvent(new PointerEvent('pointerdown',
            {bubbles:true,pointerId:91,clientX:0,clientY:0}));
          const held=Spatial.dragging;
          // Only live/detail flags and the set of points change; driver stays.
          Spatial.observe({...snapshot({2:point(2),3:point(3)}),live:false,can_take_over:true});
          await new Promise(resolve=>requestAnimationFrame(resolve));
          const fresh=!!document.querySelector('#spatial [data-observed-id="3"]') &&
            !document.querySelector('#spatial [data-observed-id="1"]') &&
            !document.querySelector('#spatial [data-observed-radius="1"]');
          const retained=stable===document.querySelector('#spatial [data-observed-id="2"]');
          const mutations=observer.takeRecords().length; observer.disconnect();
          svg.dispatchEvent(new PointerEvent('pointercancel',{bubbles:true,pointerId:91}));
          svg.setPointerCapture=capture;
          return {held,fresh,retained,mutations,driver:document.querySelector('#point-driver').dataset.driver};
        }''')
        check('observed IDs reconcile during a drag without touching Seats',
              observed['held'] and observed['fresh'] and observed['retained'] and observed['mutations'] == 0
              and observed['driver'] == 'input', observed)

        # Twenty renders in one sample; retry a bounded number of samples under
        # transient machine load. Each sample reports its median, not its best.
        timing = None
        for attempt in range(4):
            timing = page.evaluate('''() => {
              const times=[];
              for(let i=0;i<20;i++) { const t=performance.now(); drawMap(); times.push(performance.now()-t); }
              return times.sort((a,b)=>a-b)[10];
            }''')
            if timing < 2:
                break
            page.wait_for_timeout(250)
        check('500 Seats: unchanged render median of 20 is under 2 ms', timing < 2, f'{timing:.3f} ms')

        # A real wheel event on every frame, under a deadline that also bounds
        # regressions that stop scheduling frames. Zoom in/out keeps work active.
        frames = None
        for attempt in range(3):
            frames = page.evaluate('''() => Promise.race([
              new Promise(resolve => {
                const svg=document.querySelector('#spatial'), box=svg.getBoundingClientRect();
                const times=[]; let previous=null; window.__renderWheelMoved=false;
                const step = now => {
                  if(previous!==null) times.push(now-previous); previous=now;
                  const scale=Spatial.camera.scale;
                  svg.dispatchEvent(new WheelEvent('wheel',{bubbles:true,cancelable:true,
                    clientX:box.x+box.width/2,clientY:box.y+box.height/2,
                    deltaY:times.length%40<20?-18:18}));
                  if(Spatial.camera.scale !== scale) window.__renderWheelMoved=true;
                  if(times.length===120) resolve(times.sort((a,b)=>a-b)[60]);
                  else requestAnimationFrame(step);
                }; requestAnimationFrame(step);
              }), new Promise(resolve=>setTimeout(()=>resolve(10000),6000))])''')
            if frames <= 20:
                break
            page.wait_for_timeout(250)
        check('500 Seats: 120-frame wheel zoom median is at most 20 ms', frames <= 20, f'{frames:.3f} ms')
        check('wheel timing exercises actual camera changes', page.evaluate('window.__renderWheelMoved'))

        # Zoom in, navigate a row beyond the visible view, and keep the focus in
        # the map's own box. No page scroll is needed to follow keyboard focus.
        reveal = page.evaluate('''() => {
          const svg=document.querySelector('#spatial');
          const before={x:scrollX,y:scrollY};
          Spatial.camera.fitted=false; Spatial.camera.scale=100; Spatial.camera.offset=[0,0]; Spatial.layout();
          seatNode(0).focus({preventScroll:true});
          for(let i=0;i<8;i++) document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true}));
          const box=svg.getBoundingClientRect(), dot=document.activeElement.querySelector('.element-dot').getBoundingClientRect();
          return {inside:dot.x>=box.x && dot.y>=box.y && dot.right<=box.right && dot.bottom<=box.bottom,
            still:scrollX===before.x && scrollY===before.y};
        }''')
        check('camera follows keyboard focus without moving the page', all(reveal.values()), reveal)
        focus_paint = page.evaluate('''() => {
          const node=document.activeElement, dot=node.querySelector('.element-dot');
          const matrix=dot.getScreenCTM(), style=getComputedStyle(dot);
          const outer=node.getScreenCTM(), outline=getComputedStyle(node);
          return {outline:outline.outlineStyle === 'none' ? 0 : parseFloat(outline.outlineWidth)*Math.hypot(outer.a,outer.b),
            stroke:parseFloat(style.strokeWidth)*Math.hypot(matrix.a,matrix.b)};
        }''')
        check('keyboard focus draws a screen-sized marker stroke without a room-sized outline',
              focus_paint['outline'] <= 5 and 2.5 <= focus_paint['stroke'] <= 3.5, focus_paint)
        if os.environ.get('BOPOS_SHOTS'):
            page.evaluate('window.Tip?.hide()')
            page.locator('#spatial-section').screenshot(path=str(Path(os.environ['BOPOS_SHOTS']) / 'render-keyboard-focus.png'))
    check('no page errors', not errors, errors)
    if failures:
        raise SystemExit(f'{len(failures)} retained render check(s) failed')
    print('Seats map retained render checks passed')


if __name__ == '__main__':
    main()
