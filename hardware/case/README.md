# Car Pi enclosures

![Pi case and GPS box](preview.png)

Two printed enclosures for the car Pi:

- **Pi case**: Raspberry Pi 4 with a Sense HAT on top. Four screws run
  through the lid, the Sense HAT, printed spacers and the Pi into nuts in
  the base, so the HAT is clamped instead of hanging on the GPIO pins.
  Window over the LED matrix, a hole for the joystick, vents over the Sense
  HAT's sensors, between the boards and under the Pi's processor; openings
  for USB-C, both USB-A pairs and Ethernet, and a slot to pull the SD card.
- **GPS box**: Adafruit Ultimate GPS with USB (#4279, USB-C). The board sits
  on posts above its CR1220 holder; a slot lets the USB-C plug seat fully;
  three small holes show the FIX/TX/RX lights. An antenna bay at the far end
  has a punch-out hole for an SMA bulkhead (Adafruit #851 u.FL-to-SMA) when
  you add an external antenna.

Both have flat bottoms (for VHB tape) and screw / zip-tie ears.

## Files

| File | Print | Notes |
|---|---|---|
| `stl/pi-case-base.stl` | 1 | upright |
| `stl/pi-case-lid.stl` | 1 | top face down (as exported) |
| `stl/pi-spacers-11.0mm.stl` | 1 set of 4 | the usual Pi-to-HAT gap; 10.5 / 11.5 / 12.0 if yours differs |
| `stl/gps-box-base.stl` | 1 | upright |
| `stl/gps-box-lid.stl` | 1 | top face down (as exported) |
| `teslausb-case.scad` | | OpenSCAD source; every size is a variable at the top |

## Printing

- **PETG or ASA, not PLA.** A parked car's interior gets well past 55 °C in
  summer and PLA softens and warps there. The glovebox is cooler than the
  dash but not cool enough.
- 0.2 mm layers, 3-4 walls, 20-30 % infill. No supports needed in the
  orientations above.

## Hardware

| For | Qty | Part |
|---|---|---|
| Pi case | 4 | M2.5 × 25 mm pan-head machine screws |
| Pi case | 4 | M2.5 hex nuts |
| GPS box | 4 | M2.5 × 16 mm pan-head machine screws (they cut their own thread in the posts) |
| Mounting | | VHB tape, or screws / zip ties through the ears |

## Assembly

Pi case:

1. Press the four nuts into the hex pockets under the base (a drop of
   superglue keeps them there).
2. Set the Pi on the four posts, SD card in, USB-C toward the side opening.
3. Put a spacer on each of the Pi's mounting holes.
4. Push the Sense HAT fully onto the GPIO header; it should rest on the
   spacers. If it rocks on them or won't seat, try the 10.5 or 11.5 mm set.
5. Lay the lid on: its four pillars sit on the HAT's corners.
6. Drop the screws in from the top and tighten them until snug. Overtightening
   bends the HAT.

GPS box:

1. Lay the board on the posts with the USB-C socket at the open end and the
   antenna module facing up.
2. Put the lid on and drive the four screws through the lid and the board
   into the posts. Turn them firmly the first time (they're cutting a
   thread), then stop when snug.
3. For an external antenna: push out the round 0.4 mm skin at the antenna end
   with a small screwdriver (or a 6.5 mm drill), fit the SMA bulkhead and nut,
   and plug its u.FL lead into the socket next to the corner hole.

## In the car

- GPS box: lid up, with nothing metal above it, as high in the glovebox as
  it will go. The patch antenna is under the lid; plastic doesn't block it.
- The Pi's processor sits under the Sense HAT. If it runs past ~75 °C in
  summer, a heatsink up to 8 mm tall fits between the boards.
- The Sense HAT's temperature reading still includes heat from the Pi below
  it; humidity and pressure are fine.

## Changing it

Open `teslausb-case.scad` in OpenSCAD. Export one part with, for example:

```
openscad -D 'part="pi_lid"' -o stl/pi-case-lid.stl teslausb-case.scad
openscad -D 'part="spacers"' -D spacer_h=11.5 -o stl/pi-spacers-11.5mm.stl teslausb-case.scad
```

`part="pi_check"` and `part="gps_check"` intersect the enclosures with
stand-in boards: an empty result (or only the Pi touching its posts) means
nothing collides. `pi_exploded`, `gps_exploded` and `showcase` are previews.
