---
name: visual-explainer
description: Explain how something works with one interactive picture the reader can play with (slider, toggle, step through) instead of a wall of text. Use for "ukaž mi, jak funguje…", "vysvětli to obrázkem", mechanisms, processes, formulas and financial concepts.
---

# Visual explainer

1. Pin down the ONE thing the reader should get, in a sentence. It becomes the title.
2. Choose the control that makes it click: a slider for a quantity (interest rate → bond price), step buttons for a process, a pull-apart slider for an object, before/after for a comparison. One main control.
3. Build one self-contained HTML file, inline SVG + plain JS, no external libraries. Labels sit next to their parts, Czech text, readable on a phone at 375 px, touch targets 44 px or more, works in light and dark, respects reduced motion.
4. Numbers come from the real formula in code. Check two values by hand (or in Python) against the page.
5. Open it with Playwright, move the control to both ends, take screenshots at 375 px and desktop, and look at them: no overlapping labels, nothing cut off.
6. Under the picture: at most 3 sentences plus where the model simplifies reality.
