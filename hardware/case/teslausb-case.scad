// TeslaUSB car Pi: case for a Raspberry Pi 4 + Sense HAT, and a box for the
// Adafruit Ultimate GPS with USB (#4279, USB-C version).
//
// Export one part at a time, e.g.
//   openscad -D 'part="pi_base"' -o pi_base.stl teslausb-case.scad
// Parts: pi_base, pi_lid, spacer, gps_base, gps_lid,
//        pi_assembly, gps_assembly (previews with stand-in boards)
//
// Pi case: four M2.5 x 25 screws go down through the lid, the Sense HAT, a
// printed spacer, the Pi and the base into M2.5 nuts pressed into the bottom.
// Those four screws clamp the whole stack, so the HAT no longer hangs on the
// GPIO pins.
// GPS box: four M2.5 x 16 screws go through the lid and the GPS board into
// the base posts (they cut their own thread in the printed holes).
//
// All sizes in mm. Pi 4 coordinates: x along the 85 mm side from the SD-card
// end, y from the USB-C/HDMI edge, z up from the case floor's underside.

part = "pi_assembly";

$fn = 48;
eps = 0.01;

// ---------------------------------------------------------------- shared
m25_clear = 2.8;       // screw clearance hole
m25_pilot = 2.2;       // self-tapping hole for M2.5 in PETG/ASA
m25_nut_af = 5.0;      // nut across flats
m25_nut_h = 2.0;
fit = 0.25;            // gap between lid lip and walls

module rounded_box(size, r) {
    // box with rounded vertical edges, origin at its min corner
    hull() for (x = [r, size[0] - r], y = [r, size[1] - r])
        translate([x, y, 0]) cylinder(r = r, h = size[2]);
}

module hex_pocket(af, h) {
    cylinder(d = af / cos(30) + 0.3, h = h, $fn = 6);
}

module vslots(n, w, h, pitch) {
    // n vertical slots, centred on the origin along x
    for (i = [0 : n - 1])
        translate([(i - (n - 1) / 2) * pitch - w / 2, -5, 0]) cube([w, 10, h]);
}

// ---------------------------------------------------------------- Pi 4 + Sense HAT
pi = [85, 56, 1.4];
pi_holes = [[3.5, 3.5], [61.5, 3.5], [3.5, 52.5], [61.5, 52.5]];
hat = [65, 56.5, 1.6];
hat_y0 = -0.5;              // the HAT overhangs the Pi's port edge by 0.5 mm
spacer_h = 11.0;            // Pi top to HAT bottom when the header is fully seated

floor_t = 2.0;
post_h = 4.0;               // air under the Pi (SD slot, solder joints)
pi_z = floor_t + post_h;    // underside of the Pi
hat_z = pi_z + pi[2] + spacer_h;          // underside of the HAT
hat_top = hat_z + hat[2];
usb_top = pi_z + pi[2] + 16.2;            // top of the USB-A stack
ceiling = max(hat_top + 4.0, usb_top + 0.6);
lid_t = 2.0;
wall = 2.4;

// inside of the base
cx0 = -3.6;                 // room for the SD card, which sticks out 2.5 mm
cx1 = 85.6;
cy0 = -1.7;
cy1 = 57.7;
wall_top = ceiling - 0.5;   // the lid clamps the HAT; walls stop just short

// Sense HAT features, converted from its drawing (x from the left edge,
// y from the GPIO edge) to Pi coordinates
function hat_xy(x, y) = [x, 56 - y];
led_window = [[5.4, 56 - 47.6], [40.2, 56 - 9.6]];    // [min, max] in Pi x/y
joystick = hat_xy(53.5, 49.1);
sensor_vents = [[53.0, 56 - 47.0], [63.0, 56 - 18.5]];

