#!/usr/bin/env python3
"""Browser-free checks for the Seats map's camera arithmetic (spatial-camera.js).

Fit, marker size, the three levels, Seat spacing and label placement are pure
functions, so they are tested in Node (seats-map-large/2-screen-markers).
"""

import json
import os
import subprocess
import unittest

REPO = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))
CAMERA = os.path.join(REPO, "dashboard", "static", "js", "spatial-camera.js")


def run_node(body):
    script = "const C=require(process.argv[1]);\n" + body
    result = subprocess.run(["node", "-e", script, CAMERA], check=True,
                            capture_output=True, text=True)
    return json.loads(result.stdout)


class FitTests(unittest.TestCase):
    def check_fit(self, box_w, box_h, room_w, room_d):
        out = run_node(f"""
const cam=C.fit({box_w},{box_h},{room_w},{room_d});
const vb=C.viewBox(cam,{box_w},{box_h});
const tl=C.toScreen(cam,0,0), br=C.toScreen(cam,{room_w},{room_d});
process.stdout.write(JSON.stringify({{cam,vb,tl,br}}));""")
        # The room keeps 30 px clear of every edge of the box, and touches 30 px
        # on at least one axis.
        gaps = [out["tl"][0], out["tl"][1], box_w - out["br"][0], box_h - out["br"][1]]
        for gap in gaps:
            self.assertGreaterEqual(gap, 30 - 1e-6, gaps)
        self.assertLess(min(gaps), 30 + 1e-6, gaps)
        # It sits centred, and the viewBox has the box's own aspect.
        self.assertAlmostEqual(gaps[0], gaps[2], places=6)
        self.assertAlmostEqual(gaps[1], gaps[3], places=6)
        self.assertAlmostEqual(out["vb"][2] / out["vb"][3], box_w / box_h, places=9)
        return out

    def test_portrait_room_in_a_landscape_box_is_height_limited(self):
        out = self.check_fit(1000, 680, 29, 64)
        self.assertAlmostEqual(out["cam"]["scale"], (680 - 60) / 64, places=9)

    def test_landscape_room_in_a_portrait_box_is_width_limited(self):
        out = self.check_fit(400, 800, 80, 30)
        self.assertAlmostEqual(out["cam"]["scale"], (400 - 60) / 80, places=9)

    def test_square_room_in_a_square_box(self):
        out = self.check_fit(500, 500, 60, 60)
        self.assertAlmostEqual(out["cam"]["scale"], 440 / 60, places=9)
        self.assertAlmostEqual(out["cam"]["offset"][0], out["cam"]["offset"][1], places=9)

    def test_a_degenerate_box_still_gives_a_drawable_camera(self):
        out = run_node("process.stdout.write(JSON.stringify(C.fit(0,0,10,8)));")
        self.assertGreater(out["scale"], 0)

    def test_screen_and_room_round_trip(self):
        out = run_node("""
const cam=C.fit(900,700,29,64);
const p=C.toRoom(cam,...C.toScreen(cam,7.25,31.5));
process.stdout.write(JSON.stringify(p));""")
        self.assertAlmostEqual(out[0], 7.25, places=9)
        self.assertAlmostEqual(out[1], 31.5, places=9)


class MotionTests(unittest.TestCase):
    def test_zoom_keeps_the_room_point_under_the_pointer(self):
        out = run_node("""
const cam={scale:20,offset:[10,15]}, box=[500,400], room=[60,60];
const next=C.zoomAt(cam,170,90,1.5,...box,...room);
process.stdout.write(JSON.stringify([C.toRoom(cam,170,90),C.toRoom(next,170,90)]));""")
        self.assertEqual(out[0], out[1])

    def test_scale_limits_are_fit_and_120_or_three_times_fit(self):
        out = run_node("""
const a=C.zoomAt(C.fit(600,500,60,60),300,250,1e6,600,500,60,60);
const b=C.zoomAt(a,300,250,1e-6,600,500,60,60);
const c=C.zoomAt(C.fit(1000,800,10,8),500,400,1e6,1000,800,10,8);
process.stdout.write(JSON.stringify([a.scale,b.scale,c.scale]));""")
        self.assertAlmostEqual(out[0], 120)
        self.assertAlmostEqual(out[1], 440 / 60)
        self.assertAlmostEqual(out[2], 3 * 740 / 8)

    def test_pan_holds_to_room_edges_with_thirty_pixels_clear(self):
        out = run_node("""
const a=C.pan({scale:20,offset:[10,15]},1e6,-1e6,500,400,60,60);
process.stdout.write(JSON.stringify(a.offset));""")
        self.assertEqual(out, [-1.5, 41.5])

    def test_an_axis_whose_room_fits_stays_centred(self):
        out = run_node("""
const a=C.pan({scale:10,offset:[0,0]},-400,300,1000,400,29,64);
process.stdout.write(JSON.stringify(a.offset));""")
        self.assertEqual(out, [-35.5, -3])

    def test_zoom_does_not_mutate_the_old_camera(self):
        out = run_node("""
const cam={scale:20,offset:[10,15]}; C.zoomAt(cam,250,200,2,500,400,60,60);
process.stdout.write(JSON.stringify(cam));""")
        self.assertEqual(out, {"scale":20,"offset":[10,15]})