module pi_ports_cut() {
    pz = pi_z + pi[2];      // top of the Pi board
    // USB-C power + car data (plug overmold, not just the socket)
    translate([11.2 - 6.5, cy0 - wall - 1, pz - 2.0]) cube([13, wall + 2, 7.2]);
    // USB-A pairs and Ethernet: open at the top so the stack drops in
    for (p = [[9.0, 14.6], [27.0, 14.6], [45.75, 16.6]])
        translate([cx1 - 1, p[0] - p[1] / 2, pz - 0.6]) cube([wall + 3, p[1], 40]);
    // SD card: fingernail access
    translate([cx0 - wall - 1, 28 - 8, pi_z - 3.6]) cube([wall + 2, 16, 5.0]);
}

module pi_base() {
    difference() {
        union() {
            difference() {
                translate([cx0 - wall, cy0 - wall, 0])
                    rounded_box([cx1 - cx0 + 2 * wall, cy1 - cy0 + 2 * wall, wall_top], 3.5);
                translate([cx0, cy0, floor_t])
                    rounded_box([cx1 - cx0, cy1 - cy0, 100], 1.2);
            }
            // posts under the Pi's mounting holes
            for (h = pi_holes) translate([h[0], h[1], 0]) cylinder(d = 6.2, h = pi_z);
            // mounting ears (screw or zip tie), clear of the ports
            for (x = [14, 70], s = [0, 1])
                translate([x, s ? cy1 + wall : cy0 - wall, 0]) mirror([0, s ? 0 : 1, 0])
                    difference() {
                        hull() {
                            translate([-7, -eps, 0]) cube([14, eps, 3]);
                            translate([0, 6, 0]) cylinder(r = 5, h = 3);
                        }
                        translate([0, 6, -1]) cylinder(d = 4.4, h = 5);
                    }
        }
        // screw holes and nut pockets from below
        for (h = pi_holes) translate([h[0], h[1], 0]) {
            translate([0, 0, -1]) cylinder(d = m25_clear, h = 50);
            // the nut sits at the top of the pocket; an M2.5 x 25 from the lid
            // top ends 1.2 mm above the floor's underside, through the nut
            translate([0, 0, -eps]) hex_pocket(m25_nut_af, 3.4);
        }
        pi_ports_cut();
        // floor vents under the SoC and RAM
        for (i = [0 : 6]) translate([18 + i * 5, 14, -1]) cube([2.2, 28, floor_t + 2]);
        // side vents between the Pi and the HAT
        translate([45, cy1 + wall / 2, pi_z + pi[2] + 2]) vslots(9, 2.2, spacer_h - 3, 4.5);
        translate([42, cy0 - wall / 2, pi_z + pi[2] + 4.5]) vslots(7, 2.2, spacer_h - 5.5, 4.5);
        translate([cx0 - wall / 2, 44, pi_z + pi[2] + 2]) rotate([0, 0, 90]) vslots(3, 2.2, spacer_h - 3, 4.5);
    }
}

module pi_lid() {
    lip_h = 3.0;
    difference() {
        union() {
            // top plate, sitting on the wall tops
            translate([cx0 - wall, cy0 - wall, 0])
                rounded_box([cx1 - cx0 + 2 * wall, cy1 - cy0 + 2 * wall, lid_t], 3.5);
            // lip inside the walls on three sides (the port end has none:
            // the USB and Ethernet sockets are there)
            translate([0, 0, -lip_h]) difference() {
                translate([cx0 + fit, cy0 + fit, 0])
                    cube([cx1 - cx0 - 2 * fit - 20, cy1 - cy0 - 2 * fit, lip_h + eps]);
                translate([cx0 + fit + 1.6, cy0 + fit + 1.6, -1])
                    cube([cx1 - cx0, cy1 - cy0 - 2 * fit - 3.2, lip_h + 2]);
            }
            // pillars down onto the HAT's mounting holes: they clamp the stack
            for (h = pi_holes) translate([h[0], h[1], -(ceiling - hat_top)])
                cylinder(d = 6.0, h = ceiling - hat_top + eps);
        }
        // screw heads sit on the lid's top face (a recess would let an
        // M2.5 x 25 poke out under the base)
        for (h = pi_holes) translate([h[0], h[1], -20]) cylinder(d = m25_clear, h = 40);
        // LED matrix window, bevelled at the top so the edge rows stay
        // visible from an angle
        hull() {
            translate([led_window[0][0], led_window[0][1], -1])
                rounded_box([led_window[1][0] - led_window[0][0], led_window[1][1] - led_window[0][1], 1 + lid_t * 0.4], 1.5);
            // (runs past the top face: a cut ending exactly on it fails)
            translate([led_window[0][0] - 1.4, led_window[0][1] - 1.4, lid_t])
                rounded_box([led_window[1][0] - led_window[0][0] + 2.8, led_window[1][1] - led_window[0][1] + 2.8, 1], 2.5);
        }
        // joystick: room for a fingertip
        translate([joystick[0], joystick[1], -1]) cylinder(d = 11, h = lid_t + 2);
        // over the humidity, pressure and temperature sensors
        for (i = [0 : 3])
            translate([sensor_vents[0][0] + 1 + i * 2.6, sensor_vents[0][1] + 4, -1])
                cube([1.4, sensor_vents[1][1] - sensor_vents[0][1] - 8, lid_t + 2]);
        // over the USB/Ethernet end, where the Pi runs warmest
        for (i = [0 : 5]) translate([70 + i * 2.6, 8, -1]) cube([1.4, 40, lid_t + 2]);
    }
}

// lid in place (for previews): its underside sits at the ceiling
module pi_lid_placed() { translate([0, 0, ceiling]) pi_lid(); }

module spacer(h = spacer_h) {
    difference() {
        cylinder(d = 5.6, h = h);
        translate([0, 0, -1]) cylinder(d = m25_clear, h = h + 2);
    }
}

// stand-in boards, for previews and fit checks only
module mock_pi() {
    color("seagreen") translate([0, 0, pi_z]) difference() {
        rounded_box(pi, 3);
        for (h = pi_holes) translate([h[0], h[1], -1]) cylinder(d = 2.7, h = 5);
    }
    pz = pi_z + pi[2];
    color("silver") {
        translate([85 - 17.5 + 2.1, 9 - 6.6, pz]) cube([17.5, 13.2, 16.0]);
        translate([85 - 17.5 + 2.1, 27 - 6.6, pz]) cube([17.5, 13.2, 16.0]);
        translate([85 - 21.5 + 2.4, 45.75 - 8, pz]) cube([21.5, 16, 13.5]);
        translate([11.2 - 4.5, -1.3, pz]) cube([9, 7.5, 3.3]);
        translate([2, 50 - 2.5, pz]) cube([51, 5, 8.5]);          // GPIO header
    }
    color("black") translate([-2.5, 28 - 5.5, pi_z - 1.4]) cube([15, 11, 1.4]);  // SD card
    color("dimgray") translate([22, 25, pz]) cube([15, 15, 1.3]);  // SoC
}

module mock_hat() {
    color("darkgreen") translate([0, hat_y0, hat_z]) cube(hat);
    color("white") for (i = [0 : 7], j = [0 : 7])
        translate([6.9 + i * 3.98 + 0.4, 56 - 46.1 + j * 4.37 + 0.4, hat_top]) cube([3.2, 3.5, 1.6]);
    color("black") translate([joystick[0], joystick[1], hat_top]) cylinder(d = 4, h = 5.0);
}

module pi_assembly(exploded = 0) {
    pi_base();
    translate([0, 0, exploded * 0.6]) mock_pi();
    for (h = pi_holes) translate([h[0], h[1], pi_z + pi[2] + exploded * 0.9]) color("orange") spacer();
    translate([0, 0, exploded * 1.2]) mock_hat();
    translate([0, 0, exploded * 1.8]) color("lightsteelblue", 0.9) pi_lid_placed();
}