class MarkerTests(unittest.TestCase):
    def test_marker_size_is_eight_tenths_of_the_neighbour_gap_in_pixels(self):
        out = run_node("process.stdout.write(JSON.stringify(C.markerSize(3,7)));")
        self.assertAlmostEqual(out, 0.8 * 3 * 7, places=9)

    def test_marker_size_holds_between_8_and_26(self):
        out = run_node("process.stdout.write(JSON.stringify([C.markerSize(0.3,1),C.markerSize(50,50)]));")
        self.assertEqual(out, [8, 26])

    def test_the_selected_marker_draws_at_least_24(self):
        out = run_node("process.stdout.write(JSON.stringify([C.shownSize(8,true),C.shownSize(26,true),C.shownSize(8,false)]));")
        self.assertEqual(out, [24, 26, 8])

    def test_levels_follow_marker_size_and_neighbour_distance(self):
        out = run_node("""
const l=(gap,scale)=>C.level(gap,scale,C.markerSize(gap,scale),false);
process.stdout.write(JSON.stringify({
  dots:l(1,10), idsEdge:C.level(1,22.5,18,false), belowIds:C.level(1,22.4,17.99,false),
  labels:l(4.4,10), justUnderLabels:l(4.39,10)}));""")
        self.assertEqual(out["dots"], "dots")
        self.assertEqual(out["idsEdge"], "ids")
        self.assertEqual(out["belowIds"], "dots")
        self.assertEqual(out["labels"], "labels")
        self.assertEqual(out["justUnderLabels"], "ids")

    def test_a_three_digit_id_needs_22_px(self):
        out = run_node("""process.stdout.write(JSON.stringify([
  C.level(1,25,20,false), C.level(1,25,20,true), C.level(1,25,22,true)]));""")
        self.assertEqual(out, ["ids", "dots", "ids"])


class SpacingTests(unittest.TestCase):
    def spacing(self, elements, w=20, d=20):
        return run_node(f"process.stdout.write(JSON.stringify(C.spacing({json.dumps(elements)},{w},{d})));")

    def test_a_row_of_seats_gives_their_distance(self):
        row = [{"id": i, "x": i * 3.0, "y": 1.0} for i in range(6)]
        self.assertAlmostEqual(self.spacing(row), 3.0, places=9)

    def test_a_two_element_seat_is_not_its_own_neighbour(self):
        # Seat 0's two elements sit 0.8 m apart; the only other Seat is 10 m away.
        elements = [{"id": 0, "x": 0, "y": 0}, {"id": 0, "x": 0.8, "y": 0}, {"id": 1, "x": 10.8, "y": 0}]
        self.assertAlmostEqual(self.spacing(elements), 10.0, places=9)

    def test_it_is_the_lower_quartile_so_one_close_pair_does_not_shrink_every_marker(self):
        # Eight Seats 4 m apart in a row, and one stray pair 0.4 m apart.
        row = [{"id": i, "x": i * 4.0, "y": 0} for i in range(8)]
        row += [{"id": 8, "x": 100, "y": 0}, {"id": 9, "x": 100.4, "y": 0}]
        self.assertAlmostEqual(self.spacing(row, 120, 20), 4.0, places=9)

    def test_fewer_than_two_seats_fall_back_to_a_quarter_of_the_long_side(self):
        self.assertAlmostEqual(self.spacing([], 29, 64), 16.0, places=9)
        self.assertAlmostEqual(self.spacing([{"id": 0, "x": 1, "y": 1}, {"id": 0, "x": 2, "y": 1}], 29, 64), 16.0, places=9)

    def test_it_never_falls_below_a_third_of_a_metre(self):
        out = self.spacing([{"id": 0, "x": 0, "y": 0}, {"id": 1, "x": 0, "y": 0}])
        self.assertAlmostEqual(out, 0.3, places=9)