// ---------------------------------------------------------------- GPS box
gps = [39.62, 25.4, 1.6];
gps_holes = [[2.67, 2.54], [36.96, 2.54], [2.67, 22.86], [36.96, 22.86]];
gps_leds = [[18.3, 2.0], [23.4, 2.0], [28.5, 2.0]];   // FIX, TX, RX
gps_floor = 1.8;
gps_post = 5.6;               // under the board: the CR1220 holder
g_pcb_z = gps_floor + gps_post;
g_pcb_top = g_pcb_z + gps[2];
g_ceiling = g_pcb_top + 7.6;  // the PA1616D module is about 6.5 mm tall
g_wall = 2.0;
gx0 = -1.6;                   // the USB-C socket overhangs the board by 1.2
gx1 = gps[0] + 13.0;          // antenna bay: room for an SMA bulkhead + nut
gy0 = -0.8;
gy1 = gps[1] + 0.8;
g_wall_top = g_ceiling - 0.4;
sma = [gx1, gps[1] / 2, gps_floor + 7.0];

module gps_base() {
    difference() {
        union() {
            difference() {
                translate([gx0 - g_wall, gy0 - g_wall, 0])
                    rounded_box([gx1 - gx0 + 2 * g_wall, gy1 - gy0 + 2 * g_wall, g_wall_top], 3);
                translate([gx0, gy0, gps_floor]) rounded_box([gx1 - gx0, gy1 - gy0, 50], 1);
            }
            for (h = gps_holes) translate([h[0], h[1], 0]) cylinder(d = 5.6, h = g_pcb_z);
            // ears
            for (x = [8, gx1 - 8], s = [0, 1])
                translate([x, s ? gy1 + g_wall : gy0 - g_wall, 0]) mirror([0, s ? 0 : 1, 0])
                    difference() {
                        hull() {
                            translate([-6, -eps, 0]) cube([12, eps, 2.6]);
                            translate([0, 5.5, 0]) cylinder(r = 4.5, h = 2.6);
                        }
                        translate([0, 5.5, -1]) cylinder(d = 4.0, h = 5);
                    }
        }
        // pilot holes run down to 0.8 mm above the bottom: an M2.5 x 16 from
        // the lid ends 1.0 mm above it
        for (h = gps_holes) translate([h[0], h[1], 0.8]) cylinder(d = m25_pilot, h = 50);
        // USB-C: wide enough for the plug's moulding to reach the socket
        translate([gx0 - g_wall - 1, gps[1] / 2 - 6.5, g_pcb_top + 1.6 - 3.9])
            cube([g_wall + 2, 13, 7.8]);
        // SMA bulkhead: punch out the 0.4 mm skin left on the outside
        translate([sma[0] - 1, sma[1], sma[2]]) rotate([0, 90, 0])
            cylinder(d = 6.6, h = g_wall + 1 - 0.4);
    }
}

module gps_lid() {
    lip_h = 2.4;
    difference() {
        union() {
            translate([gx0 - g_wall, gy0 - g_wall, 0])
                rounded_box([gx1 - gx0 + 2 * g_wall, gy1 - gy0 + 2 * g_wall, 1.6], 3);
            translate([0, 0, -lip_h]) difference() {
                translate([gx0 + fit, gy0 + fit, 0]) cube([gx1 - gx0 - 2 * fit, gy1 - gy0 - 2 * fit, lip_h + eps]);
                translate([gx0 + fit + 1.4, gy0 + fit + 1.4, -1]) cube([gx1 - gx0 - 2 * fit - 2.8, gy1 - gy0 - 2 * fit - 2.8, lip_h + 2]);
                // let the USB-C plug moulding through
                translate([gx0 - 1, gps[1] / 2 - 7, -1]) cube([4, 14, lip_h + 2]);
            }
            // pillars clamp the board onto its posts
            for (h = gps_holes) translate([h[0], h[1], -(g_ceiling - g_pcb_top)])
                cylinder(d = 5.0, h = g_ceiling - g_pcb_top + eps);
        }
        for (h = gps_holes) translate([h[0], h[1], -20]) {
            cylinder(d = m25_clear, h = 40);
            translate([0, 0, 20 + 1.6 - 1.2]) cylinder(d = 5.2, h = 5);
        }
        // see the FIX / TX / RX lights
        for (l = gps_leds) translate([l[0], l[1], -10]) cylinder(d = 2.4, h = 20);
    }
}