class FitSizeTests(unittest.TestCase):
    def test_a_seat_with_a_close_neighbour_gives_way_so_markers_do_not_overlap(self):
        # Neighbour 2.45 m away at 9.69 px/m is 23.7 px off; a 26 px marker would overlap.
        out = run_node("process.stdout.write(JSON.stringify(C.fitSize(26,2.45,9.69)));")
        self.assertAlmostEqual(out, 0.92 * 2.45 * 9.69, places=9)
        self.assertLess(out, 23.7)

    def test_a_seat_with_room_keeps_the_size_of_the_room(self):
        out = run_node("process.stdout.write(JSON.stringify(C.fitSize(20,5,9.69)));")
        self.assertEqual(out, 20)

    def test_it_never_goes_under_8_px(self):
        out = run_node("process.stdout.write(JSON.stringify([C.fitSize(26,0.1,5),C.fitSize(26,Infinity,5)]));")
        self.assertEqual(out, [8, 26])

    def test_nearest_distances_skip_the_seats_own_elements(self):
        out = run_node("""process.stdout.write(JSON.stringify(C.nearestDistances([
          {id:0,x:0,y:0},{id:0,x:0.8,y:0},{id:1,x:5,y:0}])));""")
        self.assertEqual(out, [5.0, 4.2, 4.2])


class LabelTests(unittest.TestCase):
    def place(self, markers, labels):
        return run_node(f"process.stdout.write(JSON.stringify(C.placeLabels({json.dumps(markers)},{json.dumps(labels)})));")

    @staticmethod
    def label(id, x, y, size=26, text="Entry door", big=False):
        return {"id": id, "x": x, "y": y, "size": size, "text": text, "big": big}

    @staticmethod
    def marker(id, x, y, size=26):
        return {"id": id, "x": x, "y": y, "size": size}

    def test_a_hovered_two_line_label_keeps_the_label_below_it_clear(self):
        # Seat 0 hovered at y=100 (two lines); Seat 1's label sits 16 px lower, under its
        # second line. One line tall, they'd miss; two lines tall, Seat 1's label yields.
        markers = [self.marker(0, 100, 100), self.marker(1, 400, 116)]
        hovered = dict(self.label(0, 100, 100, text="Seat 0", big=True), lines=2)
        below = self.label(1, 100, 116, text="Seat 1")
        self.assertEqual(self.place(markers, [hovered, below]), [0])
        self.assertEqual(self.place(markers, [dict(hovered, lines=1), below]), [0, 1])

    def test_labels_with_room_all_draw(self):
        markers = [self.marker(0, 100, 100), self.marker(1, 300, 100)]
        labels = [self.label(0, 100, 100), self.label(1, 300, 100)]
        self.assertEqual(self.place(markers, labels), [0, 1])

    def test_a_label_that_would_cover_another_marker_is_dropped(self):
        # Seat 1 sits right under Seat 0's label.
        markers = [self.marker(0, 100, 100), self.marker(1, 100, 128)]
        self.assertEqual(self.place(markers, [self.label(0, 100, 100)]), [])

    def test_a_label_that_would_touch_an_earlier_label_is_dropped(self):
        markers = [self.marker(0, 100, 100), self.marker(1, 135, 100)]
        labels = [self.label(0, 100, 100), self.label(1, 135, 100)]
        self.assertEqual(self.place(markers, labels), [0])

    def test_the_result_does_not_depend_on_input_order(self):
        markers = [self.marker(i, 100 + 38 * i, 100) for i in range(8)]
        labels = [self.label(i, 100 + 38 * i, 100, text=f"Seat {i} door") for i in range(8)]
        forward = self.place(markers, labels)
        backward = self.place(markers[::-1], labels[::-1])
        self.assertEqual(forward, backward)
        self.assertGreater(len(forward), 0)

    def test_a_big_label_goes_first_and_always_draws(self):
        markers = [self.marker(0, 100, 100), self.marker(1, 135, 100)]
        labels = [self.label(0, 100, 100), self.label(1, 135, 100, big=True)]
        self.assertEqual(self.place(markers, labels), [1])

    def test_no_two_placed_labels_intersect_and_none_covers_a_marker(self):
        out = run_node("""
let seed=7; const rand=()=>(seed=(seed*16807)%2147483647)/2147483647;
const markers=[], labels=[];
for(let i=0;i<120;i++){const x=40+rand()*700, y=40+rand()*500;
  markers.push({id:i,x,y,size:20});
  labels.push({id:i,x,y,size:20,text:'Name '+i,big:false});}
const shown=new Set(C.placeLabels(markers,labels));
const boxes=labels.filter(l=>shown.has(l.id)).map(l=>({id:l.id,...C.labelBox(l.x,l.y,l.size,l.text)}));
const hit=(a,b)=>a.x<b.x+b.w&&a.x+a.w>b.x&&a.y<b.y+b.h&&a.y+a.h>b.y;
let labelOverlaps=0, markerOverlaps=0;
for(let i=0;i<boxes.length;i++){
  for(let j=i+1;j<boxes.length;j++) if(hit(boxes[i],boxes[j])) labelOverlaps++;
  for(const m of markers) if(m.id!==boxes[i].id && hit(boxes[i],{x:m.x-m.size/2,y:m.y-m.size/2,w:m.size,h:m.size})) markerOverlaps++;
}
process.stdout.write(JSON.stringify({shown:shown.size,labelOverlaps,markerOverlaps}));""")
        self.assertGreater(out["shown"], 10)
        self.assertEqual(out["labelOverlaps"], 0)
        self.assertEqual(out["markerOverlaps"], 0)


class LayoutTests(unittest.TestCase):
    """layoutFor: the table of cases in design.md section 4 (tab box in px)."""

    PORTRAIT, LANDSCAPE = 29 / 64, 80 / 30
    CHROME = "{strip: 70, foot: 52}"

    def layout(self, width, height, aspect):
        return run_node(
            f"process.stdout.write(JSON.stringify(C.layoutFor({width},{height},{aspect},{self.CHROME})));")

    def test_desktop_portrait_room_is_side_by_side_and_capped(self):
        out = self.layout(2544, 1155, self.PORTRAIT)
        self.assertEqual(out["mode"], "side")
        self.assertEqual(out["sideW"], 820)           # the sidebar stops at its cap
        self.assertLess(out["tabW"], 2544)            # so the tab centres
        self.assertGreaterEqual(out["mapW"], 490)     # the room needs about 490 px

    def test_desktop_landscape_room_takes_the_width(self):
        out = self.layout(2544, 1155, self.LANDSCAPE)
        self.assertEqual(out["mode"], "side")
        self.assertEqual(out["sideW"], 380)
        self.assertEqual(out["tabW"], 2544)
        self.assertGreater(out["mapW"], 2100)

    def test_laptop_cases_stay_side_by_side(self):
        for size in ((1408, 707), (1148, 627)):
            for aspect in (self.PORTRAIT, self.LANDSCAPE):
                self.assertEqual(self.layout(*size, aspect)["mode"], "side", (size, aspect))
        self.assertEqual(self.layout(1408, 707, self.PORTRAIT)["mapW"], 340)   # the floor
        self.assertEqual(self.layout(1408, 707, self.LANDSCAPE)["sideW"], 380)

    def test_tablet_portrait_depends_on_the_room(self):
        self.assertEqual(self.layout(788, 987, self.PORTRAIT)["mode"], "side")
        out = self.layout(788, 987, self.LANDSCAPE)
        self.assertEqual(out["mode"], "stack")
        self.assertEqual(out["stageH"], 322)           # the map card's drawing height

    def test_phone_stacks_whatever_the_room(self):
        for aspect in (self.PORTRAIT, self.LANDSCAPE, 1):
            self.assertEqual(self.layout(358, 651, aspect)["mode"], "stack", aspect)

    def dragged(self, width, height, aspect, frac):
        return run_node(
            f"process.stdout.write(JSON.stringify(C.layoutFor({width},{height},{aspect},"
            f"{{strip: 70, foot: 52, frac: {frac}}})));")

    def test_dragged_fraction_replaces_the_aspect_default(self):
        out = self.dragged(2544, 1155, self.PORTRAIT, 0.6)
        self.assertEqual(out["mode"], "side")
        self.assertEqual(out["tabW"], 2544)            # the tab takes its full width
        self.assertEqual(out["mapW"], round(0.6 * 2544))

    def test_dragged_fraction_clamps_afresh_at_each_size(self):
        for width in (1148, 1408, 2544):
            low = self.dragged(width, 900, self.PORTRAIT, 0.01)
            high = self.dragged(width, 900, self.PORTRAIT, 0.99)
            self.assertEqual(low["mapW"], 320, width)
            self.assertEqual(high["sideW"], 380, width)
            self.assertEqual(high["mapW"] + high["sideW"] + 16, width, width)

    def test_dragged_fraction_never_stacks_a_wide_tab_but_a_narrow_one_does(self):
        self.assertEqual(self.dragged(1148, 627, self.LANDSCAPE, 0.4)["mode"], "side")
        self.assertEqual(self.dragged(700, 900, self.PORTRAIT, 0.5)["mode"], "stack")

    def test_narrow_tab_stacks_even_when_side_by_side_would_draw_bigger(self):
        self.assertEqual(self.layout(779, 1400, self.PORTRAIT)["mode"], "stack")
        self.assertEqual(self.layout(800, 1400, self.PORTRAIT)["mode"], "side")

    def test_sidebar_stays_between_its_limits(self):
        for width in range(800, 3000, 160):
            for aspect in (0.3, 1, 3):
                out = self.layout(width, 900, aspect)
                self.assertGreaterEqual(out["sideW"], 380, (width, aspect))
                self.assertLessEqual(out["sideW"], 820, (width, aspect))

    def test_a_bad_aspect_does_not_throw(self):
        for aspect in ("0", "NaN", "Infinity"):
            self.assertIn(self.layout(1200, 800, aspect)["mode"], ("side", "stack"))