module gps_lid_placed() { translate([0, 0, g_ceiling]) gps_lid(); }

module mock_gps() {
    color("royalblue") translate([0, 0, g_pcb_z]) difference() {
        rounded_box(gps, 2);
        for (h = gps_holes) translate([h[0], h[1], -1]) cylinder(d = 2.5, h = 5);
    }
    color("tan") translate([13.7, 4.4, g_pcb_top]) cube([16.0, 16.0, 6.5]);   // PA1616D
    color("silver") translate([-1.2, gps[1] / 2 - 4.5, g_pcb_top]) cube([7.5, 9.0, 3.2]);   // USB-C
    color("silver") translate([20, gps[1] / 2, g_pcb_z - 4.6]) cylinder(d = 14, h = 4.6);   // CR1220 holder
    color("gold") translate([34.2, 6.1, g_pcb_top]) cylinder(d = 3, h = 1.3);  // u.FL
}

module gps_assembly(exploded = 0) {
    gps_base();
    translate([0, 0, exploded * 0.6]) mock_gps();
    translate([0, 0, exploded * 1.4]) color("lightsteelblue", 0.9) gps_lid_placed();
}

// ---------------------------------------------------------------- selection
if (part == "pi_base") pi_base();
else if (part == "pi_lid") translate([0, 0, lid_t]) rotate([180, 0, 0]) pi_lid();   // top face down
else if (part == "spacer") spacer();
else if (part == "spacers") for (i = [0 : 3]) translate([i * 9, 0, 0]) spacer();
else if (part == "gps_base") gps_base();
else if (part == "gps_lid") translate([0, 0, 1.6]) rotate([180, 0, 0]) gps_lid();
else if (part == "pi_assembly") pi_assembly();
else if (part == "pi_exploded") pi_assembly(20);
else if (part == "gps_assembly") gps_assembly();
else if (part == "gps_exploded") gps_assembly(14);
// fit checks: anything left here is a collision
else if (part == "pi_check") {
    intersection() { pi_base(); mock_pi(); }
    intersection() { pi_base(); mock_hat(); }
    intersection() { pi_lid_placed(); mock_hat(); }
    intersection() { pi_lid_placed(); mock_pi(); }
}
else if (part == "gps_check") {
    intersection() { gps_base(); mock_gps(); }
    intersection() { gps_lid_placed(); mock_gps(); }
}

// numbers worth checking when changing anything above
echo(pi_ceiling = ceiling, pi_hat_top = hat_top, pi_usb_top = usb_top,
     pi_lid_top = ceiling + lid_t, pi_screw_tip_25mm = ceiling + lid_t - 25,
     pi_outer = [cx1 - cx0 + 2 * wall, cy1 - cy0 + 2 * wall, ceiling + lid_t]);
echo(gps_ceiling = g_ceiling, gps_screw_tip_16mm = g_ceiling + 1.6 - 1.2 - 16,
     gps_outer = [gx1 - gx0 + 2 * g_wall, gy1 - gy0 + 2 * g_wall, g_ceiling + 1.6]);

// both enclosures, closed, for a picture
if (part == "showcase") {
    pi_base();
    mock_pi();
    mock_hat();
    color("gainsboro") pi_lid_placed();
    translate([18, -60, 0]) {
        gps_base();
        mock_gps();
        color("gainsboro") gps_lid_placed();
    }
}