class DirectionTests(unittest.TestCase):
    def test_each_arrow_finds_the_nearest_seat_in_its_direction(self):
        out = run_node('''const seats=[{id:0,x:5,y:5},{id:1,x:8,y:5},
          {id:2,x:5,y:1},{id:3,x:2,y:5},{id:4,x:5,y:9},{id:5,x:12,y:5}];
          process.stdout.write(JSON.stringify(['ArrowRight','ArrowUp','ArrowLeft','ArrowDown']
            .map(key=>C.nearestInDirection(seats,0,key))));''')
        self.assertEqual(out, [1, 2, 3, 4])

    def test_no_candidate_stays_put_and_ties_use_the_lower_id(self):
        out = run_node('''const seats=[{id:0,x:0,y:0},{id:9,x:2,y:1},{id:3,x:2,y:-1}];
          process.stdout.write(JSON.stringify([
            C.nearestInDirection(seats,0,'ArrowRight'),
            C.nearestInDirection(seats,0,'ArrowLeft'),
            C.nearestInDirection(seats,99,'ArrowRight'),
            C.nearestInDirection([],0,'ArrowDown')]));''')
        self.assertEqual(out, [3, 0, 99, 0])

    def test_navigation_uses_the_nearest_element_of_a_different_seat(self):
        out = run_node('''process.stdout.write(JSON.stringify(C.nearestInDirection([
          {id:0,x:0,y:0},{id:0,x:8,y:0},{id:1,x:9,y:0},{id:2,x:3,y:0}
        ],0,'ArrowRight')));''')
        self.assertEqual(out, 1)

    def test_arrows_favour_forward_motion_over_a_nearly_sideways_neighbour(self):
        out = run_node('''process.stdout.write(JSON.stringify(C.nearestInDirection([
          {id:0,x:0,y:0},{id:1,x:0.1,y:1},{id:2,x:3,y:0},{id:3,x:2,y:1}
        ],0,'ArrowRight')));''')
        self.assertEqual(out, 2)


if __name__ == "__main__":
    unittest.main()
